"""Restored compatibility paths, capture isolation and callback ordering."""
import asyncio
import json
import types

import pytest
from test_client_mqtt_tls import RecordingMqttClient, _load_client_module
from test_client_rest_timestamps import FakeResponse, RecordingSession, _api


def coordinator(series="S1-5"):
    module = _load_client_module()
    co = module.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"did": "123", "type": 1, "series": series}}
    co.client = RecordingMqttClient()
    co.connected = True
    co.hass = types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: fn(*args),
        call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None)))
    return module, co


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_synchronous_subacks_wait_for_all_reply_routes(series):
    _, co = coordinator(series)
    class Immediate(RecordingMqttClient):
        def subscribe(self, topic, qos=0):
            result = super().subscribe(topic, qos)
            co._on_subscribe(self, None, result[1], [0], None)
            assert not any(
                topic == "le/123/prp/dsr/app/get" for topic, _, _ in self.publishes
            )
            return result
    broker = co.client = Immediate()
    co._on_connect(broker, None, None, 0, None)
    assert len(broker.subscriptions) == 4
    assert not co._pending_device_subscriptions
    assert ("le/123/prp/dsr/app/get", '{"d":["d1"]}', 0) in broker.publishes
    assert any(
        topic == "le/123/prp/get" and json.loads(payload)["d"] == ["d53"]
        for topic, payload, _ in broker.publishes
    )
    assert any(
        topic == "le/123/prp/get" and "d1" in json.loads(payload)["d"]
        for topic, payload, _ in broker.publishes
    )
    assert co._mqtt_summaries["123"]["subscriptions_acked"] == 4


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_capture_never_combines_reply_topics_or_post_attempt_fragments(series):
    _, co = coordinator(series)
    co.states["123"] = {"d52": 100}
    identifier = co.request_capture_state("123")
    co._update_capture_report("123", {"d50": "new-pattern"}, None, "getr")
    co._update_capture_report("123", {"d52": 900}, None, "dsr/app/getr")
    assert "123" not in co.capture_reports
    assert co._capture_untagged["123"]["candidate"] is None
    co.finish_capture_state("123", identifier)
    co._update_capture_report("123", {"d50": "new-pattern"}, None, "getr")
    co._update_capture_report("123", {"d52": 900}, None, "getr")
    assert "123" not in co.capture_reports


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_confirmed_ordinary_getr_capture_ignores_cached_brightness(series):
    _, co = coordinator(series)
    co.states["123"] = {"d52": 100}
    co.request_capture_state("123")
    for fields in ({"d52": 900}, {"d50": "new-pattern"}):
        co._update_capture_report("123", fields, None, "getr")
    assert "123" not in co.capture_reports
    co._update_capture_report("123", {"d50": "other-pattern"}, None, "rpt")
    for _ in range(2):
        co._update_capture_report("123", {"d50": "other-pattern"}, None, "getr")
        co._update_capture_report("123", {"d52": 750}, None, "getr")
    assert co.capture_reports["123"] == ("other-pattern", 750)
    assert co._mqtt_summaries["123"]["reads_queued"] >= 2


@pytest.mark.parametrize("series,expected", [("P1", ["d1"]),
    ("STV1", ["d2", "d52", "d53", "d150", "d151", "d153", "d154", "d157", "d172"])])
def test_separate_page_reads_are_queued_only_after_suback(series, expected):
    _, co = coordinator(series)
    co._on_connect(co.client, None, None, 0, None)
    assert not co.client.publishes
    for mid in list(co._subscription_devices):
        co._on_subscribe(co.client, None, mid, [0], None)
    assert json.loads(co.client.publishes[-1][1])["d"] == expected


def test_product_configuration_redirect_is_refused_without_following():
    module = _load_client_module()
    session = RecordingSession([FakeResponse([], status=302)])
    api = _api(module, session)
    with pytest.raises(module.LeproApiError):
        asyncio.run(api.async_product_configs())
    assert len(session.requests) == 1
    assert session.requests[0]["allow_redirects"] is False


def test_synchronous_suback_rejection_does_not_start_reads():
    _, co = coordinator()
    class Rejecting(RecordingMqttClient):
        def subscribe(self, topic, qos=0):
            result = super().subscribe(topic, qos)
            co._on_subscribe(self, None, result[1], [128], None)
            return result
    broker = co.client = Rejecting()
    co._on_connect(broker, None, None, 0, None)
    assert not broker.publishes
    assert co._subscriptions_failed
