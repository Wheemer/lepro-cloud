"""Offline, real-Paho TLS negotiation and rejection probe; no HA or vendor access."""

from __future__ import annotations

import importlib.util
import json
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import types
from pathlib import Path

import paho.mqtt.client as mqtt

REAL_PAHO = {
    name: value
    for name, value in sys.modules.items()
    if name == "paho" or name.startswith("paho.")
}
ROOT = Path(__file__).resolve().parents[1]
from test_client_mqtt_tls import _install_client_import_stubs

_install_client_import_stubs()
sys.modules.update(REAL_PAHO)
package = types.ModuleType("custom_components.lepro_cloud")
package.__path__ = [str(ROOT / "custom_components/lepro_cloud")]
sys.modules["custom_components"] = types.ModuleType("custom_components")
sys.modules["custom_components.lepro_cloud"] = package
spec = importlib.util.spec_from_file_location(
    "custom_components.lepro_cloud.client", Path(package.__path__[0]) / "client.py"
)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def certificate(root, name, hostname):
    key, cert = root / (name + ".key"), root / (name + ".pem")
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-noenc",
            "-days",
            "1",
            "-subj",
            "/CN=" + hostname,
            "-addext",
            "subjectAltName=DNS:" + hostname,
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return key, cert


class Server:
    def __init__(self, cert, key, client_ca, version, count=1):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = version
        self.context.maximum_version = version
        if version < ssl.TLSVersion.TLSv1_2:
            self.context.set_ciphers("DEFAULT:@SECLEVEL=0")
        self.context.load_cert_chain(cert, key)
        self.context.load_verify_locations(client_ca)
        self.context.verify_mode = ssl.CERT_REQUIRED
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.socket.listen(count)
        self.socket.settimeout(4)
        self.count = count
        self.versions = []
        self.workers = []
        self.connections = []
        self.thread = threading.Thread(target=self.accept, daemon=True)
        self.thread.start()

    def accept(self):
        try:
            for _ in range(self.count):
                raw, _ = self.socket.accept()
                self.connections.append(raw)
                worker = threading.Thread(target=self.serve, args=(raw,), daemon=True)
                self.workers.append(worker)
                worker.start()
        except (OSError, TimeoutError):
            pass

    def serve(self, raw):
        try:
            with self.context.wrap_socket(raw, server_side=True) as stream:
                self.connections.append(stream)
                stream.settimeout(4)
                self.versions.append(stream.version())
                # Read the complete MQTT CONNECT packet before its CONNACK.
                stream.recv(1)
                size, multiplier = 0, 1
                while True:
                    byte = stream.recv(1)[0]
                    size += (byte & 127) * multiplier
                    if byte < 128:
                        break
                    multiplier *= 128
                while size:
                    chunk = stream.recv(size)
                    if not chunk:
                        return
                    size -= len(chunk)
                stream.sendall(b"\x20\x02\x00\x00")
                while stream.recv(1024):
                    pass
        except (OSError, ssl.SSLError, IndexError):
            pass
        finally:
            raw.close()

    def close(self):
        self.socket.close()
        for connection in self.connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        self.thread.join(5)
        for worker in self.workers:
            worker.join(5)
        assert not self.thread.is_alive()
        assert not any(worker.is_alive() for worker in self.workers)


def positive(certs, version, devices):
    paths = certs["paths"]
    count = 2 if devices > 10 else 1
    server = Server(paths["cert"], certs["server_key"], paths["root"], version, count)
    ready = threading.Event()
    co = module.LeproCoordinator(
        None, None, api=types.SimpleNamespace(secret="offline-test-identity")
    )
    co.devices = {
        str(index): {"series": "S1-30" if index == 0 else "BC1", "type": 1}
        for index in range(devices)
    }
    co._on_connect = lambda client, userdata, flags, reason, properties: (
        ready.set() if reason == 0 else None
    )
    co._on_disconnect = lambda *args: None
    co._on_connect_fail = lambda *args: None
    # Only local endpoint policy is adapted; TLS builder and Paho are real.
    module._validate_mqtt_endpoint = lambda info: ("localhost", server.port)
    try:
        co._start_mqtt(
            {},
            {
                "root": paths["root"].read_text(),
                "cert": paths["cert"].read_text(),
                "key": paths["key"].read_text(),
                "key_password": certs["password"],
            },
        )
        assert ready.wait(5), (version, devices, "no MQTT CONNACK")
        transports = co.client.clients if count == 2 else [co.client]
        assert len(transports) == count
        for transport in transports:
            context = transport._ssl_context
            assert context.minimum_version == ssl.TLSVersion.TLSv1_2
            assert context.maximum_version == ssl.TLSVersion.MAXIMUM_SUPPORTED
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
            assert not transport._tls_insecure
        expected = "TLSv1.3" if version == ssl.TLSVersion.TLSv1_3 else "TLSv1.2"
        assert server.versions == [expected] * count
        return {"protocol": expected, "devices": devices, "connections": count}
    finally:
        if co.client is not None:
            co.client.disconnect()
            co.client.loop_stop()
        if co.tmp is not None:
            co.tmp.cleanup()
        server.close()


def rejection(certs, server_cert, server_key, version, expected):
    paths = certs["paths"]
    server = Server(server_cert, server_key, paths["root"], version)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.tls_set_context(module._mqtt_tls_context(paths, certs["password"]))
    try:
        try:
            client.connect("localhost", server.port, 20)
        except ssl.SSLCertVerificationError as err:
            assert expected in {"untrusted_certificate", "hostname_mismatch"}
            if expected == "hostname_mismatch":
                assert err.verify_code == 62
            else:
                assert err.verify_code != 62
        except ssl.SSLError:
            assert expected == "legacy_protocol"
        else:
            raise AssertionError(
                "Rejected TLS fixture unexpectedly connected: " + expected
            )
        return expected
    finally:
        client.disconnect()
        server.close()


def main():
    with tempfile.TemporaryDirectory(prefix="lepro-tls-negotiation-") as temp:
        root = Path(temp)
        key, cert = certificate(root, "trusted", "localhost")
        other_key, other_cert = certificate(root, "other", "different.invalid")
        encrypted = root / "encrypted-client.key"
        # Test-only known password exercises loading an encrypted client key.
        password = "offline-fixture-password"
        subprocess.run(
            [
                "openssl",
                "pkey",
                "-in",
                str(key),
                "-aes256",
                "-passout",
                "pass:" + password,
                "-out",
                str(encrypted),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        certs = {
            "paths": {"root": cert, "cert": cert, "key": encrypted},
            "password": password,
            "server_key": key,
        }
        positives = [
            positive(certs, version, devices)
            for version in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3)
            for devices in (1, 11)
        ]
        negatives = [
            rejection(
                certs,
                other_cert,
                other_key,
                ssl.TLSVersion.TLSv1_2,
                "untrusted_certificate",
            )
        ]
        wrong_name = {**certs, "paths": {**certs["paths"], "root": other_cert}}
        negatives.append(
            rejection(
                wrong_name,
                other_cert,
                other_key,
                ssl.TLSVersion.TLSv1_2,
                "hostname_mismatch",
            )
        )
        negatives.append(
            rejection(certs, cert, key, ssl.TLSVersion.TLSv1_1, "legacy_protocol")
        )
        print(json.dumps({"negotiated": positives, "rejected": negatives}))


if __name__ == "__main__":
    main()
