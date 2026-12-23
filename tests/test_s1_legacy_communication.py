"""Compare S1 communication with a fixture executed from released v0.2.11-2."""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
from test_client_mqtt_tls import RecordingMqttClient, _install_client_import_stubs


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


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_complete_s1_communication_matches_working_release(series):
    _install_client_import_stubs()
    root = Path(__file__).resolve().parents[1]
    expected = json.loads((root / "tests/fixtures/s1-v0.2.11-2-wire.json").read_text())
    actual = run(root / "custom_components/lepro_cloud", series)
    # JSON normalizes tuples but preserves exact serialized payload bytes.
    assert json.loads(json.dumps(actual)) == expected[series]


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize("profile", ["smartbulb_family", "d6_favourite"])
def test_s1_runtime_metadata_matches_executed_working_release(series, profile):
    _install_client_import_stubs()
    root = Path(__file__).resolve().parents[1]
    expected = json.loads(
        (root / "tests/fixtures/s1-runtime-legacy-wire.json").read_text()
    )
    actual = run(root / "custom_components/lepro_cloud", series, profile)
    assert json.loads(json.dumps(actual)) == expected[series + "/" + profile]


def _canonical_ast_digest(value):
    """Ignore version-dependent empty AST fields, preserving semantic content."""
    import ast
    import hashlib

    def normalize(item):
        if isinstance(item, ast.AST):
            return {
                "node": type(item).__name__,
                "fields": {
                    key: normalize(field) for key, field in ast.iter_fields(item)
                    if field is not None and field != []
                },
            }
        if isinstance(item, list):
            return [normalize(field) for field in item]
        if item is Ellipsis:
            return {"literal": "Ellipsis"}
        return item

    encoded = json.dumps(normalize(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def test_s1_query_functions_are_original_working_source():
    import ast
    root = Path(__file__).resolve().parents[1]
    source = (root / "custom_components/lepro_cloud/legacy_s1_queries.py").read_text()
    expected = json.loads((root / "tests/fixtures/s1-working-query-asts.json").read_text())
    assert expected["_format"] == "canonical-ast-sha256-v1"
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef):
            actual = _canonical_ast_digest(ast.Module(body=[node], type_ignores=[]))
            assert actual == expected[node.name], node.name
    actual_constants = {
        target.id: _canonical_ast_digest(node.value)
        for node in ast.parse(source).body if isinstance(node, ast.Assign)
        for target in node.targets if isinstance(target, ast.Name)
        and target.id in expected["_constants"]
    }
    assert actual_constants == expected["_constants"]
