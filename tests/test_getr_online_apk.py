"""GET response semantics from APK MqttConnection.dealDpValue, not send fixtures."""

import json
import sys
import types

import pytest
from test_client_mqtt_tls import RecordingMqttClient, _load_client_module


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize("known_power", [None, 0, 1])
def test_length_only_s1_getr_stores_length_without_availability(series, known_power):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.hass = types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: fn(*args)
    ))
    co.client = RecordingMqttClient()
    co.connected = True
    co.devices = {"123": {"series": series, "type": 1}}
    if known_power is not None:
        co.states["123"] = {"d1": known_power, "online": 0}
    # Issue #53 Dec 27: each strip returned this field set three times.
    for length in [30, 30, 30]:
        co._on_message(co.client, None, types.SimpleNamespace(
            topic="le/123/prp/getr", payload=json.dumps({"d": {"d53": length}}).encode()
        ))
    assert not co.device_available("123")
    assert co.states["123"]["d53"] == 30
    if known_power is None:
        assert "d1" not in co.states["123"]
        assert "online" not in co.states["123"]
        assert sys.modules[module.__package__ + ".protocol"].state_is_on(co.states["123"]) is None
    else:
        assert co.states["123"]["d1"] == known_power
        assert co.states["123"].get("online", 0) == 0
    assert co.client.publishes
    assert "123" in co._devices_missing_initial_state()


@pytest.mark.parametrize("state", [{"d53": 30}, {"d2": 2}, {"d50": "pattern"}, {"d52": 700}])
def test_getr_infers_only_connectivity_for_missing_power(state):
    module = _load_client_module()
    assert module.infer_report(state, get_response=True) == {**state, "online": 1}
    assert "online" not in state


def test_getr_branch_uses_connection_evidence_not_payload_online():
    module = _load_client_module()
    assert module.infer_report({"d53": 30, "online": 0}, get_response=True) == {
        "d53": 30, "online": 1
    }
    assert module.infer_report({"online": 0}) == {"online": 0}


@pytest.mark.parametrize("suffix", ["rpt", "setr", "dsr/app/getr"])
def test_length_only_non_getr_does_not_invent_connectivity(suffix):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.hass = types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: fn(*args)
    ))
    co.client = RecordingMqttClient()
    co.connected = True
    co.devices = {"123": {"series": "S1-30", "type": 1}}
    co._on_message(co.client, None, types.SimpleNamespace(
        topic="le/123/prp/" + suffix, payload=b'{"d":{"d53":30}}'
    ))
    assert not co.device_available("123")
    assert "d1" not in co.states["123"]
    assert co.client.publishes == []


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_no_report_does_not_make_device_available(series):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": series, "type": 1}}
    co.connected = True
    assert not co.device_available("123")
    assert co.states == {}


def test_camera_privacy_reply_does_not_use_light_getr_online_branch():
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.hass = types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: fn(*args)
    ))
    co.client = RecordingMqttClient()
    co.connected = True
    co.devices = {"123": {"series": "S1-30", "type": 1}}
    co._on_message(co.client, None, types.SimpleNamespace(
        topic="le/123/prp/getr", payload=b'{"d":{"d204":1,"d53":30}}'
    ))
    assert not co.device_available("123")
    assert "d1" not in co.states["123"]
