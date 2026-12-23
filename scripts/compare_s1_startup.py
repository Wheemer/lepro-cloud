"""Compare packaged legacy and current startup using an isolated local TLS broker.

Requires a separately started loopback MQTT broker and mutual-TLS proxy.
Uses generated test certificates and fake REST responses; never calls Lepro.
"""

import argparse
import asyncio
import importlib.util
import json
import sys
import tempfile
import threading
import types
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import paho.mqtt.client as mqtt

saved = {k: v for k, v in sys.modules.items() if k == "paho" or k.startswith("paho.")}
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--working-zip", required=True, type=Path)
parser.add_argument("--tls-dir", required=True, type=Path)
parser.add_argument("--broker-port", default=18884, type=int)
parser.add_argument("--tls-port", default=18885, type=int)
parser.add_argument(
    "--output", default=Path("/tmp/lepro-complete-startup-comparison.json"), type=Path
)
args = parser.parse_args()
repo = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo / "tests"))
from test_client_mqtt_tls import _install_client_import_stubs

_install_client_import_stubs()
sys.modules.update(saved)
tls = args.tls_dir


class Response:
    status = 200

    def __init__(self, value):
        self.value = value

    async def json(self, **kwargs):
        return self.value

    async def text(self):
        return str(self.value)

    def release(self):
        pass


async def case(root, profile):
    for name in list(sys.modules):
        if name.startswith("custom_components.lepro_cloud."):
            del sys.modules[name]
    package = types.ModuleType("custom_components.lepro_cloud")
    package.__path__ = [str(root)]
    sys.modules["custom_components"] = types.ModuleType("custom_components")
    sys.modules["custom_components.lepro_cloud"] = package
    spec = importlib.util.spec_from_file_location(
        "custom_components.lepro_cloud.client", root / "client.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    mod._now_seconds = lambda: 1720000000
    mod.make_get_payload.__globals__["randrange"] = lambda limit: 123456
    mod.load_mqtt_private_key = lambda: (tls / "server.key").read_text()
    if hasattr(mod, "_validate_mqtt_endpoint"):
        mod._validate_mqtt_endpoint = lambda info: ("localhost", args.tls_port)
    records = []
    wire = []
    ready = threading.Event()
    loop = asyncio.get_running_loop()

    class Session:
        async def request(self, method, url, **kwargs):
            path = urlsplit(url).path
            records.append(
                {
                    "method": method,
                    "path": path,
                    "headers": kwargs.get("headers"),
                    "data": kwargs.get("data"),
                }
            )
            if path == "/user/login":
                value = {
                    "token": "offline-token",
                    "uid": "offline-account",
                    "secret": "offline-secret",
                }
            elif path == "/user/profile":
                value = {
                    "uid": "offline-account",
                    "mqtt": {
                        "host": "localhost",
                        "port": args.tls_port,
                        "root": (tls / "server.crt").read_text(),
                        "cert": (tls / "server.crt").read_text(),
                    },
                }
            elif path.startswith("/family/list/"):
                value = [{"fid": "offline-home"}]
            elif path.startswith("/v3/device/list/"):
                value = [
                    {
                        "did": str(123 + i),
                        "fid": "offline-home",
                        "series": s,
                        "type": 1,
                        "control": 3,
                    }
                    for i, s in enumerate(["S1-30", "S1-5"])
                ]
            elif "/scene/list/" in path:
                value = (
                    []
                    if profile != "d6_favourite"
                    else [
                        {
                            "cid": 1,
                            "name": "fixture",
                            "striplight": {
                                "dp": "d6",
                                "res": "00000000000000000000000000000000",
                            },
                        }
                    ]
                )
            elif "/group/" in path:
                value = []
            else:
                raise AssertionError("Unexpected REST route: " + path)
            return Response({"code": 0, "data": value})

        async def get(self, url, **kwargs):
            assert urlsplit(url).path == "/pub/resources/config.series.json"
            records.append(
                {
                    "method": "GET",
                    "path": urlsplit(url).path,
                    "headers": kwargs.get("headers"),
                }
            )
            return Response(
                [
                    {
                        "series": s,
                        "colorPicker": "diy2",
                        "effect": "smartbulb"
                        if profile == "smartbulb_family"
                        else "striplight",
                    }
                    for s in ["S1-5", "S1-30"]
                ]
            )

    hass = types.SimpleNamespace(
        loop=loop,
        async_add_executor_job=lambda fn, *args: asyncio.to_thread(fn, *args),
        async_create_background_task=lambda coro, name: asyncio.create_task(coro),
    )
    api = mod.LeproApi(None, "europe")
    api._session = Session()
    co = mod.LeproCoordinator(
        hass,
        types.SimpleNamespace(
            entry_id="offline-entry",
            data={
                "username": "offline@example.invalid",
                "password": "offline-password",
                "region": "europe",
            },
        ),
        api=api,
    )
    responder = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id="offline-full-startup-responder"
    )
    responder.on_connect = lambda c, u, f, r, p: c.subscribe("le/+/prp/#")
    responder.on_subscribe = lambda *args: ready.set()

    def receive(c, u, m):
        if not m.topic.endswith(("/prp/get", "/prp/dsr/app/get")):
            return
        payload = json.loads(m.payload)
        fields = payload["d"]
        wire.append({"topic": m.topic, "payload": m.payload.decode(), "qos": m.qos})
        values = {
            k: v
            for k, v in {
                "d1": 0,
                "d53": 30,
                "d6": "00000000000000000000000000000000",
            }.items()
            if k in fields
        }
        if values:
            c.publish(m.topic.rsplit("/", 1)[0] + "/getr", json.dumps({"d": values}))

    responder.on_message = receive
    responder.connect("127.0.0.1", args.broker_port)
    responder.loop_start()
    assert await asyncio.to_thread(ready.wait, 3)
    try:
        await co.async_start()
        await asyncio.sleep(5.5)
        result = {
            "rest": records,
            "wire": wire,
            "available": {did: co.device_available(did) for did in co.devices},
            "families": co.effect_types,
            "devices": {
                did: {
                    k: v
                    for k, v in d.items()
                    if k in ["series", "_color_picker", "scenes"]
                }
                for did, d in co.devices.items()
            },
        }
        assert all(result["available"].values()), result["available"]
        return result
    finally:
        await co.async_stop()
        responder.disconnect()
        await asyncio.to_thread(responder.loop_stop)


async def main():
    with tempfile.TemporaryDirectory(prefix="lepro-complete-startup-") as temp:
        root = Path(temp)
        with zipfile.ZipFile(args.working_zip) as z:
            for name in z.namelist():
                target = root / name
                assert target.resolve().is_relative_to(root.resolve())
                if name.endswith("/"):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(name))
        output = {}
        for profile in ["default", "smartbulb_family", "d6_favourite"]:
            old = await case(root, profile)
            new = await case(repo / "custom_components/lepro_cloud", profile)
            if old != new:
                print(
                    "DIFFERENT KEYS", [k for k in old if old[k] != new[k]], flush=True
                )
            assert old == new, profile
            output[profile] = {
                "rest_requests": len(old["rest"]),
                "mqtt_requests": len(old["wire"]),
                "availability": old["available"],
            }
            print(profile, json.dumps(output[profile]), flush=True)
        args.output.write_text(json.dumps(output, indent=2))


asyncio.run(main())
