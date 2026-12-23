"""Tests for Lepro REST request timestamps."""

from __future__ import annotations

import asyncio
import sys
import types
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

import pytest


def _install_client_import_stubs() -> None:
    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []
    homeassistant_core = types.ModuleType("homeassistant.core")
    homeassistant_core.HomeAssistant = object
    homeassistant_const = types.ModuleType("homeassistant.const")
    homeassistant_const.Platform = types.SimpleNamespace(
        BINARY_SENSOR="binary_sensor",
        BUTTON="button",
        LIGHT="light",
        SELECT="select",
        SWITCH="switch",
        TEXT="text",
    )
    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda hass: None

    paho = types.ModuleType("paho")
    paho_mqtt = types.ModuleType("paho.mqtt")
    paho_mqtt_client = types.ModuleType("paho.mqtt.client")
    paho_mqtt_client.CallbackAPIVersion = types.SimpleNamespace(VERSION2=2)
    paho_mqtt_client.MQTT_ERR_SUCCESS = 0
    paho_mqtt_client.Client = object
    paho_mqtt_client.ConnectFlags = object
    paho_mqtt_client.DisconnectFlags = object
    paho_mqtt_client.MQTTMessage = object
    paho_mqtt_client.Properties = object
    paho_mqtt_client.ReasonCode = object

    sys.modules.setdefault("homeassistant", homeassistant)
    sys.modules["homeassistant.core"] = homeassistant_core
    sys.modules["homeassistant.const"] = homeassistant_const
    sys.modules.setdefault(
        "homeassistant.helpers", types.ModuleType("homeassistant.helpers")
    )
    sys.modules["homeassistant.helpers.aiohttp_client"] = aiohttp_client
    sys.modules.setdefault("paho", paho)
    sys.modules["paho.mqtt"] = paho_mqtt
    sys.modules["paho.mqtt.client"] = paho_mqtt_client


def _load_client_module() -> Any:
    _install_client_import_stubs()
    package = types.ModuleType("custom_components.lepro_cloud")
    package.__path__ = [
        str(Path(__file__).resolve().parents[1] / "custom_components" / "lepro_cloud")
    ]
    sys.modules.setdefault("custom_components", types.ModuleType("custom_components"))
    sys.modules["custom_components.lepro_cloud"] = package
    client_path = Path(package.__path__[0]) / "client.py"
    spec = spec_from_file_location("custom_components.lepro_cloud.client", client_path)
    assert spec and spec.loader
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeResponse:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self._payload = payload
        self.status = status

    async def json(self, **_kwargs: Any) -> Any:
        return self._payload

    async def text(self) -> str:
        return str(self._payload)

    def release(self) -> None:
        pass


class RecordingSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = responses
        self.requests: list[dict[str, Any]] = []

    async def request(
        self,
        method: str,
        url: str,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> FakeResponse:
        self.requests.append(
            {"method": method, "url": url, "data": data, "headers": headers, **kwargs}
        )
        return self.responses.pop(0)

    async def get(
        self, url: str, headers: dict[str, str] | None = None, **kwargs: Any
    ) -> FakeResponse:
        self.requests.append(
            {"method": "GET", "url": url, "data": None, "headers": headers, **kwargs}
        )
        return self.responses.pop(0)


def _api(client_module: Any, session: RecordingSession) -> Any:
    api = client_module.LeproApi.__new__(client_module.LeproApi)
    api._session = session
    api._host = "api-eu-iot.lepro.com"
    api.token = None
    api.uid = None
    api.secret = None
    return api


def test_login_body_and_headers_use_unix_seconds(monkeypatch: Any) -> None:
    client_module = _load_client_module()
    monkeypatch.setattr(client_module.time, "time", lambda: 1720000000.789)
    session = RecordingSession(
        [
            FakeResponse(
                {
                    "code": 0,
                    "data": {"token": "token", "uid": "uid", "secret": "secret"},
                }
            )
        ]
    )
    api = _api(client_module, session)

    asyncio.run(api.async_login("fake@example.invalid", "fake-password"))

    request = session.requests[0]
    assert request["url"] == "https://api-eu-iot.lepro.com/user/login"
    assert request["data"]["timestamp"] == "1720000000"
    assert len(request["data"]["timestamp"]) == 10
    assert request["data"]["mac"].startswith("02:")
    assert request["data"]["mac"] != "00:00:00:00:00:00"
    assert request["headers"]["Timestamp"] == "1720000000"
    assert len(request["headers"]["Timestamp"]) == 10


def test_discovery_urls_use_unix_seconds(monkeypatch: Any) -> None:
    client_module = _load_client_module()
    monkeypatch.setattr(client_module.time, "time", lambda: 1720000000.789)
    session = RecordingSession(
        [
            FakeResponse({"code": 0, "data": [{"fid": "family-1"}]}),
            FakeResponse({"code": 0, "data": [{"did": "device-1"}]}),
        ]
    )
    api = _api(client_module, session)

    assert asyncio.run(api.async_devices()) == [
        {"did": "device-1", "fid": "family-1", "_family_ids": ["family-1"]}
    ]

    assert session.requests[0]["url"].endswith("/family/list/timestamp/1720000000")
    assert session.requests[1]["url"].endswith(
        "/v3/device/list/fid/family-1/timestamp/1720000000"
    )


def test_login_application_error_is_response_error(monkeypatch: Any) -> None:
    client_module = _load_client_module()
    monkeypatch.setattr(client_module.time, "time", lambda: 1720000000.789)
    session = RecordingSession(
        [FakeResponse({"code": -101, "msg": "Timestamp requires 10 digits"})]
    )
    api = _api(client_module, session)

    try:
        asyncio.run(api.async_login("fake@example.invalid", "fake-password"))
    except client_module.LeproResponseError:
        pass
    else:
        raise AssertionError("expected LeproResponseError")


def test_product_config_http_failure_becomes_nonfatal_api_error() -> None:
    client_module = _load_client_module()
    session = RecordingSession([FakeResponse({"message": "unavailable"}, status=503)])
    api = _api(client_module, session)

    try:
        asyncio.run(api.async_product_configs())
    except client_module.LeproApiError:
        pass
    else:
        raise AssertionError("expected LeproApiError")

    assert session.requests[0]["url"].endswith("/pub/resources/config.series.json")


def test_mqtt_setup_failure_cleans_up_certificates_and_is_retryable(
    monkeypatch: Any, tmp_path: Path
) -> None:
    client_module = _load_client_module()
    created: list[Path] = []

    class TempDirectory:
        def __init__(self, prefix: str) -> None:
            self.name = str(tmp_path / prefix)
            Path(self.name).mkdir()
            created.append(Path(self.name))

        def cleanup(self) -> None:
            for path in Path(self.name).iterdir():
                path.unlink()
            Path(self.name).rmdir()

    class FailingMqttClient:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def tls_set_context(self, _context: Any) -> None:
            pass

        def reconnect_delay_set(self, **_kwargs: Any) -> None:
            pass

        def connect_async(self, *_args: Any) -> None:
            pass

        def loop_start(self) -> int:
            return 1

        def disconnect(self) -> None:
            pass

    from test_client_mqtt_tls import recording_tls_context
    monkeypatch.setattr(client_module, "_mqtt_tls_context", recording_tls_context)
    monkeypatch.setattr(client_module.tempfile, "TemporaryDirectory", TempDirectory)
    monkeypatch.setattr(client_module.mqtt, "Client", FailingMqttClient)
    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.api = types.SimpleNamespace(secret="test-secret")
    coordinator.tmp = None
    coordinator.client = None
    coordinator._on_connect = lambda *_args: None
    coordinator._on_connect_fail = lambda *_args: None
    coordinator._on_disconnect = lambda *_args: None
    coordinator._on_message = lambda *_args: None

    try:
        coordinator._start_mqtt(
            {"host": "mqtt-eu.lepro.com", "port": 8883},
            {
                "root": "-----BEGIN CERTIFICATE-----\nroot",
                "cert": "-----BEGIN CERTIFICATE-----\ncert",
                "key": "-----BEGIN PRIVATE KEY-----\nkey",
                "key_password": "secret",
            },
        )
    except client_module.LeproMqttError as err:
        assert str(err) == "Lepro MQTT network loop could not start"
    else:
        raise AssertionError("expected LeproMqttError")

    assert coordinator.tmp is None
    assert coordinator.client is None
    assert created and not created[0].exists()


def test_mqtt_disconnect_notifies_entities_of_availability_change() -> None:
    client_module = _load_client_module()
    queued: list[tuple[Any, tuple[Any, ...]]] = []

    class Loop:
        def call_soon_threadsafe(self, callback: Any, *args: Any) -> None:
            queued.append((callback, args))

    notified: list[str] = []
    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.hass = types.SimpleNamespace(loop=Loop())
    coordinator.devices = {"light-1": {"did": "light-1"}}
    coordinator.listeners = {notified.append}
    coordinator.connected = True
    coordinator._stopping = False

    coordinator._on_disconnect(None, None, None, 1, None)

    assert coordinator.connected is True  # Only the event-loop callback mutates state.
    assert len(queued) == 1
    callback, args = queued.pop()
    callback(*args)
    assert coordinator.connected is False
    assert notified == ["light-1"]


def test_certificate_http_failure_becomes_retryable_api_error() -> None:
    client_module = _load_client_module()
    api = _api(
        client_module, RecordingSession([FakeResponse("unavailable", status=503)])
    )

    try:
        asyncio.run(api.async_text("https://static.lepro.com/client.pem"))
    except client_module.LeproApiError as err:
        assert str(err) == "Lepro certificate download failed"
    else:
        raise AssertionError("expected LeproApiError")


def test_shared_effect_uses_app_route_and_matches_requested_device():
    client = _load_client_module()
    data = {
        "dvcs": [
            {"did": "other", "dp": "d50", "command": "wrong"},
            {"did": "light", "dp": "d50", "command": "pattern"},
        ]
    }
    session = RecordingSession(
        [FakeResponse({"code": 0, "data": data}) for _ in range(2)]
    )
    api = _api(client, session)
    assert asyncio.run(api.async_shared_effect("light", "share+code")) == {
        "dp": "d50",
        "res": "pattern",
    }
    request = session.requests[0]
    assert request["method"] == "POST"
    assert request["url"].endswith(
        "/leffect/use?code=share%2Bcode&did=light&platform=app"
    )
    assert request["data"] is None
    with pytest.raises(client.LeproResponseError, match="no shared effect"):
        asyncio.run(api.async_shared_effect("missing", "share+code"))


def test_device_scene_url_uses_the_app_scene_endpoint(monkeypatch: Any) -> None:
    client_module = _load_client_module()
    monkeypatch.setattr(client_module.time, "time", lambda: 1720000000.789)
    session = RecordingSession([FakeResponse({"code": 0, "data": []})])
    api = _api(client_module, session)

    assert (
        asyncio.run(
            api.async_device_scenes({"fid": "family-1", "did": "device-1"}, cursor=7)
        )
        == []
    )
    assert session.requests[0]["url"].endswith(
        "/v3/scene/list/fid/family-1/did/device-1/cid/7/limit/6/timestamp/1720000000"
    )


def test_scene_request_encodes_ids_as_individual_path_segments(
    monkeypatch: Any,
) -> None:
    client = _load_client_module()
    monkeypatch.setattr(client.time, "time", lambda: 1720000000.789)
    session = RecordingSession(
        [FakeResponse({"code": 0, "data": {"list": []}}) for _ in range(3)]
    )
    api = _api(client, session)

    async def request_catalogues() -> None:
        device = {"fid": "home/?", "did": "strip#%"}
        await api.async_device_scenes(device)
        await api.async_legacy_device_scenes(device)
        await api.async_device_scenes({"fid": "home/?", "_scene_group_id": "group/#"})

    asyncio.run(request_catalogues())
    assert [
        request["url"].removeprefix("https://api-eu-iot.lepro.com")
        for request in session.requests
    ] == [
        "/v3/scene/list/fid/home%2F%3F/did/strip%23%25/cid/0/limit/6/timestamp/1720000000",
        "/v2/scene/list/fid/home%2F%3F/did/strip%23%25/timestamp/1720000000",
        "/v3/scene/list/fid/home%2F%3F/gid/group%2F%23/cid/0/limit/6/timestamp/1720000000",
    ]


def test_v3_and_v2_scene_requests_use_android_headers(monkeypatch: Any) -> None:
    client = _load_client_module()
    monkeypatch.setattr(client.time, "time", lambda: 1720000000.789)
    session = RecordingSession(
        [FakeResponse({"code": 0, "data": {"list": []}}) for _ in range(4)]
    )
    api = _api(client, session)
    api.token = "fixture-token"
    device = {"fid": "home", "did": "light"}

    async def request_catalogues() -> None:
        await api.async_device_scenes(device)
        await api.async_legacy_device_scenes(device)
        await api.async_device_scenes({"fid": "home", "_scene_group_id": "group"})
        await api.async_profile()

    asyncio.run(request_catalogues())
    expected = {
        "App-Name": "Lepro",
        "App-Version": "1.0.9.270",
        "Authorization": "Bearer fixture-token",
        "Device-Model": "google/panther/Pixel 7/14",
        "Device-System": "14",
        "GMT": "+0",
        "Language": "en",
        "Platform": "2",
        "Screen-Size": "1080*2400",
        "Slanguage": "en",
        "Timestamp": "1720000000",
        "User-Agent": "LE/1.0.9.270 (Android; google/panther/Pixel 7/14; OkHttp/4.2.1)",
    }
    assert all(request["headers"] == expected for request in session.requests[:3])
    profile_headers = session.requests[-1]["headers"]
    assert profile_headers == {
        "App-Name": "Lepro", "App-Version": "1.0.9.269", "Platform": "2",
        "Language": "en", "Slanguage": "en", "Timestamp": "1720000000",
        "User-Agent": "LE/1.0.9.269 (Home Assistant)",
        "Authorization": "Bearer fixture-token", "token": "fixture-token",
    }


def test_scene_response_keeps_apk_list_and_logs_only_counts(caplog) -> None:
    client = _load_client_module()
    favorite = {
        "id": 7,
        "cid": 9,
        "groupName": "private favorite",
        "striplight": {"dp": "d50", "res": "private payload"},
    }
    session = RecordingSession(
        [FakeResponse({"code": 0, "data": {"list": [favorite, None]}})]
    )
    api = _api(client, session)
    with caplog.at_level("DEBUG", logger=client.__name__):
        assert asyncio.run(
            api.async_device_scenes({"fid": "private home", "did": "private strip"})
        ) == [favorite]
    assert "scope=device first_page=True returned=2 accepted=1" in caplog.text
    assert "private" not in caplog.text


def test_empty_catalogue_logs_context_and_source_counts_without_private_data(caplog):
    client = _load_client_module()
    session = RecordingSession(
        [FakeResponse({"code": 0, "data": {"list": []}}) for _ in range(3)]
    )
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    co.api = _api(client, session)
    co.api.token = "private-token"
    co.api.default_scene_family = "private-home"
    co.devices = {
        "private-strip": {
            "fid": "private-home",
            "_family_ids": ["private-home"],
            "series": "S1-30",
            "type": 1,
            "scenes": [{"name": "private-pattern"}],
        }
    }

    with caplog.at_level("DEBUG", logger=client.__name__):
        asyncio.run(co._load_device_scenes())

    assert (
        "discovered_home=True reported_home=True app_default_home=True" in caplog.text
    )
    for scope in ("device", "device_v2"):
        assert (
            f"scope={scope} first_page=True returned=0 accepted=0 device=1 family=1"
            in caplog.text
        )
    assert "device=1 embedded=1 direct=0 merged=1" in caplog.text
    assert "family=1 groups=0 lights=1" in caplog.text
    assert "private-" not in caplog.text


@pytest.mark.parametrize("series", ["S1-5", "S1-30", "S1-PRO-5", "S2-5", "TB1", None])
def test_light_empty_first_page_uses_unpaginated_apk_v2_list(
    series: str | None,
) -> None:
    client = _load_client_module()
    favourite = {
        "id": 4,
        "cid": 7,
        "groupName": "Favourite",
        "striplight": {"dp": "d50", "res": "original-pattern"},
    }
    session = RecordingSession(
        [
            FakeResponse({"code": 0, "data": {"list": []}}),
            FakeResponse({"code": 0, "data": {"list": [favourite]}}),
        ]
    )
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    co.api = _api(client, session)
    device = {"did": "strip", "_family_ids": ["home"], "series": series, "type": 1}

    assert asyncio.run(co._collect_scene_pages(device)) == [favourite]
    v3, v2 = session.requests
    assert v3["method"] == v2["method"] == "GET"
    assert "/v3/scene/list/fid/home/did/strip/cid/0/limit/6/timestamp/" in v3["url"]
    assert "/v2/scene/list/fid/home/did/strip/timestamp/" in v2["url"]


@pytest.mark.parametrize("device_type,group", [(2, None), (1, "group")])
def test_v2_fallback_skips_plugs_and_groups(device_type, group) -> None:
    client = _load_client_module()
    session = RecordingSession([FakeResponse({"code": 0, "data": {"list": []}})])
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    co.api = _api(client, session)
    device = {
        "did": "strip",
        "fid": "home",
        "type": device_type,
        "_scene_group_id": group,
    }
    assert asyncio.run(co._collect_scene_pages(device)) == []
    assert len(session.requests) == 1


def test_s1_v2_unavailable_keeps_successful_empty_v3_result() -> None:
    client = _load_client_module()
    session = RecordingSession(
        [
            FakeResponse({"code": 0, "data": {"list": []}}),
            FakeResponse({"code": 0, "data": {"list": []}}, status=404),
        ]
    )
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    co.api = _api(client, session)
    device = {"did": "strip", "fid": "home", "series": "S1-30", "type": 1}
    assert asyncio.run(co._collect_scene_pages(device)) == []
    assert len(session.requests) == 2


def test_scene_lookup_missing_home_is_not_an_empty_catalog() -> None:
    client = _load_client_module()
    session = RecordingSession([])
    api = _api(client, session)
    with pytest.raises(client.LeproResponseError, match="missing its home or target"):
        asyncio.run(api.async_device_scenes({"did": "strip"}))
    assert not session.requests


def test_device_scene_loader_follows_the_app_cursor() -> None:
    client_module = _load_client_module()
    calls: list[int] = []
    pages = {
        0: [{"cid": 1}, {"cid": 2}],
        2: [{"cid": 3}],
        3: [],
    }

    async def async_device_scenes(
        _device: Any, *, cursor: int = 0
    ) -> list[dict[str, int]]:
        calls.append(cursor)
        return pages[cursor]

    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.api = types.SimpleNamespace(async_device_scenes=async_device_scenes)
    coordinator.devices = {"device-1": {"did": "device-1", "type": 1}}

    asyncio.run(coordinator._load_device_scenes())
    assert calls == [0, 2, 3]
    assert coordinator.devices["device-1"]["scenes"] == [
        {"cid": 1},
        {"cid": 2},
        {"cid": 3},
    ]


def test_account_region_lookup_uses_the_app_bootstrap_endpoint(
    monkeypatch: Any,
) -> None:
    client_module = _load_client_module()
    monkeypatch.setattr(client_module.time, "time", lambda: 1720000000.789)
    session = RecordingSession(
        [FakeResponse({"code": 0, "data": {"apiHost": "api-eu-iot.lepro.com"}})]
    )
    monkeypatch.setattr(client_module, "async_get_clientsession", lambda _hass: session)

    region = asyncio.run(
        client_module.LeproApi.async_resolve_region(object(), "user@example.invalid")
    )

    assert region == "europe"
    request = session.requests[0]
    assert request["method"] == "POST"
    assert request["url"] == "https://api-iot.lepro.com/user/region"
    assert request["data"] == {
        "account": "user@example.invalid",
        "timestamp": "1720000000",
    }


def test_coordinator_reuses_authenticated_api_without_second_login() -> None:
    client_module = _load_client_module()

    class Api:
        token = "token"
        secret = "secret"
        uid = "uid"
        login_calls = 0

        async def async_login(self, _username: str, _password: str) -> None:
            self.login_calls += 1

        async def async_profile(self) -> dict[str, Any]:
            return {
                "mqtt": {
                    "host": "mqtt-eu.lepro.com",
                    "port": 8883,
                    "root": "root",
                    "cert": "cert",
                }
            }

        async def async_devices(self) -> list[dict[str, Any]]:
            return []

        async def async_product_configs(self) -> list[dict[str, Any]]:
            return []

    class Hass:
        def async_create_background_task(self, coroutine: Any, _name: str) -> Any:
            return asyncio.create_task(coroutine)

        async def async_add_executor_job(self, target: Any, *args: Any) -> Any:
            return target(*args)

    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.hass = Hass()
    coordinator.entry = types.SimpleNamespace(
        data={"username": "user@example.invalid", "password": "password"}
    )
    coordinator.api = Api()
    coordinator.devices = {}
    coordinator.effect_types = {}
    coordinator._stopping = False
    coordinator._reauth_requested = False
    coordinator._refresh_requested = asyncio.Event()
    coordinator._load_device_scenes = lambda: _empty_async()
    coordinator._resolve_certs = _dummy_certs
    coordinator._start_mqtt = lambda _info, _certs: None

    assert asyncio.run(coordinator.async_start()) is None
    assert coordinator.api.login_calls == 0


async def _empty_async() -> None:
    return None


def test_stop_cleans_loop_and_certificates_after_disconnect_error() -> None:
    module = _load_client_module()
    calls: list[str] = []

    class Client:
        def disconnect(self) -> None:
            calls.append("disconnect")
            raise RuntimeError("injected failure")

        def loop_stop(self) -> None:
            calls.append("loop_stop")

    class Tmp:
        def cleanup(self) -> None:
            calls.append("cleanup")

    class Hass:
        async def async_add_executor_job(self, target: Any, *args: Any) -> Any:
            return target(*args)

    coordinator = module.LeproCoordinator.__new__(module.LeproCoordinator)
    coordinator.hass = Hass()
    coordinator.client = Client()
    coordinator.tmp = Tmp()
    coordinator.connected = True
    try:
        asyncio.run(coordinator.async_stop())
    except module.LeproMqttError as err:
        assert err.reason == "mqtt_shutdown_failed"
        assert "injected failure" not in str(err)
    else:
        raise AssertionError("disconnect failure must remain visible")
    assert calls == ["disconnect", "loop_stop", "cleanup"]
    assert coordinator.client is None
    assert coordinator.tmp is None
    assert coordinator.connected is False


async def _dummy_certs(_info: Any, _key: str, _password: str) -> dict[str, str]:
    return {}


@pytest.mark.parametrize("url", [
    "http://api-eu-iot.lepro.com/client.pem",
    "https://api-eu-iot.lepro.com:8443/client.pem",
    "https://api-eu-iot.lepro.com.attacker.invalid/client.pem",
    "https://lepro.com.attacker.invalid/client.pem",
    "https://127.0.0.1/client.pem",
    "https://user:password@api-eu-iot.lepro.com/client.pem",
    "https://api-eu-iot.lepro.com:bad/client.pem",
    "https://api-eu-iot.lepro.com/client.pem#fragment",
    "https://-bad.lepro.com/client.pem",
    "https://a2e6qc90e2cfr9-ats.iot.us-east-1.amazonaws.com/client.pem",
])
def test_certificate_refuses_unsafe_destinations_before_request(url):
    module = _load_client_module()
    session = RecordingSession([])
    api = _api(module, session)
    with pytest.raises(module.LeproApiError):
        asyncio.run(api.async_text(url))
    assert session.requests == []


def test_certificate_keeps_validated_profile_destination_and_isolates_credentials():
    module = _load_client_module()
    session = RecordingSession([FakeResponse("PEM"), FakeResponse("PEM")])
    api = _api(module, session)
    api.token = "test-token"
    for host in ("api-eu-iot.lepro.com", "static.lepro.com"):
        assert asyncio.run(api.async_text(f"https://{host}/client.pem")) == "PEM"
    assert session.requests[0]["headers"]["Authorization"] == "Bearer test-token"
    assert session.requests[0]["headers"]["token"] == "test-token"
    assert session.requests[1]["headers"] == {}
    assert [request["url"] for request in session.requests] == [
        "https://api-eu-iot.lepro.com/client.pem", "https://static.lepro.com/client.pem",
    ]


@pytest.mark.parametrize("location", ["http://static.lepro.com/cert", "https://attacker.invalid/cert", "//127.0.0.1/cert"])
def test_certificate_refuses_unsafe_redirect_before_following(location):
    module = _load_client_module()
    redirect = FakeResponse("", status=302)
    redirect.headers = {"Location": location}
    session = RecordingSession([redirect])
    api = _api(module, session)
    with pytest.raises(module.LeproApiError):
        asyncio.run(api.async_text("https://api-eu-iot.lepro.com/cert"))
    assert len(session.requests) == 1


def test_certificate_redirect_rechecks_origin_and_never_forwards_token():
    client_module = _load_client_module()
    redirect = FakeResponse("", status=302)
    redirect.headers = {"Location": "https://static.lepro.com/client.pem"}
    session = RecordingSession([redirect, FakeResponse("PEM")])
    api = _api(client_module, session)
    api.token = "test-token"
    assert asyncio.run(api.async_text("https://api-eu-iot.lepro.com/cert")) == "PEM"
    assert session.requests[0]["headers"]["Authorization"] == "Bearer test-token"
    assert session.requests[1]["headers"] == {}


def test_certificate_same_origin_redirect_retains_authentication():
    client_module = _load_client_module()
    redirect = FakeResponse("", status=307)
    redirect.headers = {"Location": "/client.pem"}
    session = RecordingSession([redirect, FakeResponse("PEM")])
    api = _api(client_module, session)
    api.token = "test-token"
    assert asyncio.run(api.async_text("https://api-eu-iot.lepro.com/cert")) == "PEM"
    assert session.requests[1]["url"] == "https://api-eu-iot.lepro.com/client.pem"
    assert session.requests[1]["headers"]["Authorization"] == "Bearer test-token"


def test_certificate_redirect_loop_is_bounded():
    client_module = _load_client_module()
    redirect = FakeResponse("", status=302)
    redirect.headers = {"Location": "/cert"}
    session = RecordingSession([redirect] * 6)
    api = _api(client_module, session)
    try:
        asyncio.run(api.async_text("https://api-eu-iot.lepro.com/cert"))
    except client_module.LeproApiError as err:
        assert str(err) == "Lepro certificate redirect limit exceeded"
    else:
        raise AssertionError("expected bounded redirect failure")
    assert len(session.requests) == 6


@pytest.mark.parametrize("failure_kind", ["permission", "network", "invalid_list"])
def test_incomplete_family_keeps_devices_from_accessible_family(failure_kind) -> None:
    module = _load_client_module()
    api = module.LeproApi.__new__(module.LeproApi)

    async def request(_method, path):
        if path.startswith("/family/list"):
            return {"list": [{"fid": "owned"}, {"fid": "failed"}]}
        if "/owned/" in path:
            return {"list": [{"did": "123", "type": 1}]}
        if failure_kind == "permission":
            raise module.LeproResponseError("denied", code=-904)
        if failure_kind == "network":
            raise module.LeproApiError("timeout")
        return {"list": None}

    api._request = request
    assert [device["did"] for device in asyncio.run(api.async_devices())] == ["123"]
    assert api.discovery_incomplete


@pytest.mark.parametrize("auth_failure", [True, False])
def test_discovery_raises_when_no_family_can_be_read(auth_failure) -> None:
    module = _load_client_module()
    api = module.LeproApi.__new__(module.LeproApi)
    error = module.LeproAuthError if auth_failure else module.LeproApiError

    async def request(_method, path):
        if path.startswith("/family/list"):
            return {"list": [{"fid": "failed"}]}
        raise error("family lookup failed")

    api._request = request
    with pytest.raises(error):
        asyncio.run(api.async_devices())


def test_bulb_pool_request_does_not_append_scene_payload() -> None:
    module = _load_client_module()
    coordinator = module.LeproCoordinator.__new__(module.LeproCoordinator)
    assert coordinator._state_query_datapoints({"type": 1, "series": "B1"}) == (
        "online", "d1", "d2", "d3", "d4", "d5"
    )


def test_mqtt_dispatch_discards_callbacks_from_replaced_client() -> None:
    module = _load_client_module()
    coordinator = module.LeproCoordinator.__new__(module.LeproCoordinator)
    old, new = object(), object()
    coordinator.client = new
    coordinator._stopping = False
    calls = []
    coordinator._dispatch_mqtt(old, calls.append, "old")
    coordinator._dispatch_mqtt(new, calls.append, "new")
    assert calls == ["new"]


def test_individual_favorites_include_home_selected_by_apk() -> None:
    module = _load_client_module()
    api = module.LeproApi.__new__(module.LeproApi)
    coordinator = module.LeproCoordinator.__new__(module.LeproCoordinator)
    coordinator.api = api
    favourite = {
        "cid": 3,
        "name": "Direct favourite",
        "striplight": {
            "dp": "d50",
            "res": "N01:P1000100FF00F210001003CU3V3000640000E1;",
        },
    }
    incompatible = {"cid": 2, "name": "Other family scene"}
    paths = []

    async def request(method, path):
        assert method == "GET"
        paths.append(path)
        if "/family/list/" in path:
            return {"list": [{"fid": "app-default"}, {"fid": "discovery"}]}
        if "/device/list/fid/app-default/" in path:
            return {"list": []}
        if "/device/list/fid/discovery/" in path:
            return {
                "list": [
                    {"did": "strip", "fid": "discovery", "series": "E1-60", "type": 1}
                ]
            }
        assert "/scene/list/" in path and "/did/strip/" in path
        if "/fid/app-default/" in path and "/cid/0/" in path:
            return {"list": [favourite]}
        if "/fid/discovery/" in path and "/cid/0/" in path:
            return {"list": [incompatible]}
        return {"list": []}

    api._request = request
    (device,) = asyncio.run(api.async_devices())
    assert device["_family_ids"] == ["discovery"]
    scenes = asyncio.run(coordinator._async_device_scenes(device))
    assert scenes == [
        {**incompatible, "_family_id": "discovery"},
        {**favourite, "_family_id": "app-default"},
    ]
    assert "/fid/discovery/did/strip/cid/0/" in paths[3]
    assert "/fid/app-default/did/strip/cid/0/" in paths[5]


@pytest.mark.parametrize(
    "home_fields",
    [
        {},
        {"_family_ids": [None, ""]},
        {"_family_ids": [], "fid": "home"},
    ],
)
def test_s1_scene_lookup_recovers_sparse_device_metadata(home_fields) -> None:
    client = _load_client_module()
    favourite = {
        "id": 1,
        "cid": 7,
        "name": "Direct favourite",
        "striplight": {"dp": "d50", "res": "app-pattern"},
    }
    session = RecordingSession(
        [
            FakeResponse({"code": 0, "data": {"list": [favourite]}}),
            FakeResponse({"code": 0, "data": {"list": []}}),
        ]
    )
    coordinator = client.LeproCoordinator.__new__(client.LeproCoordinator)
    coordinator.api = _api(client, session)
    coordinator.api.default_scene_family = "home"
    device = {"series": "S1-30", "type": 1, **home_fields}
    coordinator.devices = {"strip": device}

    asyncio.run(coordinator._load_device_scenes())

    assert device["scenes"] == [{**favourite, "_family_id": "home"}]
    assert len(session.requests) == 2
    for request, cursor in zip(session.requests, (0, 7), strict=True):
        assert f"/fid/home/did/strip/cid/{cursor}/limit/6/" in request["url"]


def test_scene_budget_preserves_first_page_on_initial_s1_load(monkeypatch):
    module = _load_client_module()
    monkeypatch.setattr(module, "SCENE_PAGE_BUDGET", 0.01)
    coordinator = module.LeproCoordinator.__new__(module.LeproCoordinator)
    favourite = {"cid": 1, "name": "Direct favourite"}
    cursors = []

    async def get_page(_device, cursor):
        cursors.append(cursor)
        if cursor == 0:
            return [favourite]
        await asyncio.Event().wait()

    coordinator.api = types.SimpleNamespace(async_device_scenes=get_page)
    device = {"did": "strip", "series": "S1-5", "_family_ids": ["home"]}
    assert asyncio.run(coordinator._async_device_scenes(device)) == [
        {**favourite, "_family_id": "home"}
    ]
    assert cursors == [0, 1]


def test_scene_loader_preserves_valid_records_from_mixed_vendor_page():
    module = _load_client_module()
    api = module.LeproApi.__new__(module.LeproApi)
    favourite = {"cid": 1, "striplight": {"dp": "d50", "res": "wire-pattern"}}

    async def request(_method, _path):
        return {"list": [None, favourite, "malformed"]}

    api._request = request
    device = {"did": "strip", "fid": "home"}
    assert asyncio.run(api.async_device_scenes(device)) == [favourite]


@pytest.mark.parametrize("stage", ["login", "profile", "devices"])
@pytest.mark.parametrize("code,repeats", [(-900, False), (-900, True), (-203, False)])
def test_startup_token_retry_is_bounded_and_replaces_rejected_session(stage, code, repeats):
    from unittest.mock import AsyncMock
    module = _load_client_module()

    async def run():
        calls = []
        attempts = 0
        co = module.LeproCoordinator.__new__(module.LeproCoordinator)
        co.entry = types.SimpleNamespace(data={"username": "user", "password": "password"})
        co._stopping = False
        co.api = types.SimpleNamespace(token=None, secret=None, uid=None, region="europe")
        async def login(username, password):
            nonlocal attempts
            assert co.api.token is None and co.api.secret is None and co.api.uid is None
            attempts += 1
            calls.append("login")
            if stage == "login" and (attempts == 1 or repeats):
                raise module.LeproAuthError("private", code=code, http_status=401)
            co.api.token = f"token-{attempts}"
            co.api.secret = f"secret-{attempts}"
            co.api.uid = "uid"
        async def read(which):
            calls.append(which)
            if which == stage and (attempts == 1 or repeats):
                raise module.LeproAuthError("private", code=code, http_status=401)
            if which == "devices":
                return []
            return {"mqtt": {"host": "mqtt.lepro.com", "port": 8883, "root": "root", "cert": "cert"}}
        co.api.async_login = login
        co.api.async_profile = lambda: read("profile")
        co.api.async_devices = lambda: read("devices")
        co._load_product_configs = AsyncMock()
        co._load_device_scenes = AsyncMock()
        co._resolve_certs = AsyncMock(return_value={})
        co._async_start_mqtt = AsyncMock()
        co._maintain_session = AsyncMock()
        co.hass = types.SimpleNamespace(
            async_add_executor_job=AsyncMock(return_value="key"),
            async_create_background_task=lambda coro, name: asyncio.create_task(coro),
        )
        if code == -900 and not repeats:
            await co.async_start()
            assert attempts == 2
            co._async_start_mqtt.assert_awaited_once()
            assert co._mqtt_secret == "secret-2"
            await co._maintenance_task
        else:
            with pytest.raises(module.LeproAuthError):
                await co.async_start()
            assert attempts == (2 if code == -900 else 1)
            co._async_start_mqtt.assert_not_awaited()
    asyncio.run(run())


def test_legacy_app_startup_does_not_attempt_password_retry():
    from unittest.mock import AsyncMock
    module = _load_client_module()
    co = module.LeproCoordinator.__new__(module.LeproCoordinator)
    co.entry = types.SimpleNamespace(data={"auth_implementation": module.DOMAIN})
    co._stopping = False
    co.api = types.SimpleNamespace(async_restore_session=AsyncMock(side_effect=module.LeproAuthError("private", code=-900)))
    with pytest.raises(module.LeproAuthError):
        asyncio.run(co.async_start())
    assert co.api.async_restore_session.await_count == 1


def test_startup_joins_cancelled_discovery_before_relogin():
    from unittest.mock import AsyncMock
    module = _load_client_module()
    async def run():
        co = module.LeproCoordinator.__new__(module.LeproCoordinator)
        co.entry = types.SimpleNamespace(data={"username": "user", "password": "password"})
        co._stopping = False
        co.api = types.SimpleNamespace(token="cached-token", secret="cached-secret", uid="uid", region="europe")
        started = asyncio.Event()
        cancelled = asyncio.Event()
        async def profile():
            await started.wait()
            raise module.LeproAuthError("private", code=-900)
        async def devices():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        async def login(*args):
            assert cancelled.is_set()
            assert co.api.token is None
            raise module.LeproAuthError("private", code=-203)
        co.api.async_profile = profile
        co.api.async_devices = devices
        co.api.async_login = AsyncMock(side_effect=login)
        with pytest.raises(module.LeproAuthError) as caught:
            await co.async_start()
        assert caught.value.code == -203
        co.api.async_login.assert_awaited_once()
    asyncio.run(run())


@pytest.mark.parametrize("source", ["api-na-iot.lepro.com", "static.lepro.com"])
def test_certificate_regional_routing_preserves_encoded_path_and_query(source):
    module = _load_client_module()
    session = RecordingSession([FakeResponse("PEM")])
    api = _api(module, session)
    api.token = "test-token"
    assert asyncio.run(api.async_text(
        f"https://{source}/certs/a%2Fb.pem?signature=a%2Bb&version=2"
    )) == "PEM"
    request = session.requests[0]
    assert request["url"] == (
        f"https://{source}/certs/a%2Fb.pem?signature=a%2Bb&version=2"
    )
    if source == "api-eu-iot.lepro.com":
        assert request["headers"]["Authorization"] == "Bearer test-token"
    else:
        assert request["headers"] == {}


@pytest.mark.parametrize("reference", ["/certs/client.pem", "certs/client.pem", "//static.lepro.com/certs/client.pem", "HTTPS://static.lepro.com/certs/client.pem"])
def test_certificate_retrofit_references_use_regional_https(reference):
    module = _load_client_module()
    session = RecordingSession([FakeResponse("PEM")])
    api = _api(module, session)
    api.token = "fixture-token"
    assert asyncio.run(api.async_text(reference)) == "PEM"
    from urllib.parse import urlsplit
    request = session.requests[0]
    expected_host = urlsplit(reference).hostname or "api-eu-iot.lepro.com"
    assert urlsplit(request["url"]).hostname == expected_host
    assert urlsplit(request["url"]).path == "/certs/client.pem"
    if expected_host == "api-eu-iot.lepro.com":
        assert request["headers"]["Authorization"] == "Bearer fixture-token"
    else:
        assert request["headers"] == {}


@pytest.mark.parametrize("reference", ["//attacker.invalid/cert.pem", "//user:password@static.lepro.com/cert.pem", "/cert.pem#fragment"])
def test_relative_certificate_reference_cannot_bypass_host_or_fragment_checks(reference):
    module = _load_client_module()
    session = RecordingSession([])
    api = _api(module, session)
    with pytest.raises(module.LeproApiError):
        asyncio.run(api.async_text(reference))
    assert session.requests == []


def test_public_product_configuration_preserves_anonymous_working_request():
    module = _load_client_module()
    session = RecordingSession([FakeResponse([{"series": "S1-30", "colorPicker": "diy2", "effect": "striplight"}])])
    api = _api(module, session)
    api.token = "private-account-token"
    result = asyncio.run(api.async_product_configs())
    assert result[0]["series"] == "S1-30"
    assert session.requests[0]["url"] == "https://api-eu-iot.lepro.com/pub/resources/config.series.json"
    assert session.requests[0]["headers"] == {}
