"""Tests for Lepro MQTT TLS setup."""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import sys
import threading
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
    paho_mqtt_client.Client = RecordingMqttClient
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


def _confirm_subscriptions(coordinator):
    """Deliver successful broker grants for existing connection fixtures."""
    client = coordinator.client
    for did, device in list(getattr(coordinator, "devices", {}).items()):
        if str(device.get("series", "")).upper() != "BC1" and not str(device.get("series", "")).startswith("S1-") and not any(
            topic == f"le/{did}/prp/get" for topic, _payload, _qos in client.publishes
        ):
            coordinator._run_pool_start(client, did)
    for did, device in list(getattr(coordinator, "devices", {}).items()):
        if str(device.get("series", "")).upper() != "BC1" and not any(
            topic.startswith(f"le/{did}/prp/") for topic, _qos in client.subscriptions
        ):
            coordinator._subscribe_device(client, did)
    for mid in list(getattr(coordinator, "_subscription_devices", {})):
        coordinator._on_subscribe(client, None, mid, [0] if str(coordinator.devices[coordinator._subscription_devices[mid]].get("series", "")).startswith("S1-") else [0] * 4, None)


def recording_tls_context(paths, password):
    """Record fixture PEM paths without parsing intentionally fake contents."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.fixture_inputs = {
        "ca_certs": str(paths["root"]), "certfile": str(paths["cert"]),
        "keyfile": str(paths["key"]), "keyfile_password": password,
        "tls_version": ssl.PROTOCOL_TLS_CLIENT,
    }
    return context


class RecordingMqttClient:
    last_instance: RecordingMqttClient | None = None

    def __init__(self, *_args: Any, **kwargs: Any) -> None:
        self.tls_kwargs: dict[str, Any] | None = None
        self.client_id = kwargs.get("client_id")
        self.subscriptions: list[tuple[str, int]] = []
        self.publishes: list[tuple[str, str, int]] = []
        self.connected_to: tuple[str, int, int] | None = None
        RecordingMqttClient.last_instance = self

    def tls_set(self, **kwargs: Any) -> None:
        self.tls_kwargs = kwargs

    def tls_set_context(self, context) -> None:
        self.tls_context = context
        self.tls_kwargs = context.fixture_inputs

    def reconnect_delay_set(self, **kwargs: Any) -> None:
        self.reconnect_delay = kwargs

    def connect_async(self, host: str, port: int, keepalive: int) -> None:
        self.connected_to = (host, port, keepalive)

    def subscribe(self, topic, qos=0) -> tuple[int, int]:
        if not hasattr(self, "subscription_batches"):
            self.subscription_batches = []
        self.subscription_batches.append(topic)
        if isinstance(topic, list):
            self.subscriptions.extend(topic)
        else:
            self.subscriptions.append((topic, qos))
        return (0, len(self.subscriptions))

    def publish(self, topic: str, payload: str, qos: int) -> None:
        self.publishes.append((topic, payload, qos))

    def loop_start(self) -> None:
        pass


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
    module._mqtt_tls_context = recording_tls_context
    return module


@pytest.mark.parametrize("host", [
    "mqtt-eu.lepro.com",
    # Sanitized endpoint-only evidence from a previously saved Lepro profile.
    "a2e6qc90e2cfr9-ats.iot.us-east-1.amazonaws.com",
])
def test_mqtt_start_uses_app_client_id_and_does_not_block_on_connection(host) -> None:
    client_module = _load_client_module()
    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.api = types.SimpleNamespace(secret="login-secret")
    coordinator.devices = {}
    coordinator.client = None
    coordinator.connected = False
    coordinator._stopping = False

    coordinator._start_mqtt(
        {"host": host, "port": 8883},
        {
            "root": "root-ca",
            "cert": "client-cert",
            "key": "private-key-placeholder",
            "key_password": "login-secret",
        },
    )

    mqtt_client = RecordingMqttClient.last_instance
    assert mqtt_client is not None
    assert mqtt_client.connected_to == (host, 8883, client_module.MQTT_KEEPALIVE)
    assert mqtt_client.connect_timeout == client_module.MQTT_CONNECT_TIMEOUT
    assert mqtt_client.reconnect_delay == {
        "min_delay": client_module.MQTT_RECONNECT_MIN_DELAY,
        "max_delay": client_module.MQTT_RECONNECT_MAX_DELAY,
    }
    assert mqtt_client.client_id == "lepro-app-login-secret"
    assert mqtt_client.tls_kwargs is not None
    assert mqtt_client.tls_kwargs["tls_version"] == ssl.PROTOCOL_TLS_CLIENT
    assert mqtt_client.tls_kwargs["keyfile_password"] == "login-secret"
    assert Path(mqtt_client.tls_kwargs["keyfile"]).read_text(encoding="utf-8") == (
        "private-key-placeholder"
    )
    coordinator.tmp.cleanup()


@pytest.mark.parametrize("scene_topic", ["getr", "rpt"])
def test_bc1_startup_retry_probes_only_bulbs_without_state(scene_topic):
    module = _load_client_module()
    coordinator = module.LeproCoordinator.__new__(module.LeproCoordinator)
    broker = coordinator.client = RecordingMqttClient()
    coordinator.devices = {str(i): {"series": "BC1", "type": 1} for i in range(1, 5)}
    coordinator.states = {"1": {"online": 1, "d1": 0}, "2": {"online": 1, "d1": 0}}
    coordinator._fresh = {"1", "2"}
    coordinator._stopping = False
    coordinator.connected = True
    coordinator._state_query_retries = 0
    coordinator.listeners = set()
    coordinator.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *args: fn(*args),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )

    # Reproduce #99: the other bulbs answer only our optional scene query.
    for did in ("3", "4"):
        coordinator._on_message(
            broker,
            None,
            types.SimpleNamespace(
                topic=f"le/{did}/prp/{scene_topic}", payload=b'{"d":{"d6":"scene"}}'
            ),
        )
        assert coordinator.device_available(did) == (scene_topic == "getr")
        assert "d1" not in coordinator.states[did]
    assert coordinator._devices_missing_initial_state() == {"3", "4"}
    coordinator._retry_missing_state(broker, 2)
    assert len(broker.publishes) == 8
    assert {topic for topic, _, _ in broker.publishes} == {
        f"le/{did}/prp/{suffix}"
        for did in ("3", "4")
        for suffix in ("get", "dsr/app/get")
    }
    for did in ("3", "4"):
        assert coordinator.device_available(did) == (scene_topic == "getr")
        assert (f"le/{did}/prp/dsr/app/get", '{"d":["d1"]}', 0) in broker.publishes
        assert (f"le/{did}/prp/get", '{"d":["d1"]}', 0) in broker.publishes
        assert (
            f"le/{did}/prp/dsr/app/get",
            '{"d":["d1","d2","d3","d4","d5","d50","d52","d53"]}',
            0,
        ) in broker.publishes
        coordinator._on_message(
            broker,
            None,
            types.SimpleNamespace(
                topic=f"le/{did}/prp/dsr/app/getr", payload=b'{"d":{"d1":0}}'
            ),
        )
        assert coordinator.device_available(did)
        assert coordinator.states[did]["d1"] == 0
        assert all(json.loads(message)["d"] != ["d6"] for _topic, message, _qos in broker.publishes)
    assert coordinator._devices_missing_initial_state() == set()


def test_bc1_power_probes_continue_every_40_seconds_and_stop_on_off_report():
    module = _load_client_module()
    scheduled = []

    def later(delay, callback, *args):
        handle = types.SimpleNamespace(
            delay=delay, callback=callback, args=args, cancelled=False
        )
        handle.cancel = lambda: setattr(handle, "cancelled", True)
        scheduled.append(handle)
        return handle

    co = module.LeproCoordinator(
        types.SimpleNamespace(
            loop=types.SimpleNamespace(
                call_later=later, call_soon_threadsafe=lambda f, *a: f(*a)
            )
        ),
        None,
        api=types.SimpleNamespace(),
    )
    broker = co.client = RecordingMqttClient()
    co.devices = {
        "1": {"series": "BC1", "type": 1},
        "2": {"series": "BC1", "type": 1},
        "3": {"series": "S1-5", "type": 1},
    }
    co.states = {"1": {"online": 1, "d1": 0}}
    co._fresh = {"1"}
    co.connected = True
    co._retry_missing_state(broker, 2)
    assert scheduled[-1].delay == 40
    broker.publishes.clear()
    for _ in range(3):
        handle = scheduled[-1]
        handle.callback(*handle.args)
        assert scheduled[-1].delay == 40
    assert (
        broker.publishes
        == [
            ("le/2/prp/dsr/app/get", '{"d":["d1"]}', 0),
            ("le/2/prp/get", '{"d":["d1"]}', 0),
        ]
        * 3
    )
    co._apply_report("2", {"online": 1, "d1": 0})
    # An unanswered S1 must not keep BC1 probes publishing.
    handle = scheduled[-1]
    before = len(scheduled)
    handle.callback(*handle.args)
    assert len(scheduled) == before
    assert len(broker.publishes) == 6  # A power reply does not invent a d6 query.
    assert co.states["2"]["d1"] == 0


@pytest.mark.parametrize("inactive", ["disconnect", "stopping", "old_client"])
def test_bc1_power_timer_ignores_inactive_connections(inactive):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    broker = co.client = RecordingMqttClient()
    co.devices = {"1": {"series": "BC1", "type": 1}}
    co.connected = inactive != "disconnect"
    co._stopping = inactive == "stopping"
    if inactive == "old_client":
        co.client = RecordingMqttClient()
    current_timer = co._initial_state_timer = object()
    co._retry_bc1_power(broker)
    assert not broker.publishes
    assert co._initial_state_timer is current_timer


def test_bc1_power_timer_is_cancelled_when_transport_stops():
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    cancelled = []
    co._initial_state_timer = types.SimpleNamespace(
        cancel=lambda: cancelled.append(True)
    )
    asyncio.run(co._stop_transport())
    assert cancelled == [True]
    assert co._initial_state_timer is None


def test_bc1_scene_only_connectivity_keeps_periodic_power_recovery_running():
    module = _load_client_module()
    coordinator = module.LeproCoordinator(
        types.SimpleNamespace(
            loop=types.SimpleNamespace(call_soon_threadsafe=lambda fn, *args: fn(*args))
        ),
        None,
        api=types.SimpleNamespace(),
    )
    coordinator.devices = {"123": {"series": "BC1", "type": 1}}
    coordinator.client = RecordingMqttClient()
    coordinator.connected = True
    coordinator._on_message(
        coordinator.client,
        None,
        types.SimpleNamespace(topic="le/123/prp/getr", payload=b'{"d":{"d6":"scene"}}'),
    )
    assert coordinator.device_available("123")
    assert module.infer_report({"d6": "scene"}, get_response=True) == {
        "d6": "scene",
        "online": 1,
    }
    coordinator._probe_unavailable_lights()
    assert json.loads(coordinator.client.publishes[0][1])["d"] == [
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
    ]
    assert coordinator.client.publishes[-1][0] == "le/123/prp/dsr/app/get"
    coordinator._on_message(
        coordinator.client,
        None,
        types.SimpleNamespace(topic="le/123/prp/getr", payload=b'{"d":{"d1":0}}'),
    )
    before = len(coordinator.client.publishes)
    coordinator._probe_unavailable_lights()
    assert len(coordinator.client.publishes) == before


@pytest.mark.parametrize("series", ["S1-5", "S1-30", "BC1"])
def test_mqtt_connect_uses_the_app_qos_zero_startup_request(series) -> None:
    client_module = _load_client_module()
    mqtt_client = RecordingMqttClient()
    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.capture_reports = {}
    coordinator._capture_queries = {}
    coordinator._capture_untagged = {}
    coordinator.devices = {"123": {"did": "123", "series": series, "type": 1}}
    coordinator.connected = False
    coordinator._stopping = False
    coordinator.states = {}
    coordinator.listeners = set()
    coordinator.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *args: fn(*args),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    coordinator._schedule_device_updates = lambda: None
    coordinator.client = mqtt_client

    coordinator._on_connect(mqtt_client, None, None, 0, None)

    _confirm_subscriptions(coordinator)
    assert coordinator.connected is True
    expected_subscriptions = [
        ("le/123/prp/rpt", 0),
        ("le/123/prp/setr", 0),
        ("le/123/prp/getr", 0),
        ("le/123/prp/dsr/app/getr", 0),
    ]
    assert mqtt_client.subscriptions == (expected_subscriptions if series == "BC1" else [expected_subscriptions[i] for i in (0, 2, 1, 3)])
    assert len(mqtt_client.publishes) == (4 if series == "BC1" else 3)
    topic, payload, qos = mqtt_client.publishes[0]
    assert qos == 0
    request = json.loads(payload)
    if series == "BC1":
        assert topic == "le/123/prp/get"
        assert isinstance(request["id"], int)
        assert request["d"] == ["online", "d1", "d2", "d3", "d4", "d5"]
        expected_probe = '{"d":["d1","d2","d3","d4","d5","d50","d52","d53"]}'
        assert mqtt_client.publishes[-1] == ("le/123/prp/dsr/app/get", expected_probe, 0)
    else:
        assert topic == "le/123/prp/get"
        assert type(request["id"]) is int and 0 <= request["id"] < 1_000_000_000
        assert request["d"] == ["online", "d1", "d2", "d3", "d4", "d5", "d50", "d52"]
        assert payload == json.dumps(request)
        assert not getattr(coordinator, "_s1_read_timers", {})
        assert mqtt_client.publishes[1][0] == "le/123/prp/get"
        assert mqtt_client.publishes[2] == (
            "le/123/prp/dsr/app/get",
            '{"d":["d1"]}',
            0,
        )

    coordinator._on_message(
        mqtt_client,
        None,
        types.SimpleNamespace(topic="le/123/prp/getr", payload=b'{"d":{"d53":30}}'),
    )
    assert not coordinator.device_available("123")
    coordinator._state_query_retries = 0
    before_retry = len(mqtt_client.publishes)
    coordinator._retry_missing_state(mqtt_client, 1)
    if series == "BC1":
        assert mqtt_client.publishes[-1] == (
            "le/123/prp/dsr/app/get",
            '{"d":["d1","d2","d3","d4","d5","d50","d52","d53"]}',
            0,
        )
    else:
        assert len(mqtt_client.publishes) == before_retry + 3

    # A power reply on getr is what marked the strip online on v0.2.11-2.
    assert not coordinator.device_available("123")
    coordinator._on_message(
        mqtt_client,
        None,
        types.SimpleNamespace(
            topic="le/123/prp/getr", payload=b'{"d":{"d1":1}}'
        ),
    )
    assert coordinator.device_available("123")
    assert coordinator.states["123"]["d1"] == 1
    if series != "BC1":
        assert coordinator.states["123"]["d53"] == 30


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_s1_control_three_startup_uses_legacy_reads_without_page_search(series) -> None:
    client_module = _load_client_module()
    mqtt_client = RecordingMqttClient()
    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.capture_reports = {}
    coordinator._capture_queries = {}
    coordinator._capture_untagged = {}
    coordinator.devices = {
        "123": {"did": "123", "series": series, "type": 1, "control": 3}
    }
    coordinator.connected = False
    coordinator._stopping = False
    coordinator.states = {}
    coordinator.listeners = set()
    coordinator.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *args: fn(*args),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    coordinator._schedule_device_updates = lambda: None
    coordinator.client = mqtt_client
    coordinator._on_connect(mqtt_client, None, None, 0, None)
    assert mqtt_client.publishes == []
    assert len(coordinator._pending_device_subscriptions["123"]) == 4
    _confirm_subscriptions(coordinator)
    assert len(mqtt_client.publishes) == 3
    assert json.loads(mqtt_client.publishes[1][1])["d"] == ["d53"]
    assert mqtt_client.publishes[2] == ("le/123/prp/dsr/app/get", '{"d":["d1"]}', 0)


def test_mqtt_pool_request_does_not_invent_scene_fields_for_unlisted_series() -> None:
    client_module = _load_client_module()
    mqtt_client = RecordingMqttClient()
    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.capture_reports = {}
    coordinator._capture_queries = {}
    coordinator._capture_untagged = {}
    coordinator.devices = {
        "tb2-1": {
            "did": "tb2-1",
            "series": "TB2",
            "scenes": [
                {
                    "notelight": {
                        "dp": "d50",
                        "res": "N01:P10001FF9700E1;",
                    }
                }
            ],
        }
    }
    coordinator.connected = False
    coordinator._stopping = False
    coordinator.states = {}
    coordinator.listeners = set()
    coordinator.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *args: fn(*args),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    coordinator._schedule_device_updates = lambda: None
    coordinator.client = mqtt_client

    coordinator._on_connect(mqtt_client, None, None, 0, None)

    _confirm_subscriptions(coordinator)
    request = json.loads(mqtt_client.publishes[0][1])
    assert request["d"] == ["online", "d1", "d2", "d3", "d4", "d5"]


def test_s1_search_status_ignores_scene_datapoints() -> None:
    client_module = _load_client_module()
    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.effect_types = {}
    device = {
        "series": "S1-5",
        "scenes": [{"striplight": {"dp": "d6", "res": "scene"}}],
    }
    assert coordinator._state_query_datapoints(device) == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
        "d50",
        "d52",
        "d53",
    )


def test_full_status_reply_marks_device_online_when_online_is_omitted() -> None:
    class InlineLoop:
        def call_soon_threadsafe(self, callback: Any, *args: Any) -> None:
            callback(*args)

    client_module = _load_client_module()
    coordinator = client_module.LeproCoordinator.__new__(client_module.LeproCoordinator)
    coordinator.states = {}
    coordinator.devices = {"light-1": {"did": "light-1"}}
    coordinator._stopping = False
    coordinator.hass = types.SimpleNamespace(loop=InlineLoop())
    notified: list[str] = []
    coordinator._notify = notified.append
    message = types.SimpleNamespace(
        topic="le/light-1/prp/getr",
        payload=b'{"d":{"d1":1,"d2":0,"d3":500,"d4":0,"d5":"00b403e803e8"}}',
    )

    coordinator._on_message(None, None, message)

    assert coordinator.states["light-1"]["online"] == 1


@pytest.mark.parametrize(
    ("topic", "payload", "expected"),
    [
        ("le/123/prp/getr", b'{"d":{"d1":0}}', "effective_online=1"),
        ("le/123/prp/getr", b'{"d":{"d1":"PRIVATE"}}', "report rejected"),
        ("le/123/prp/getr", b'{"d":["PRIVATE"]}', "state_not_object"),
        ("le/123/prp/getr", b'{"PRIVATE":1}', "outcome=missing_state"),
        ("le/123/prp/getr", b'{"c":0}', "outcome=command_response"),
        ("le/123/prp/getr", b'["PRIVATE"]', "outcome=envelope_not_object"),
        ("le/123/prp/getr", b"PRIVATE", "outcome=invalid_json_or_topic"),
        ("le/PRIVATE/prp/getr", b'{"d":{"d1":0}}', "outcome=unknown_device"),
        ("le/123/prp/PRIVATE", b'{"d":{"d1":0}}', "outcome=unexpected_topic"),
    ],
)
def test_receive_diagnostics_distinguish_arrival_and_rejection_without_secrets(
    topic, payload, expected, caplog
):
    module = _load_client_module()
    co = module.LeproCoordinator(
        types.SimpleNamespace(
            loop=types.SimpleNamespace(call_soon_threadsafe=lambda fn, *args: fn(*args))
        ),
        None,
        api=types.SimpleNamespace(secret="ACCOUNT_PRIVATE"),
    )
    co.devices = {"123": {"series": "BC1", "type": 1}}
    co.client = RecordingMqttClient()
    co.connected = True
    with caplog.at_level(logging.DEBUG):
        co._on_message(
            co.client, None, types.SimpleNamespace(topic=topic, payload=payload)
        )
    assert "outcome=arrived" in caplog.text
    assert expected in caplog.text
    assert "PRIVATE" not in caplog.text
    assert topic not in caplog.text
    if expected == "effective_online=1":
        assert co.states["123"]["d1"] == 0
        assert co.device_available("123")
    else:
        assert not co.states
    assert all("/set" not in path for path, _, _ in co.client.publishes)


def test_stale_receive_and_dispatch_are_visible_without_applying_state(caplog):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": "BC1", "type": 1}}
    co.client = RecordingMqttClient()
    old_client = object()
    with caplog.at_level(logging.DEBUG):
        co._on_message(
            old_client,
            None,
            types.SimpleNamespace(topic="le/123/prp/getr", payload=b'{"d":{"d1":0}}'),
        )
        co._dispatch_mqtt(old_client, co._apply_report, "123", {"d1": 0})
    assert "outcome=inactive_connection" in caplog.text
    assert "dispatch discarded: inactive_connection" in caplog.text
    assert not co.states


def test_unknown_device_and_topic_are_ignored() -> None:
    module = _load_client_module()
    coordinator = module.LeproCoordinator.__new__(module.LeproCoordinator)
    coordinator.devices = {"known": {}}
    coordinator.states = {}
    coordinator._stopping = False
    for topic in ("le/unknown/prp/rpt", "le/known/prp/bogus"):
        coordinator._on_message(
            None, None, types.SimpleNamespace(topic=topic, payload=b'{"d":{"d1":1}}')
        )
    assert coordinator.states == {}


def test_mqtt_callback_hides_session_secret_from_log_thread_name() -> None:
    module = _load_client_module()
    names = []
    callback = module._mqtt_callback(
        lambda: names.append(threading.current_thread().name)
    )
    thread = threading.Thread(
        target=callback, name="paho-mqtt-client-lepro-app-test-secret"
    )
    thread.start()
    thread.join()
    assert names == ["lepro-mqtt"]


def test_unavailable_light_timeout_adds_apk_online_probe_without_set() -> None:
    module = _load_client_module()
    co = module.LeproCoordinator.__new__(module.LeproCoordinator)
    co.client = RecordingMqttClient()
    co.devices = {"123": {"did": "123", "type": 1, "series": "S1-5"}}
    co.states = {}
    co._fresh = set()
    co._stopping = False
    co.connected = True
    co._command_lock = threading.Lock()
    co._pending_commands = {1: ("123", 0)}
    co.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda f, *a: f(*a),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    co._expire_command(1)
    assert [json.loads(payload)["d"] for _, payload, _ in co.client.publishes] == [
        ["online", "d1", "d2", "d3", "d4", "d5", "d50", "d52"], ["d53"], ["d1"],
    ]
    assert all(topic.endswith("/get") for topic, _, _ in co.client.publishes)


@pytest.mark.parametrize("power", [None, 0, 1])
def test_bc1_command_timeout_recovers_missing_power_without_setting_light(power):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.client = RecordingMqttClient()
    co.devices = {"123": {"series": "BC1", "type": 1}}
    co.states = {"123": {"online": 1, "d6": "scene"}}
    if power is not None:
        co.states["123"]["d1"] = power
    co._fresh = {"123"}
    co.connected = True
    co._pending_commands[7] = ("123", 0)
    assert co.device_available("123")
    co._expire_command(7)
    probes = [
        json.loads(payload)["d"]
        for topic, payload, _ in co.client.publishes
        if topic.endswith("/dsr/app/get")
    ]
    assert probes == (
        [["d1"], ["d1", "d2", "d3", "d4", "d5", "d50", "d52", "d53"]]
        if power is None
        else []
    )
    assert all(topic.endswith("/get") for topic, _, _ in co.client.publishes)
    assert co.states["123"].get("d1") == power
    assert not co._pending_commands


@pytest.mark.parametrize("failure", ["exception", "rejected"])
def test_bc1_full_probe_still_runs_when_power_probe_cannot_be_queued(failure):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": "BC1", "type": 1}}
    attempts = []

    def publish(topic, payload, *, qos):
        attempts.append((topic, json.loads(payload), qos))
        if len(attempts) == 1:
            if failure == "exception":
                raise OSError("broker unavailable")
            return types.SimpleNamespace(rc=1)
        return types.SimpleNamespace(rc=0)

    co.client = types.SimpleNamespace(publish=publish)
    co._probe_online("123")
    assert attempts == [
        ("le/123/prp/dsr/app/get", {"d": ["d1"]}, 0),
        ("le/123/prp/get", {"d": ["d1"]}, 0),
        (
            "le/123/prp/dsr/app/get",
            {"d": ["d1", "d2", "d3", "d4", "d5", "d50", "d52", "d53"]},
            0,
        ),
    ]


def test_idle_refresh_restores_s1_probe_without_changing_other_families():
    _, co = _subscription_coordinator()
    co.devices = {"102": {"series": "S1-5", "type": 1}, "103": {"series": "P1", "type": 2}}
    co.connected = True
    co._probe_unavailable_lights()
    assert co.client.publishes == [("le/102/prp/dsr/app/get", '{"d":["d1"]}', 0)]
    co._on_message(co.client, None, types.SimpleNamespace(
        topic="le/102/prp/dsr/app/getr", payload=b'{"d":{"d1":0}}'
    ))
    assert co.device_available("102")
    assert co.states["102"]["d1"] == 0
    co.client.publishes.clear()
    co._probe_unavailable_lights()
    assert co.client.publishes == []


def test_read_send_and_subscription_diagnostics_are_correlatable_and_private(caplog):
    module = _load_client_module()
    coordinator = module.LeproCoordinator.__new__(module.LeproCoordinator)
    coordinator.devices = {"PRIVATE_DEVICE": {"series": "BC1", "type": 1}}
    coordinator.client = RecordingMqttClient()
    coordinator._stopping = False
    caplog.set_level(logging.DEBUG)
    coordinator._check_subscription((0, 41), did="PRIVATE_DEVICE", kind="getr")
    coordinator._on_subscribe(coordinator.client, None, 41, [0], None)
    result = types.SimpleNamespace(mid=42, rc=0)
    coordinator._log_read_publish("PRIVATE_DEVICE", "state", result)
    coordinator._on_publish(coordinator.client, None, 42, 0, None)
    assert "device=1 topic_kind=getr mid=41 code=0" in caplog.text
    assert "subscription result: mid=41 codes=[0]" in caplog.text
    assert "device=1 request=state mid=42 qos=0" in caplog.text
    assert "publish sent: mid=42 qos=0 device_receipt=unconfirmed" in caplog.text
    assert "PRIVATE_DEVICE" not in caplog.text
    assert "le/" not in caplog.text


def test_retired_client_send_completion_is_not_reported(caplog):
    module = _load_client_module()
    coordinator = module.LeproCoordinator.__new__(module.LeproCoordinator)
    coordinator.client = RecordingMqttClient()
    coordinator._stopping = False
    caplog.set_level(logging.DEBUG)
    coordinator._on_publish(RecordingMqttClient(), None, 42, 0, None)
    coordinator._stopping = True
    coordinator._on_publish(coordinator.client, None, 43, 0, None)
    assert "publish sent" not in caplog.text


@pytest.mark.parametrize("power", [0, 1])
def test_bc1_minimal_get_reply_restores_actual_power_without_search_reply(power):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": "BC1", "type": 1}}
    co.client = RecordingMqttClient()
    co.connected = True
    co.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *args: fn(*args),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    co._schedule_device_updates = lambda: None
    co._probe_online("123")
    assert ("le/123/prp/get", '{"d":["d1"]}', 0) in co.client.publishes
    # Model a device that answers only the minimal ordinary GET. This is a
    # protocol-path regression, not a reproduction on the reporter's bulbs.
    co._on_message(
        co.client,
        None,
        types.SimpleNamespace(
            topic="le/123/prp/getr",
            payload=json.dumps({"d": {"d1": power}}).encode(),
        ),
    )
    assert co.states["123"]["d1"] == power
    assert co.device_available("123")
    assert "123" not in co._devices_missing_initial_state()


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize("power", [0, 1])
def test_s1_apk_online_probe_reply_marks_strip_available(series, power):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": series, "type": 1}}
    co.client = RecordingMqttClient()
    co.connected = True
    co.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *args: fn(*args),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    co._schedule_device_updates = lambda: None
    co._on_message(
        co.client,
        None,
        types.SimpleNamespace(topic="le/123/prp/getr", payload=b'{"d":{"d53":30}}'),
    )
    assert not co.device_available("123")
    co._probe_online("123")
    assert co.client.publishes == [("le/123/prp/dsr/app/get", '{"d":["d1"]}', 0)]
    co._on_message(
        co.client,
        None,
        types.SimpleNamespace(
            topic="le/123/prp/dsr/app/getr",
            payload=json.dumps({"d": {"d1": power}}).encode(),
        ),
    )
    assert co.states["123"]["d1"] == power
    assert co.device_available("123")
    assert "123" not in co._devices_missing_initial_state()


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize(
    ("topic", "expect_search"),
    [
        ("le/123/prp/rpt", True),
        ("le/123/prp/setr", True),
        ("le/123/prp/dsr/app/getr", True),
        ("le/123/prp/getr", False),
    ],
)
def test_s1_offline_status_uses_apk_search_device(series, topic, expect_search):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": series, "type": 1}}
    co.client = RecordingMqttClient()
    co.connected = True
    co.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *args: fn(*args),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    co._schedule_device_updates = lambda: None
    co._on_message(
        co.client,
        None,
        types.SimpleNamespace(
            topic=topic, payload=b'{"d":{"online":0,"d1":1}}'
        ),
    )
    search = (
        "le/123/prp/dsr/app/get",
        '{"d":["d1","d2","d3","d4","d5","d50","d52","d53"]}',
        0,
    )
    assert (search in co.client.publishes) is (expect_search and not series.startswith("S1-"))
    assert not co.device_available("123")


def test_unavailable_s1_command_timeout_searches_after_offline_status():
    module = _load_client_module()
    co = module.LeproCoordinator.__new__(module.LeproCoordinator)
    co.client = RecordingMqttClient()
    co.devices = {"123": {"did": "123", "type": 1, "series": "S1-5"}}
    co.states = {"123": {"online": 0}}
    co._fresh = {"123"}
    co._stopping = False
    co.connected = True
    co._command_lock = threading.Lock()
    co._pending_commands = {1: ("123", 0)}
    co.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda f, *a: f(*a),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    co._expire_command(1)
    assert [json.loads(payload)["d"] for _, payload, _ in co.client.publishes] == [
        ["online", "d1", "d2", "d3", "d4", "d5", "d50", "d52"], ["d53"], ["d1"],
    ]
    assert all(topic.endswith("/get") for topic, _, _ in co.client.publishes)


def _subscription_coordinator():
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *args: fn(*args),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    co._schedule_device_updates = lambda: None
    co.devices = {str(i): {"series": "BC1", "type": 1} for i in (1, 2)}
    co.client = RecordingMqttClient()
    return module, co


def test_startup_waits_for_each_devices_complete_subscription_grant():
    _, co = _subscription_coordinator()
    co._on_connect(co.client, None, None, 0, None)
    assert co.client.publishes == []
    mids = sorted(co._pending_device_subscriptions["1"])
    for mid in mids[:-1]:
        co._on_subscribe(co.client, None, mid, [0] * 4, None)
        assert co.client.publishes == []
    co._on_subscribe(co.client, None, mids[-1], [0] * 4, None)
    assert len(co.client.publishes) == 4
    assert all(topic.startswith("le/1/") for topic, _, _ in co.client.publishes)
    co._on_subscribe(co.client, None, mids[-1], [0] * 4, None)
    assert len(co.client.publishes) == 4
    _confirm_subscriptions(co)
    assert any(topic.startswith("le/2/") for topic, _, _ in co.client.publishes)


@pytest.mark.parametrize("codes", [[128], []])
def test_rejected_or_empty_subscription_grant_never_starts_reads(codes):
    _, co = _subscription_coordinator()
    co._on_connect(co.client, None, None, 0, None)
    mids = list(co._subscription_devices)
    co._on_subscribe(co.client, None, mids[0], codes, None)
    for mid in mids[1:]:
        co._on_subscribe(co.client, None, mid, [0] * 4, None)
    assert co.client.publishes == []
    assert co._subscriptions_failed
    assert not co.connected
    assert co._refresh_requested.is_set()


def test_missing_subscription_grant_times_out_without_sending_unreceivable_reads():
    _, co = _subscription_coordinator()
    co._on_connect(co.client, None, None, 0, None)
    co._retry_missing_state(co.client, 1)
    assert co._subscriptions_failed
    assert not co.connected
    assert co.client.publishes == []
    assert co._refresh_requested.is_set()


def test_s1_missing_subscription_grant_requests_reconnect():
    module = _load_client_module()
    co = module.LeproCoordinator.__new__(module.LeproCoordinator)
    co.devices = {"123": {"did": "123", "series": "S1-5", "type": 1, "control": 3}}
    co.client = RecordingMqttClient()
    co.connected = True
    co._stopping = False
    co.states = {}
    co._fresh = set()
    co.listeners = set()
    co._pending_device_subscriptions = {"123": {1, 2, 3, 4}}
    co._subscriptions_failed = False
    co.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(call_soon_threadsafe=lambda fn, *args: fn(*args))
    )
    co._refresh_requested = module.asyncio.Event()
    co._retry_missing_state(co.client, 1)
    assert co._subscriptions_failed
    assert not co.connected
    assert co._refresh_requested.is_set()
    assert co.client.publishes == []


def test_reconnect_requires_new_grants_and_ignores_old_client_and_mid():
    _, co = _subscription_coordinator()
    co._on_connect(co.client, None, None, 0, None)
    old_client = co.client
    co.client = RecordingMqttClient()
    co._on_connect(co.client, None, None, 0, None)
    for mid in list(co._subscription_devices):
        co._on_subscribe(old_client, None, mid, [0] * 4, None)
    co._on_subscribe(co.client, None, 999, [0] * 4, None)
    assert co.client.publishes == []
    _confirm_subscriptions(co)
    assert len(co.client.publishes) == 8


def test_quiet_lights_and_plugs_do_not_trigger_invented_periodic_reads():
    _, co = _subscription_coordinator()
    co.devices = {"1": {"series": "E1-60", "type": 1}, "2": {"series": "P1", "type": 2}}
    co.connected = True
    co.states = {did: {"d1": 0, "online": 1} for did in co.devices}
    co._fresh = set(co.devices)
    co._last_report_at = {did: 0 for did in co.devices}
    co._probe_unavailable_lights()
    assert co.client.publishes == []
    assert all(co.device_available(did) for did in co.devices)


def test_early_reports_cannot_bypass_subscription_barrier_or_cancel_timeout():
    _, co = _subscription_coordinator()
    co._on_connect(co.client, None, None, 0, None)
    timer = co._initial_state_timer
    for did in co.devices:
        co._apply_report(did, {"online": 1, "d1": 0})
    assert co.client.publishes == []  # No premature optional d6 read.
    assert co._initial_state_timer is timer
    co._retry_missing_state(co.client, 1)
    assert co._subscriptions_failed
    assert not co.connected


def test_unanswered_plug_does_not_trigger_an_invented_periodic_read():
    _, co = _subscription_coordinator()
    co.devices = {"1": {"series": "P1", "type": 2}}
    co.connected = True
    co._probe_unavailable_lights()
    assert co.client.publishes == []
    assert not co.device_available("1")
    assert co.states == {}


@pytest.mark.parametrize("host,port", [
    ("127.0.0.1", 8883), ("localhost", 8883),
    ("mqtt.lepro.com.attacker.invalid", 8883),
    ("mqtt.lepro.com", 1883), ("mqtt.lepro.com", True),
    ("mqtt.lepro.com", 8883.0), ("mqtt.lepro.com", "08883"),
    ("user@mqtt.lepro.com", 8883), ("mqtt.lepro.com/path", 8883),
])
def test_mqtt_refuses_untrusted_endpoint_before_client_creation(host, port):
    module = _load_client_module()
    co = module.LeproCoordinator.__new__(module.LeproCoordinator)
    with pytest.raises(module.LeproMqttError) as error:
        co._start_mqtt({"host": host, "port": port}, {})
    assert error.value.reason == ("invalid_mqtt_port" if host == "mqtt.lepro.com" else "invalid_mqtt_host")


@pytest.mark.parametrize("port", [8883, "8883"])
def test_mqtt_accepts_lepro_tls_endpoint(port):
    module = _load_client_module()
    assert module._validate_mqtt_endpoint({"host": "mqtt-eu.lepro.com", "port": port}) == ("mqtt-eu.lepro.com", 8883)


@pytest.mark.parametrize("host", [
    "endpoint-ats.iot.eu-west-1.amazonaws.com.attacker.invalid",
    "endpoint-ats.iot.eu-west-1.amazonaws.com/path",
    "user@endpoint-ats.iot.eu-west-1.amazonaws.com",
    "bucket.s3.eu-west-1.amazonaws.com",
    "ec2.eu-west-1.amazonaws.com", "amazonaws.com",
])
def test_mqtt_aws_allowlist_rejects_other_services_and_deceptive_hosts(host):
    module = _load_client_module()
    with pytest.raises(module.LeproMqttError) as error:
        module._validate_mqtt_endpoint({"host": host, "port": 8883})
    assert error.value.reason == "invalid_mqtt_host"


@pytest.mark.parametrize("method,reason", [
    ("tls_set_context", "mqtt_tls_setup_failed"),
    ("connect_async", "mqtt_connection_setup_failed"),
    ("loop_start", "mqtt_loop_start_failed"),
])
def test_mqtt_setup_failure_preserves_stage_and_cleans_up(method, reason, monkeypatch):
    module = _load_client_module()
    co = module.LeproCoordinator.__new__(module.LeproCoordinator)
    co.api = types.SimpleNamespace(secret="private-login-secret")
    def fail(*args, **kwargs):
        raise OSError("private-endpoint-and-certificate-detail")
    monkeypatch.setattr(RecordingMqttClient, method, fail)
    with pytest.raises(module.LeproMqttError) as caught:
        co._start_mqtt(
            {"host": "a2e6qc90e2cfr9-ats.iot.us-east-1.amazonaws.com", "port": "8883"},
            {"root": "root", "cert": "cert", "key": "key", "key_password": "password"},
        )
    assert caught.value.reason == reason
    assert "private" not in str(caught.value)
    assert co.client is None and co.tmp is None
    tls = RecordingMqttClient.last_instance.tls_kwargs
    if tls:
        assert not Path(tls["keyfile"]).exists()


@pytest.mark.parametrize("host,normalized", [
    ("MQTT-EU.LEPRO.COM", "mqtt-eu.lepro.com"),
    ("mqtt-eu.lepro.com.", "mqtt-eu.lepro.com"),
    ("ENDPOINT-ATS.IOT.EU-WEST-1.AMAZONAWS.COM.",
     "endpoint-ats.iot.eu-west-1.amazonaws.com"),
])
def test_mqtt_normalizes_allowed_dns_names(host, normalized):
    module = _load_client_module()
    assert module._validate_mqtt_endpoint({"host": host, "port": "8883"}) == (normalized, 8883)


@pytest.mark.parametrize("host", [
    "mqtt-eu.lepro.com..", " mqtt-eu.lepro.com", "mqtt-eu.lepro.com ",
    "MQTT.LEPRO.COM.ATTACKER.INVALID.", "127.0.0.1.",
])
def test_mqtt_dns_normalization_preserves_boundary_checks(host):
    module = _load_client_module()
    with pytest.raises(module.LeproMqttError):
        module._validate_mqtt_endpoint({"host": host, "port": 8883})


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_s1_immediate_subscription_and_disconnect_guards(series):
    _, co = _subscription_coordinator()
    co.devices = {"123": {"type": 1, "series": series}}
    co._on_connect(co.client, None, None, 0, None)
    assert len(co.client.subscriptions) == 4
    assert all(isinstance(packet, str) for packet in co.client.subscription_batches)
    assert co.client.publishes == []
    assert not co._pool_start_timers and not co._pool_subscribe_timers
    co._on_disconnect(co.client, None, None, 0, None)
    _confirm_subscriptions(co)
    assert co.client.publishes == []


@pytest.mark.parametrize("early", [False, True])
def test_mqtt_summary_correlates_socket_send_without_payloads(early, caplog):
    _, co = _subscription_coordinator()
    co.devices = {"private-device-id": {"series": "S1-30", "type": 1}}
    co.connected = True
    co.api.secret = "private-account-secret"
    did = "private-device-id"
    with caplog.at_level(logging.DEBUG):
        co._mqtt_summary_event(did, "subscriptions_acked")
        if early:
            co._on_publish(co.client, None, 17, None, None)
        co._log_read_publish(did, "state", types.SimpleNamespace(mid=17))
        if not early:
            co._on_publish(co.client, None, 17, None, None)
        co._on_message(co.client, None, types.SimpleNamespace(
            topic=f"le/{did}/prp/getr", payload=b'{"d":{"d53":30}}'
        ))
    assert co._mqtt_summaries[did] == {
        "subscriptions_acked": 1, "reads_queued": 1,
        "socket_sends": 1, "replies_received": 1,
    }
    assert not co.device_available(did)
    assert "private-device-id" not in caplog.text
    assert "private-account-secret" not in caplog.text
    assert "device_receipt=unconfirmed" in caplog.text
    assert "subscriptions_acked=1 reads_queued=1 socket_sends=1 replies_received=1" in caplog.text
    co._on_publish(object(), None, 18, None, None)
    assert co._mqtt_summaries[did]["socket_sends"] == 1
    co._on_connect(co.client, None, None, 0, None)
    assert co._mqtt_summaries == {}
    assert co._mqtt_read_mids == {}
    assert co._mqtt_early_sends == set()


@pytest.mark.parametrize("debug", [False, True])
def test_mqtt_connect_subscribes_only_the_apk_reply_topics(debug, caplog):
    _, co = _subscription_coordinator()
    co.devices = {"private-device": {"series": "E1-60", "type": 1}}
    with caplog.at_level(logging.DEBUG if debug else logging.INFO):
        co._on_connect(co.client, None, None, 0, None)
        co._subscribe_device(co.client, "private-device")
        assert (("le/private-device/prp/#", 0) in co.client.subscriptions) is debug
        assert [item for item in co.client.subscriptions if not item[0].endswith("/#")] == [
            ("le/private-device/prp/rpt", 0),
            ("le/private-device/prp/setr", 0),
            ("le/private-device/prp/getr", 0),
            ("le/private-device/prp/dsr/app/getr", 0),
        ]
        co._on_message(co.client, None, types.SimpleNamespace(
            topic="le/private-device/prp/private-secret/reply",
            payload=b'{"d":{"d1":1,"token":"private-payload"}}',
        ))
    assert co.states.get("private-device", {}) == {}
    assert not co.device_available("private-device")
    assert "private-secret" not in caplog.text
    assert "private-payload" not in caplog.text
    assert "private-device" not in caplog.text


@pytest.mark.parametrize("source,topic_id,matches", [
    ("private-device", "private-device", True),
    ("different-source", "private-device", False),
    ("private-device", "wrong-topic", False),
])
def test_routing_diagnostics_compare_discovery_and_wire_without_identifiers(source, topic_id, matches, caplog):
    _, co = _subscription_coordinator()
    co.devices = {"private-device": {"did": source, "series": "S1-30", "type": 1}}
    with caplog.at_level(logging.DEBUG):
        co._log_route_identity("private-device", f"le/{topic_id}/prp/get", "outgoing")
    assert f"topic_matches_discovery={matches}" in caplog.text
    for value in ["private-device", "different-source", "wrong-topic"]:
        assert value not in caplog.text
    assert "discovery_fingerprint=" in caplog.text
    old_salt = co._mqtt_route_salt
    co._on_connect(co.client, None, None, 0, None)
    assert co._mqtt_route_salt != old_salt



def test_startup_context_is_comparable_and_redacted(caplog):
    module, co = _subscription_coordinator()
    co.entry = types.SimpleNamespace(entry_id="local-private-key", data={"region": "europe"})
    co.api = types.SimpleNamespace(uid="private-account", token="private-token", secret="private-secret", region="europe")
    co.devices = {"private-device": {"did": "private-device", "fid": "private-home", "_family_ids": ["private-home"]}}
    profile = {"uid": "private-account", "mqtt": {"host": "private-broker", "port": "8883", "root": "private-root", "cert": "private-certificate"}}
    with caplog.at_level(logging.DEBUG):
        co._log_startup_context("discovery_complete", profile)
    for value in ["local-private-key", "private-account", "private-token", "private-secret", "private-device", "private-home", "private-broker", "private-root", "private-certificate"]:
        assert value not in caplog.text
    assert "login_account_matches=True" in caplog.text
    assert "source_id_matches_registry=True" in caplog.text
    other = module.LeproCoordinator(None, co.entry, api=co.api)
    assert other._startup_fingerprint("private-device") == co._startup_fingerprint("private-device")
    other.entry = types.SimpleNamespace(entry_id="another-local-key")
    other.__dict__.pop("_startup_context_key")
    assert other._startup_fingerprint("private-device") != co._startup_fingerprint("private-device")


@pytest.mark.parametrize("uid,expected", [(None, "None"), ("another-private-account", "False")])
def test_startup_context_reports_missing_or_mismatched_profile_identity(uid, expected, caplog):
    _, co = _subscription_coordinator()
    co.api = types.SimpleNamespace(uid="private-login-account")
    with caplog.at_level(logging.DEBUG):
        co._log_startup_context("discovery_complete", {"uid": uid})
    assert f"login_account_matches={expected}" in caplog.text
    assert "private-login-account" not in caplog.text
    assert "another-private-account" not in caplog.text


def test_startup_context_does_no_fingerprinting_when_debug_disabled(caplog):
    _, co = _subscription_coordinator()
    with caplog.at_level(logging.INFO):
        co._log_startup_context("before_auth")
    assert "_startup_context_key" not in co.__dict__
    assert "Lepro startup context" not in caplog.text


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_s1_retains_legacy_connection_backoff_with_current_tls_security(series):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace(secret="test-secret"))
    co.devices = {"123": {"series": series, "type": 1}}
    co._start_mqtt({"host": "mqtt-eu.lepro.com", "port": 8883}, {
        "root": "test-ca", "cert": "test-cert", "key": "test-key", "key_password": "test-secret",
    })
    try:
        assert co.client.reconnect_delay == {"min_delay": 2, "max_delay": 300}
        # Do not override Paho 2.1.0's five-second default on the legacy path.
        assert not hasattr(co.client, "connect_timeout")
        assert co.client.tls_kwargs["tls_version"] == ssl.PROTOCOL_TLS_CLIENT
        assert co.client.tls_context.minimum_version == ssl.TLSVersion.TLSv1_2
        assert co.client.tls_context.maximum_version == ssl.TLSVersion.MAXIMUM_SUPPORTED
        assert co.client.tls_context.verify_mode == ssl.CERT_REQUIRED
        assert co.client.tls_context.check_hostname
        assert co.client.client_id == "lepro-app-test-secret"
        assert co.client.connected_to == ("mqtt-eu.lepro.com", 8883, 20)
    finally:
        co.tmp.cleanup()


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_s1_waits_for_all_four_individual_grants(series):
    _, co = _subscription_coordinator()
    co.devices = {"123": {"series": series, "type": 1}}
    co._on_connect(co.client, None, None, 0, None)
    mids = list(co._subscription_devices)
    assert len(mids) == 4
    for mid in mids[:3]:
        co._on_subscribe(co.client, None, mid, [0], None)
        assert co.client.publishes == []
    co._on_subscribe(co.client, None, mids[3], [0], None)
    assert [json.loads(payload)["d"] for _, payload, _ in co.client.publishes] == [
        ["online", "d1", "d2", "d3", "d4", "d5", "d50", "d52"], ["d53"], ["d1"],
    ]
    assert co._mqtt_summaries["123"]["subscriptions_acked"] == 4


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_s1_final_grant_reads_on_paho_thread_before_ha_loop_turn(series):
    module = _load_client_module()
    queued = []
    loop = types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: queued.append((fn, args)),
        call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
    )
    co = module.LeproCoordinator(types.SimpleNamespace(loop=loop), None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": series, "type": 1}}
    co.client = RecordingMqttClient()
    co._on_connect(co.client, None, None, 0, None)
    assert not co.connected
    for mid in list(co._subscription_devices):
        co._on_subscribe(co.client, None, mid, [0], None)
    # HA has not processed a single callback: old -2 still sent all three reads.
    assert len(co.client.publishes) == 3
    assert [json.loads(body)["d"] for _, body, _ in co.client.publishes] == [
        ["online", "d1", "d2", "d3", "d4", "d5", "d50", "d52"], ["d53"], ["d1"],
    ]
    assert all(fn.__name__ != "_start_device_reads" for fn, _ in queued)
    co._on_message(co.client, None, types.SimpleNamespace(
        topic="le/123/prp/getr", payload=b'{"d":{"d1":0}}',
    ))
    while queued:
        fn, args = queued.pop(0)
        fn(*args)
    assert co.connected and co.device_available("123")
    assert co.states["123"]["d1"] == 0
    co._cancel_initial_state_retry()


def test_s1_late_grants_after_disconnect_do_not_publish_before_ha_catches_up():
    module = _load_client_module()
    queued = []
    co = module.LeproCoordinator(types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: queued.append((fn, args)),
    )), None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": "S1-30", "type": 1}}
    co.client = RecordingMqttClient()
    co._on_connect(co.client, None, None, 0, None)
    co._on_disconnect(co.client, None, None, 0, None)
    for mid in list(co._subscription_devices):
        co._on_subscribe(co.client, None, mid, [0], None)
    assert co.client.publishes == []


def test_s1_reconnect_before_ha_processes_old_disconnect_keeps_new_session_live():
    module = _load_client_module()
    queued = []
    co = module.LeproCoordinator(types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: queued.append((fn, args)),
        call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
    )), None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": "S1-30", "type": 1}}
    co.client = RecordingMqttClient()
    co._on_connect(co.client, None, None, 0, None)
    co._on_disconnect(co.client, None, None, 0, None)
    co._on_connect(co.client, None, None, 0, None)
    while queued:
        fn, args = queued.pop(0)
        fn(*args)
    assert co.connected and co._mqtt_session_live
    for mid in list(co._subscription_devices):
        co._on_subscribe(co.client, None, mid, [0], None)
    assert len(co.client.publishes) == 3
    co._cancel_initial_state_retry()


def test_obsolete_client_connect_failure_cannot_clear_live_s1_session():
    module = _load_client_module()
    queued = []
    co = module.LeproCoordinator(types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: queued.append((fn, args)),
    )), None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": "S1-30", "type": 1}}
    obsolete = RecordingMqttClient()
    co.client = RecordingMqttClient()
    co._on_connect(co.client, None, None, 0, None)
    before = len(queued)
    co._on_connect_fail(obsolete, None)
    assert co._mqtt_session_live
    assert len(queued) == before
    for mid in list(co._subscription_devices):
        co._on_subscribe(co.client, None, mid, [0], None)
    assert len(co.client.publishes) == 3


def test_s1_runtime_query_logs_family_and_optional_names_without_values(caplog):
    module = _load_client_module()
    caplog.set_level(logging.DEBUG, logger=module._LOGGER.name)
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"private-device-id": {"series": "S1-30", "type": 1}}
    co.effect_types = {"S1-30": "smartbulb"}
    co.client = RecordingMqttClient()
    assert co._publish_state_query(co.client, "private-device-id")
    assert "effect_family=smartbulb optional_datapoints=['d53', 'd6']" in caplog.text
    assert "private-device-id" not in caplog.text
    normal = next(record for record in caplog.records if record.getMessage().startswith("Lepro state query queued:"))
    assert "d53" not in normal.getMessage() and "d6" not in normal.getMessage()
