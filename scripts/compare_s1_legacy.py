import importlib.util
import json
import subprocess
import sys
import tempfile
import types
from pathlib import Path

repo = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo / "tests"))
from test_client_mqtt_tls import RecordingMqttClient, _install_client_import_stubs

_install_client_import_stubs()


def run(root, series, profile="default"):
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
    mod.make_get_payload.__globals__["randrange"] = lambda limit: 123456
    mod.make_set_payload.__globals__["randrange"] = lambda limit: 123456
    timers = []

    def later(delay, fn, *args):
        timer = type("Timer", (), {"cancel": lambda self: None})()
        timers.append(delay)
        return timer

    co = mod.LeproCoordinator(
        types.SimpleNamespace(
            loop=types.SimpleNamespace(
                call_soon_threadsafe=lambda fn, *args: fn(*args), call_later=later
            )
        ),
        None,
        api=types.SimpleNamespace(secret="test-account"),
    )
    co.devices = {"123": {"did": "123", "series": series, "type": 1, "control": 3}}
    if profile == "smartbulb_family":
        co.effect_types = {series: "smartbulb"}
    elif profile == "d6_favourite":
        co.devices["123"]["scenes"] = [
            {"striplight": {"dp": "d6", "res": "00000000000000000000000000000000"}}
        ]

    class Wire(RecordingMqttClient):
        def publish(self, *args, **kwargs):
            super().publish(*args, **kwargs)
            return types.SimpleNamespace(rc=0, mid=len(self.publishes))

    co.client = Wire()
    result = {}

    def snapshot(stage):
        result[stage] = {"packets": list(co.client.publishes), "timers": list(timers)}
        co.client.publishes.clear()
        timers.clear()

    co._on_connect(co.client, None, None, 0, None)
    result["subscriptions"] = list(co.client.subscriptions)
    snapshot("before_grants")
    for mid in list(co._subscription_devices):
        co._on_subscribe(co.client, None, mid, [0], None)
    snapshot("startup")
    co._retry_missing_state(co.client, 1)
    snapshot("retry_20")
    co._retry_missing_state(co.client, 2)
    snapshot("retry_40")
    co._pending_commands[123456] = ("123", 0)
    co._command_response("123", 123456, 0)
    snapshot("ack")
    co._pending_commands[123456] = ("123", 0)
    co._expire_command(123456)
    snapshot("timeout")
    co._probe_unavailable_lights()
    snapshot("unavailable_maintenance")
    co._on_message(
        co.client,
        None,
        types.SimpleNamespace(
            topic="le/123/prp/dsr/app/getr", payload=b'{"d":{"d1":0}}'
        ),
    )
    result["search_reply"] = {
        "state": co.states["123"],
        "available": co.device_available("123"),
    }
    co.command("123", {"d1": 1})
    snapshot("command")
    co._on_connect(co.client, None, None, 0, None)
    for mid in list(co._subscription_devices):
        co._on_subscribe(co.client, None, mid, [0], None)
    snapshot("reconnect")
    return result


def connection_context():
    mod = sys.modules["custom_components.lepro_cloud.client"]
    from test_client_mqtt_tls import recording_tls_context

    if hasattr(mod, "_mqtt_tls_context"):
        mod._mqtt_tls_context = recording_tls_context
    mod._now_seconds = lambda: 1720000000
    api = mod.LeproApi(None, "europe")
    api.token = "offline-token"
    api.secret = "offline-secret"
    co = mod.LeproCoordinator(None, None, api=api)
    co.devices = {"123": {"series": "S1-30", "type": 1}}
    co._start_mqtt(
        {"host": "mqtt-eu.lepro.com", "port": 8883},
        {
            "root": "offline-ca",
            "cert": "offline-cert",
            "key": "offline-key",
            "key_password": "offline-secret",
        },
    )
    try:
        client = co.client
        return {
            "rest_headers": api._headers(),
            "scene_headers": api._headers(scene_list=True),
            "client_id": client.client_id,
            "endpoint": client.connected_to,
            "connect_timeout": getattr(client, "connect_timeout", 5),
            "reconnect": client.reconnect_delay,
            "certificate_roles": {
                name: Path(client.tls_kwargs[name]).read_text()
                for name in ("ca_certs", "certfile", "keyfile")
            },
            "key_password": client.tls_kwargs["keyfile_password"],
        }
    finally:
        co.tmp.cleanup()


with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    names = subprocess.check_output(
        [
            "git",
            "ls-tree",
            "-r",
            "--name-only",
            "v0.2.11-2",
            "--",
            "custom_components/lepro_cloud",
        ],
        cwd=repo,
        text=True,
    ).splitlines()
    for name in names:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(
            subprocess.check_output(["git", "show", "v0.2.11-2:" + name], cwd=repo)
        )
    out = {}
    for series in ["S1-5", "S1-30"]:
        old = run(root / "custom_components/lepro_cloud", series)
        old_context = connection_context()
        new = run(repo / "custom_components/lepro_cloud", series)
        new_context = connection_context()
        assert old_context == new_context, (old_context, new_context)
        out[series] = {"working": old, "restored": new}
        for key in old:
            assert old[key] == new[key], (series, key, old[key], new[key])
        for profile in ("smartbulb_family", "d6_favourite"):
            old_runtime = run(root / "custom_components/lepro_cloud", series, profile)
            new_runtime = run(repo / "custom_components/lepro_cloud", series, profile)
            assert old_runtime == new_runtime, (series, profile)
            out[series + "/" + profile] = {
                "working": old_runtime,
                "restored": new_runtime,
            }

    Path("/tmp/lepro-s1-legacy-differential.json").write_text(json.dumps(out, indent=2))
    print(
        "Legacy S1 REST headers, certificate inputs, connection options and wire lifecycle match on both models (TLS 1.2 minimum retained; TLS 1.3 negotiation restored)"
    )
