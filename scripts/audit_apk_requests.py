"""Verify request evidence against the locally decompiled 1.0.9.270 APK.

Read-only: no Lepro account, broker, device, or Home Assistant connection.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import re
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def request_inventory() -> list[dict]:
    """Inventory every REST, MQTT subscribe/publish and CONNECT call site."""
    rows = {}
    for file in (ROOT / "custom_components/lepro_cloud").glob("*.py"):
        for fn in ast.walk(ast.parse(file.read_text())):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in ast.walk(fn):
                if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                    continue
                name, obj = call.func.attr, ast.unparse(call.func.value)
                if name not in {"_request", "request", "get", "publish", "_publish_device", "subscribe", "async_text", "connect_async"}:
                    continue
                if name == "get" and obj != "self._session":
                    continue
                if name in {"publish", "subscribe", "connect_async"} and obj not in {"client", "self.client"} and not obj.startswith("self.clients["):
                    continue
                rows[str(file.relative_to(ROOT)), call.lineno] = {
                    "file": str(file.relative_to(ROOT)), "function": fn.name,
                    "line": call.lineno, "call": ast.unparse(call),
                }
    return list(rows.values())


def verify(decompiled: Path) -> None:
    source = decompiled / "sources/com/lepro"
    evidence = json.loads((ROOT / "tests/fixtures/apk-270-mqtt-requests.json").read_text())
    pool = (source / "iotCore/mqtt/MqttConnectionPool.java").read_text()
    assert hashlib.sha256(pool.encode()).hexdigest() == evidence["source_sha256"], "Wrong pool source revision"
    wrapper = (source / "iotCore/mqtt/MqttConnection.java").read_text()
    assert "(i14 & 16) != 0 ? (long) (Math.random() * Math.pow(10.0d, 9.0d)) : j10" in wrapper
    status = pool.split("public void searchStatus(", 1)[1].split("\n    @Override", 1)[0]
    assert "880, null" in status and (880 & 16) == 16
    connect = (source / "iotCore/mqtt/MqttConnectionPool$completeConnection$1.java").read_text()
    assert "DelayKt.b(100L, this)" in connect
    assert "DelayKt.b(200L, this)" in pool
    assert "* 10" in connect and "+ 10" in connect
    pool_ast = ast.parse((ROOT / "custom_components/lepro_cloud/mqtt_pool.py").read_text())
    group_size = next(ast.literal_eval(node.value) for node in pool_ast.body
                      if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "DEVICES_PER_CONNECTION" for target in node.targets))
    assert group_size == 10
    header = (source / "data/network/intercept/HttpHeaderInterceptor.java").read_text()
    for name in ("Authorization", "App-Version", "App-Name", "Device-Model", "Device-System", "Timestamp", "Platform", "Language", "Slanguage", "GMT", "Screen-Size"):
        assert '\"' + name + '\"' in header, name
    # Retrofit declarations are the actual method/path contracts, not inferred URLs.
    routes = {
        "UserApi.java": [("POST", "/user/region"), ("POST", "/user/login"), ("GET", "/user/profile"), ("POST", "/web/token/region"), ("POST", "/web/token/refresh"), ("POST", "/inapp/token")],
        "DeviceApi.java": [("GET", "/family/list/timestamp/{timestamp}"), ("GET", "/v3/device/list/fid/{fid}/timestamp/{timestamp}"), ("GET", "/v3/scene/list/fid/{fid}/did/{did}/cid/{cid}/limit/{limit}/timestamp/{timestamp}"), ("GET", "v3/scene/list/fid/{fid}/gid/{gid}/cid/{cid}/limit/{limit}/timestamp/{timestamp}")],
        "GroupApi.java": [("GET", "/v3/group/list/fid/{fid}/type/{type}/timestamp/{timestamp}")],
        "AIApi.java": [("GET", "/v2/scene/list/fid/{fid}/did/{did}/timestamp/{timestamp}")],
        "ShareApi.java": [("POST", "/leffect/use")],
        "ProductApi.java": [("GET", "/pub/resources/config.series.json")],
    }
    for file, operations in routes.items():
        java = (source / "data/network/api" / file).read_text()
        for method, route in operations:
            assert f'@{method}("{route}")' in java, (file, route)
    # The source-derived branch table must retain every explicit series.
    block = pool.split("if (mqttdata instanceof DpStatusData)", 1)[1].split("DeliveryMessage deliveryMessage", 1)[0]
    source_series = {x.upper() for x in re.findall(r'Intrinsics.areEqual\(seriesType, "([^\"]+)"\)', block)}
    assert {row["series"] for row in evidence["series"]} == source_series
    spec = importlib.util.spec_from_file_location("apk_protocol_check", ROOT / "custom_components/lepro_cloud/protocol.py")
    protocol = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(protocol)
    for row in evidence["series"]:
        assert list(protocol.state_datapoints_for_series(row["series"])) == row["datapoints"], row["series"]
    assert list(protocol.SUBSCRIBE_SUFFIXES) == evidence["reply_suffixes"]
    # Check the latest APK's palette defaults as well as the older native witnesses.
    package = types.ModuleType("latest_apk_evidence")
    package.__path__ = [str(ROOT / "custom_components/lepro_cloud")]
    sys.modules[package.__name__] = package
    spec = importlib.util.spec_from_file_location("latest_apk_evidence.capabilities", ROOT / "custom_components/lepro_cloud/capabilities.py")
    capabilities = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = capabilities
    spec.loader.exec_module(capabilities)
    diy = (source / "lamp/ui/base/DiyBaseFragment.java").read_text().split("public void initView(", 1)[1]
    lengths = {}
    for match in re.finditer(r'case "([^\"]+)":(.*?)(?=case "|default:)', diy, re.DOTALL):
        constructor = re.search(r"new h\((\d+),", match[2])
        if constructor:
            lengths[match[1].upper()] = int(constructor[1])
    star = (source / "lamp/ui/fragment/PaletteDiyStarFragment.java").read_text()
    weights = [list(map(int, re.findall(r"\d+", row))) for row in re.findall(r"Integer\[\] \w+ = \{([^}]+)\}", star)]
    star_length = next(sum(row) for row in weights if len(row) == 48)
    lengths.update({"TB1": star_length, "TB1-PRO": star_length})
    assert lengths == capabilities.NATIVE_LENGTHS
    catalog = sys.modules["latest_apk_evidence.catalog"]
    configs = json.loads((decompiled / "resources/assets/config_response.json").read_text())
    assert catalog.PRODUCT_CONFIGS == [{k: row[k] for k in ("series", "effect", "colorPicker") if k in row} for row in configs]
    products = json.loads((decompiled / "resources/assets/series_response.json").read_text())
    assert catalog.E1_PRODUCT_SERIES == {row["pid"]: row["series"] for row in products if row.get("series") in {"E1-30", "E1-60", "E1-90"}}
    print(f"Verified {sum(map(len, routes.values()))} REST route declarations, {len(source_series)} pool series, random-ID default mask, subscription order, timing, shared header fields, product identities and 54 native length defaults")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("decompiled", type=Path)
    parser.add_argument("--inventory", type=Path)
    args = parser.parse_args()
    verify(args.decompiled)
    if args.inventory:
        args.inventory.write_text(json.dumps(request_inventory(), indent=2) + "\n")
