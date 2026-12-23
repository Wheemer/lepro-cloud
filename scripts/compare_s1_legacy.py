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


def run(root, series):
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
        new = run(repo / "custom_components/lepro_cloud", series)
        out[series] = {"working": old, "restored": new}
        for key in old:
            assert old[key] == new[key], (series, key, old[key], new[key])
    Path("/tmp/lepro-s1-legacy-differential.json").write_text(json.dumps(out, indent=2))
    print(
        "Exact legacy S1 subscriptions, payload bytes, startup/retries, ACK/timeout, maintenance, search replies, commands and reconnect matched on both models"
    )
