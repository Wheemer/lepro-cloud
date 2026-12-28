"""Reproduce the reported command/report sequence without modeling vendor wakeup."""
import json
import types
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_client_mqtt_tls import RecordingMqttClient, _load_client_module


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize("power", [0, 1])
def test_user_command_and_unsolicited_report_recover_without_a_command_ack(series, power):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"did": "123", "type": 1, "series": series},
                  "124": {"did": "124", "type": 1, "series": series}}
    class Broker(RecordingMqttClient):
        def publish(self, topic, payload, qos=0):
            super().publish(topic, payload, qos)
            return types.SimpleNamespace(rc=0, mid=len(self.publishes))
    co.client = Broker()
    co.connected = True
    class Timer:
        def cancel(self):
            pass
    co.hass = types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: fn(*args),
        call_later=lambda *args: Timer()))
    co._probe_online("123")
    co._query_device("123")
    assert not co.device_available("123")
    assert all(topic.endswith("/get") for topic, _, _ in co.client.publishes)
    assert not co.states  # Queuing/sending reads proves no device state.

    co.command("123", {"d1": power})
    topic, payload, qos = co.client.publishes[-1]
    packet = json.loads(payload)
    assert topic == "le/123/prp/set" and qos == 0
    assert packet == {"id": packet["id"], "d": {"d1": power}}
    assert type(packet["id"]) is int
    assert not co.device_available("123")  # SET queue success is not state.

    def report(did, suffix, body):
        co._on_message(co.client, None, types.SimpleNamespace(
            topic=f"le/{did}/prp/{suffix}", payload=json.dumps(body).encode()))

    # A separate device can report at the same time, with no attributable command.
    report("124", "rpt", {"d": {"d1": 0, "d2": 2, "d3": 400, "d4": 500, "d5": "000003e803e8"}})
    assert co.device_available("124")
    assert not co.device_available("123")
    assert packet["id"] in co._pending_commands

    # Jonathan's recovery evidence is an unsolicited rpt, not a matching ACK.
    report("123", "rpt", {"d": {"d1": power}})
    assert co.device_available("123")
    assert co.states["123"]["d1"] == power
    assert packet["id"] in co._pending_commands
    report("123", "getr", {"d": {"d53": 30}})
    assert co.device_available("123")
    assert co.states["123"]["d1"] == power
    assert co.states["123"]["d53"] == 30

    # An absent ACK only schedules read recovery; it never repeats the SET.
    co._expire_command(packet["id"])
    assert co.device_available("123")
    assert sum(topic.endswith("/set") for topic, _, _ in co.client.publishes) == 1
    assert co.states["123"]["d1"] == power


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_apk_raw_reads_and_regular_get_and_set_contract(series):
    fixture = json.loads((Path(__file__).parent / "fixtures/apk-s1-read-write-contract.json").read_text())
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"did": "123", "type": 1, "series": series}}
    co.connected = True
    co.hass = types.SimpleNamespace(loop=Mock())
    class Broker(RecordingMqttClient):
        def publish(self, topic, payload, qos=0):
            super().publish(topic, payload, qos)
            return types.SimpleNamespace(rc=0, mid=len(self.publishes))
    co.client = Broker()
    co._probe_online("123")
    assert co.client.publishes[0] == ("le/123/prp/dsr/app/get", fixture["get_online"], 0)
    co._publish_capture_refresh(co.client, "123")
    assert co.client.publishes[-1] == ("le/123/prp/dsr/app/get", fixture["search_device"], 0)
    co.client.publishes.clear()
    co._query_device("123")
    topic, payload, qos = co.client.publishes[0]
    assert topic == "le/123/prp/get" and qos == 0
    packet = json.loads(payload)
    assert set(packet) == {"id", "d"}
    assert type(packet["id"]) is int
    assert packet["d"] == fixture["pool_state"]
    for power in (0, 1):
        co.command("123", {"d1": power})
        topic, payload, qos = co.client.publishes[-1]
        packet = json.loads(payload)
        assert topic == "le/123/prp/set" and qos == 0
        assert set(packet) == {"id", "d"}
        assert packet["d"] == {"d1": power}
    assert not co.states


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_control_three_s1_reads_match_apk_search_device(series):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"did": "123", "type": 1, "series": series, "control": 3}}
    co.client = RecordingMqttClient()
    co.connected = True
    co._stopping = False
    co.states = {}
    co.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_soon_threadsafe=lambda fn, *args: fn(*args),
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
        )
    )
    co._schedule_device_updates = lambda: None
    co._publish_state_query(co.client, "123")
    co._probe_online("123")
    fixture = json.loads(
        Path(__file__).with_name("fixtures").joinpath("apk-s1-read-write-contract.json").read_text()
    )
    assert json.loads(co.client.publishes[0][1])["d"] == fixture["pool_state"]
    assert co.client.publishes[1] == (
        "le/123/prp/dsr/app/get",
        fixture["get_online"],
        0,
    )
    assert co.client.publishes[2] == (
        "le/123/prp/dsr/app/get",
        fixture["search_device"],
        0,
    )
    assert all(
        not (topic.endswith("/prp/get") and json.loads(payload)["d"] in (["d1"], ["d53"]))
        for topic, payload, _ in co.client.publishes
    )
