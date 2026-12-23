"""Wire contracts transcribed from the APK, independently of query builders."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from test_client_mqtt_tls import RecordingMqttClient, _load_client_module
from test_platform_devices import _load_module

EVIDENCE = json.loads((Path(__file__).parent / "fixtures/apk-270-mqtt-requests.json").read_text())
QUERY_CASES = {row["series"]: row["datapoints"] for row in EVIDENCE["series"]}


@pytest.mark.parametrize("series", [row["series"] for row in EVIDENCE["series"]] + ["TB1", "TB1-PRO", "TB2", "O1", "unknown"])
def test_pool_queries_match_apk_branch_table_not_palette_capabilities(series):
    client = _load_client_module()
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    device = {"series": series, "_color_picker": "diyMusic", "scenes": [{"d5": {"dp": "d6", "res": "fixture"}}]}
    expected = QUERY_CASES.get(series, EVIDENCE["default"])
    if series.startswith("S1-"):
        # Coordinator compatibility adds length; publishing separates it.
        expected = list(dict.fromkeys([*expected, "d53"]))
    assert list(co._state_query_datapoints(device)) == expected


def test_every_shipped_catalog_product_has_an_apk_pool_query():
    catalog = _load_module("catalog")
    protocol = _load_module("protocol")
    for device in catalog.PRODUCT_CONFIGS:
        series = device["series"].upper()
        assert list(protocol.state_datapoints_for_series(series)) == QUERY_CASES.get(series, EVIDENCE["default"]), series


@pytest.mark.parametrize("series", ["S1-5", "S1-30", "P1", "TB1", "E1-60"])
def test_pool_random_id_survives_kotlin_default_mask(series, monkeypatch):
    client = _load_client_module()
    assert EVIDENCE["request_id"]["call_mask"] & EVIDENCE["request_id"]["random_default_bit"]
    monkeypatch.setitem(client.make_get_payload.__globals__, "randrange", lambda limit: 432109876)
    co = client.LeproCoordinator(None, None, api=AsyncMock())
    co.devices = {"123": {"series": series, "type": 2 if series == "P1" else 1}}
    co.client = RecordingMqttClient()
    co._publish_state_query(co.client, "123")
    topic, message, qos = co.client.publishes[0]
    assert topic == "le/123/prp/get" and qos == 0
    assert json.loads(message)["id"] == 432109876
    assert (" " in message) == series.startswith("S1-")


@pytest.mark.parametrize("code", [401, 1001, 1002])
def test_unknown_vendor_codes_do_not_invent_an_authentication_failure(code):
    from test_client_rest_timestamps import FakeResponse, RecordingSession, _api
    client = _load_client_module()
    api = _api(client, RecordingSession([FakeResponse({"code": code, "data": {}})]))
    with pytest.raises(client.LeproResponseError) as error:
        asyncio.run(api.async_profile())
    assert not isinstance(error.value, client.LeproAuthError)
    assert error.value.code == code


def test_certificate_reference_cache_does_not_repeat_download_or_cache_failure():
    client = _load_client_module()
    api = AsyncMock()
    pem = "-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----"
    api.async_text.side_effect = [pem, "not a certificate", pem]
    co = client.LeproCoordinator(None, None, api=api)
    async def run():
        assert await co._resolve_cert_text("https://api-eu-iot.lepro.com/root.pem") == pem
        assert await co._resolve_cert_text("https://api-eu-iot.lepro.com/root.pem") == pem
        with pytest.raises(client.LeproMqttError):
            await co._resolve_cert_text("https://api-eu-iot.lepro.com/client.pem")
        assert await co._resolve_cert_text("https://api-eu-iot.lepro.com/client.pem") == pem
    asyncio.run(run())
    assert api.async_text.await_count == 3


def test_stv_screen_request_is_separate_from_pool_query():
    client = _load_client_module()
    co = client.LeproCoordinator(None, None, api=AsyncMock())
    co.devices = {"123": {"series": "STV1", "type": 1, "control": 3}}
    co.client = RecordingMqttClient()
    co.connected = True
    co._publish_state_query(co.client, "123")
    co._publish_screen_reads("123")
    assert json.loads(co.client.publishes[0][1])["d"] == QUERY_CASES["STV1"]
    assert co.client.publishes[-1] == (
        "le/123/prp/dsr/app/get",
        '{"d":["d2","d52","d53","d150","d151","d153","d154","d157","d172"]}', 0,
    )


@pytest.mark.parametrize("suffix", ["getr", "dsr/app/getr", "rpt"])
@pytest.mark.parametrize("wide", [False, True])
def test_tv_properties_do_not_invent_power_or_online(suffix, wide):
    import types
    client = _load_client_module()
    co = client.LeproCoordinator(None, None, api=AsyncMock())
    co.devices = {"123": {"series": "STV1", "type": 1, "control": 3}}
    co.client = RecordingMqttClient()
    co.connected = True
    co.hass = types.SimpleNamespace(loop=types.SimpleNamespace(call_soon_threadsafe=lambda f, *a: f(*a)))
    state = {dp: 0 for dp in client.TV_SCREEN_DATAPOINTS}
    state.update(d2=5, d52=500, d53=36, d157=1)
    if wide:
        state["d180"] = 1
    co._on_message(co.client, None, types.SimpleNamespace(
        topic=f"le/123/prp/{suffix}", payload=json.dumps({"d": state}).encode()
    ))
    assert co.states["123"]["d157"] == 1
    assert "d1" not in co.states["123"] and "online" not in co.states["123"]
    assert not co.device_available("123")


def test_subscription_ids_are_registered_before_cross_thread_suback():
    import threading
    import types
    client = _load_client_module()
    co = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": "E1-60", "type": 1}}
    co.hass = types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda f, *a: f(*a),
        call_later=lambda *a: types.SimpleNamespace(cancel=lambda: None),
    ))
    workers = []
    completions = []
    class AsyncSubscribeClient(RecordingMqttClient):
        def subscribe(self, topic, qos=0):
            result = super().subscribe(topic, qos)
            if isinstance(topic, str) and topic.endswith("/#"):
                return result
            entered, completed = threading.Event(), threading.Event()
            def ack():
                entered.set()
                co._on_subscribe(self, None, result[1], [0] * 4, None)
                completed.set()
            worker = threading.Thread(target=ack)
            workers.append(worker)
            completions.append(completed)
            worker.start()
            assert entered.wait(2)
            assert not completed.is_set()
            return result
    co.client = AsyncSubscribeClient()
    co.connected = True
    co._subscription_devices = {}
    co._pending_device_subscriptions = {}
    co._subscribe_device(co.client, "123")
    for worker in workers:
        worker.join(2)
        assert not worker.is_alive()
    assert all(event.is_set() for event in completions)
    assert co._pending_device_subscriptions == {}
    assert co._mqtt_summaries["123"]["subscriptions_acked"] == 4


def test_early_bc1_suback_cannot_skip_startup_probes_before_transport_state():
    import types
    client = _load_client_module()
    callbacks = []
    loop = types.SimpleNamespace(
        call_soon_threadsafe=lambda f, *a: callbacks.append((f, a)),
        call_later=lambda *a: types.SimpleNamespace(cancel=lambda: None),
    )
    co = client.LeproCoordinator(types.SimpleNamespace(loop=loop), None, api=types.SimpleNamespace())
    co.devices = {"123": {"series": "BC1", "type": 1}}
    co.client = RecordingMqttClient()
    co._on_connect(co.client, None, None, 0, None)
    assert not co.connected
    for mid in list(co._subscription_devices):
        co._on_subscribe(co.client, None, mid, [0] * 4, None)
    assert co.client.publishes == []
    while callbacks:
        fn, args = callbacks.pop(0)
        fn(*args)
    assert co.connected
    assert len(co.client.publishes) == 4
    assert any(topic == "le/123/prp/get" and json.loads(message)["d"] == ["d1"]
               for topic, message, _qos in co.client.publishes)


@pytest.mark.parametrize("series", ["S1-5", "S1-30", "BC1", "E1-60", "TB1", "P1", "STV1"])
def test_four_reply_topics_share_one_subscribe_packet(series):
    client = _load_client_module()
    co = client.LeproCoordinator(None, None, api=AsyncMock())
    co.devices = {"123": {"series": series, "type": 1}}
    co.client = RecordingMqttClient()
    co._subscribe_device(co.client, "123")
    expected = [
        ("le/123/prp/rpt", 0), ("le/123/prp/setr", 0),
        ("le/123/prp/getr", 0), ("le/123/prp/dsr/app/getr", 0),
    ]
    if series.startswith("S1-"):
        assert all(isinstance(packet, str) for packet in co.client.subscription_batches)
        assert co.client.subscriptions == [expected[0], expected[2], expected[1], expected[3]]
        assert len(co._pending_device_subscriptions["123"]) == 4
    else:
        assert co.client.subscription_batches[0] == expected
        assert len(co._pending_device_subscriptions["123"]) == 1


def test_account_default_context_is_an_additional_candidate_not_a_replacement():
    client = _load_client_module()
    api = AsyncMock()
    api.default_scene_family = "unrelated-first-home"
    co = client.LeproCoordinator(None, None, api=api)
    device = {"did": "123", "fid": "device-home", "_family_ids": ["device-home"], "series": "S1-30", "type": 1}
    co.devices = {"123": device}
    co._collect_scene_pages = AsyncMock(return_value=[])
    asyncio.run(co._async_device_scenes(device))
    assert co._collect_scene_pages.await_count == 2
    assert [call.args[0]["_family_ids"] for call in co._collect_scene_pages.call_args_list] == [
        ["device-home"], ["unrelated-first-home"]
    ]


@pytest.mark.parametrize("control", [2, 3, 6, 7])
def test_cloud_light_page_refresh_is_not_limited_to_raw_control_three(control):
    client = _load_client_module()
    co = client.LeproCoordinator(None, None, api=AsyncMock())
    co.devices = {"123": {"series": "B1", "type": 1, "control": control}}
    co.client = RecordingMqttClient()
    co.connected = True
    co._publish_screen_reads("123")
    assert co.client.publishes == [(
        "le/123/prp/dsr/app/get",
        '{"d":["d1","d2","d3","d4","d5","d50","d52","d53"]}', 0,
    )]


def test_command_timeout_from_old_connection_cannot_send_in_new_session():
    import types
    from unittest.mock import Mock
    client = _load_client_module()
    co = client.LeproCoordinator(None, None, api=AsyncMock())
    co.devices = {"123": {"series": "BC1", "type": 1}}
    co.client = RecordingMqttClient()
    co.connected = True
    co.hass = types.SimpleNamespace(loop=types.SimpleNamespace(
        call_soon_threadsafe=lambda f, *a: f(*a),
        call_later=lambda *a: types.SimpleNamespace(cancel=lambda: None),
    ))
    timer = Mock()
    co._command_timers = {timer}
    co._pending_commands = {1: ("123", 0)}
    co._set_transport_state(co.client, False)
    timer.cancel.assert_called_once()
    assert not co._pending_commands
    co._set_transport_state(co.client, True)
    co._expire_command(1)
    assert co.client.publishes == []


def test_rotating_one_certificate_role_does_not_evict_the_other():
    import types
    client = _load_client_module()
    pem = "-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----"
    api = types.SimpleNamespace(region="europe", async_text=AsyncMock(return_value=pem))
    co = client.LeproCoordinator(None, None, api=api)
    async def run():
        await co._resolve_certs({"root": "root.pem", "cert": "cert.pem"}, "fixture-key", "")
        await co._resolve_certs({"root": "new-root.pem", "cert": "cert.pem"}, "fixture-key", "")
        assert api.async_text.await_count == 3
        await co._resolve_certs({"root": "new-root.pem", "cert": "cert.pem"}, "fixture-key", "")
        assert api.async_text.await_count == 3
        api.region = "north_america"
        await co._resolve_certs({"root": "new-root.pem", "cert": "cert.pem"}, "fixture-key", "")
        assert api.async_text.await_count == 5
    asyncio.run(run())


@pytest.mark.parametrize("suffix,available", [("getr", True), ("dsr/app/getr", False), ("rpt", False)])
def test_search_reply_does_not_take_the_ordinary_getr_inference_branch(suffix, available):
    import types
    client = _load_client_module()
    co = client.LeproCoordinator(None, None, api=AsyncMock())
    co.devices = {"123": {"series": "B1", "type": 1}}
    co.client = RecordingMqttClient()
    co.connected = True
    co.hass = types.SimpleNamespace(loop=types.SimpleNamespace(call_soon_threadsafe=lambda f, *a: f(*a)))
    co._on_message(co.client, None, types.SimpleNamespace(
        topic=f"le/123/prp/{suffix}", payload=b'{"d":{"d6":"scene"}}'
    ))
    assert co.device_available("123") is available
    assert "d1" not in co.states["123"]


def test_apk_explicit_reconnect_cap_overrides_library_default():
    client = _load_client_module()
    assert client.MQTT_RECONNECT_MIN_DELAY == 1
    assert client.MQTT_RECONNECT_MAX_DELAY == 30


@pytest.mark.parametrize("series", ["S1-5", "S1-30", "E1-60", "EE1-60", "TB1", "STV1", "P1"])
@pytest.mark.parametrize("power", [0, 1])
def test_fast_nonretained_reply_is_recovered_after_subscription_grant(series, power):
    import types

    async def run():
        client = _load_client_module()
        co = client.LeproCoordinator(
            types.SimpleNamespace(loop=asyncio.get_running_loop()), None,
            api=types.SimpleNamespace(),
        )
        co.devices = {"123": {"did": "123", "type": 2 if series == "P1" else 1, "series": series, "control": 3}}
        received = []

        class FastDevice(RecordingMqttClient):
            granted = False

            def publish(self, topic, payload, qos=0):
                super().publish(topic, payload, qos)
                # A non-retained reply before the subscription exists is lost.
                if (self.granted and "d1" in json.loads(payload)["d"]
                    and topic in {"le/123/prp/get", "le/123/prp/dsr/app/get"}):
                    received.append(json.loads(payload))
                    co._on_message(self, None, types.SimpleNamespace(
                        topic="le/123/prp/getr",
                        payload=json.dumps({"d": {"d1": power}}).encode(),
                    ))

        co.client = FastDevice()
        co.connected = True
        co._run_pool_start(co.client, "123")
        co._subscribe_device(co.client, "123")
        assert len(co.client.publishes) == (0 if series.startswith("S1-") else 1)
        assert not co.device_available("123")
        co.client.granted = True
        for mid in list(co._subscription_devices):
            did = co._subscription_devices[mid]
            codes = [0] if co.devices[did]["series"].startswith("S1-") else [0] * 4
            co._on_subscribe(co.client, None, mid, codes, None)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert received, "No normal read follows the reply subscription grant"
        assert co.device_available("123")
        assert co.states["123"]["d1"] == power
        before = len(co.client.publishes)
        co._on_subscribe(co.client, None, mid, [0] * 4, None)
        await asyncio.sleep(0)
        assert len(co.client.publishes) == before
        co._cancel_pool_connect_timers()

    asyncio.run(run())


@pytest.mark.parametrize("transition", ["stopped", "disconnected", "replaced", "already_fresh"])
def test_post_subscription_read_respects_lifecycle_and_freshness(transition):
    import types

    async def run():
        client = _load_client_module()
        co = client.LeproCoordinator(types.SimpleNamespace(loop=asyncio.get_running_loop()), None, api=types.SimpleNamespace())
        co.devices = {"123": {"did": "123", "series": "E1-60", "type": 1}}
        co.client = RecordingMqttClient()
        co.connected = True
        co._subscribe_device(co.client, "123")
        for mid in list(co._subscription_devices):
            did = co._subscription_devices[mid]
            codes = [0] if co.devices[did]["series"].startswith("S1-") else [0] * 4
            co._on_subscribe(co.client, None, mid, codes, None)
        if transition == "stopped":
            co._stopping = True
        elif transition == "disconnected":
            co.connected = False
        elif transition == "replaced":
            co.client = RecordingMqttClient()
        else:
            co._fresh.add("123")
            co.states["123"] = {"d1": 0, "online": 1}
        before = len(co.client.publishes)
        await asyncio.sleep(0)
        if transition == "already_fresh":
            # Fresh power skips a redundant pool read, not page initialization.
            assert co.client.publishes[before:] == [
                ("le/123/prp/dsr/app/get", '{"d":["d1"]}', 0),
            ]
        else:
            assert len(co.client.publishes) == before
        co._cancel_pool_connect_timers()

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["queue", "grant", "empty_grant"])
def test_optional_diagnostic_subscription_cannot_break_required_startup(failure, caplog):
    import logging
    import types

    client = _load_client_module()
    caplog.set_level(logging.DEBUG, logger=client._LOGGER.name)
    loop = types.SimpleNamespace(
        call_soon_threadsafe=lambda fn, *args: fn(*args),
        call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None),
    )
    co = client.LeproCoordinator(types.SimpleNamespace(loop=loop), None, api=types.SimpleNamespace())
    co.devices = {"123": {"did": "123", "series": "E1-60", "type": 1}}

    class Broker(RecordingMqttClient):
        def subscribe(self, topic, qos=0):
            result = super().subscribe(topic, qos)
            return None if failure == "queue" and isinstance(topic, str) and topic.endswith("/#") else result

    co.client = Broker()
    co.connected = True
    co._subscribe_device(co.client, "123")
    required_mid = next(iter(co._subscription_devices))
    co._on_subscribe(co.client, None, required_mid, [0] * 4, None)
    if failure != "queue":
        optional_mid = len(co.client.subscriptions)
        co._on_subscribe(co.client, None, optional_mid, [128] if failure == "grant" else [], None)
    assert co.connected
    assert not getattr(co, "_subscriptions_failed", False)
    assert not co._pending_device_subscriptions
    assert co._mqtt_summaries["123"]["subscriptions_acked"] == 4


@pytest.mark.parametrize("series", ["S1-5", "S1-30", "E1-60", "STV1"])
@pytest.mark.parametrize("power_already_fresh", [False, True])
def test_device_page_state_read_runs_after_reply_routes_exist(series, power_already_fresh):
    import types

    async def run():
        client = _load_client_module()
        co = client.LeproCoordinator(types.SimpleNamespace(loop=asyncio.get_running_loop()), None, api=types.SimpleNamespace())
        co.devices = {"123": {"did": "123", "series": series, "type": 1, "control": 3}}

        class Broker(RecordingMqttClient):
            granted = False

            def publish(self, topic, payload, qos=0):
                super().publish(topic, payload, qos)
                fields = json.loads(payload)["d"]
                if self.granted and topic.endswith("/dsr/app/get") and "d50" in fields:
                    co._on_message(self, None, types.SimpleNamespace(
                        topic="le/123/prp/dsr/app/getr",
                        payload=b'{"d":{"d1":1,"d52":500,"d53":30}}',
                    ))

        co.client = Broker()
        co.connected = True
        co._run_pool_start(co.client, "123")
        co._subscribe_device(co.client, "123")
        assert not co.states.get("123")
        if power_already_fresh:
            co._apply_report("123", {"d1": 1, "online": 1})
        co.client.granted = True
        for mid in list(co._subscription_devices):
            did = co._subscription_devices[mid]
            codes = [0] if co.devices[did]["series"].startswith("S1-") else [0] * 4
            co._on_subscribe(co.client, None, mid, codes, None)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        if series.startswith("S1-"):
            assert not co.states.get("123", {}).get("d52")
            assert all("d50" not in json.loads(payload)["d"] for topic, payload, _ in co.client.publishes if topic.endswith("/dsr/app/get"))
        else:
            assert co.states.get("123", {}).get("d52") == 500
            assert co.states["123"]["d53"] == 30
        co._cancel_pool_connect_timers()

    asyncio.run(run())



def test_optional_diagnostic_subscribe_exception_does_not_escape_or_leak(caplog):
    import logging
    import types

    client = _load_client_module()
    caplog.set_level(logging.DEBUG, logger=client._LOGGER.name)
    co = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices = {"123": {"did": "123", "series": "S1-30", "type": 1}}

    class Broker(RecordingMqttClient):
        def subscribe(self, topic, qos=0):
            if isinstance(topic, str) and topic.endswith("/#"):
                raise OSError("private-fixture-sentinel")
            return super().subscribe(topic, qos)

    co.client = Broker()
    co.connected = True
    co._subscribe_device(co.client, "123")
    assert co.connected
    assert not getattr(co, "_subscriptions_failed", False)
    assert co._pending_device_subscriptions["123"]
    assert "private-fixture-sentinel" not in caplog.text


@pytest.mark.parametrize("series", ["S1-30", "E1-60", "BC1"])
def test_required_subscription_rejection_blocks_already_queued_page_reads(series):
    import types

    async def run():
        client = _load_client_module()
        co = client.LeproCoordinator(types.SimpleNamespace(loop=asyncio.get_running_loop()), None, api=types.SimpleNamespace())
        co.devices = {
            did: {"did": did, "series": series, "type": 1, "control": 3}
            for did in ("123", "124")
        }
        co.client = RecordingMqttClient()
        co.connected = True
        co._subscribe_device(co.client, "123")
        co._subscribe_device(co.client, "124")
        mids = {did: mid for mid, did in co._subscription_devices.items()}
        co._on_subscribe(co.client, None, mids["123"], [0] * 4, None)
        co._on_subscribe(co.client, None, mids["124"], [128] * 4, None)
        await asyncio.sleep(0)
        assert not co.connected
        assert not co.client.publishes
        co._cancel_pool_connect_timers()

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["return_code", "exception"])
def test_failed_post_grant_state_publish_stops_followup_page_reads(failure, caplog):
    import types

    async def run():
        client = _load_client_module()
        co = client.LeproCoordinator(types.SimpleNamespace(loop=asyncio.get_running_loop()), None, api=types.SimpleNamespace())
        co.devices = {"123": {"did": "123", "series": "E1-60", "type": 1, "control": 3}}

        class Broker(RecordingMqttClient):
            def publish(self, topic, payload, qos=0):
                super().publish(topic, payload, qos)
                if topic == "le/123/prp/get":
                    if failure == "exception":
                        raise OSError("private-publish-fixture")
                    return types.SimpleNamespace(rc=4)
                return types.SimpleNamespace(rc=0)

        co.client = Broker()
        co.connected = True
        co._subscribe_device(co.client, "123")
        for mid in list(co._subscription_devices):
            did = co._subscription_devices[mid]
            codes = [0] if co.devices[did]["series"].startswith("S1-") else [0] * 4
            co._on_subscribe(co.client, None, mid, codes, None)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert len(co.client.publishes) == 1
        assert co.client.publishes[0][0] == "le/123/prp/get"
        assert not co.connected
        assert co._refresh_requested.is_set()
        assert "private-publish-fixture" not in caplog.text
        co._cancel_pool_connect_timers()

    asyncio.run(run())


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize("suffix", ["getr", "rpt", "dsr/app/getr"])
@pytest.mark.parametrize("case", ["off", "on", "length", "offline", "bad_power", "bad_online", "bad_envelope"])
def test_subscribed_s1_startup_reply_matrix(series, suffix, case):
    import types

    async def run():
        client = _load_client_module()
        co = client.LeproCoordinator(types.SimpleNamespace(loop=asyncio.get_running_loop()), None, api=types.SimpleNamespace())
        co.devices = {"123": {"did": "123", "series": series, "type": 1, "control": 3}}
        co.client = RecordingMqttClient()
        co.connected = True
        co._subscribe_device(co.client, "123")
        for mid in list(co._subscription_devices):
            did = co._subscription_devices[mid]
            codes = [0] if co.devices[did]["series"].startswith("S1-") else [0] * 4
            co._on_subscribe(co.client, None, mid, codes, None)
        await asyncio.sleep(0)
        bodies = {
            "off": {"d": {"d1": 0}},
            "on": {"d": {"d1": 1}},
            "length": {"d": {"d53": 30}},
            "offline": {"d": {"online": 0, "d1": 1}},
            "bad_power": {"d": {"d1": "invalid"}},
            "bad_online": {"d": {"online": "invalid", "d1": 1}},
            "bad_envelope": [],
        }
        co._on_message(co.client, None, types.SimpleNamespace(
            topic=f"le/123/prp/{suffix}",
            payload=json.dumps(bodies[case]).encode(),
        ))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert co.device_available("123") == (case in {"off", "on"})
        if case in {"off", "on"}:
            assert co.states["123"]["d1"] == int(case == "on")
        elif case == "length":
            assert co.states["123"] == {"d53": 30}
        elif case == "offline":
            assert co.states["123"]["online"] == 0
        else:
            assert not co.states.get("123")
        assert all(topic.endswith("/get") for topic, _, _ in co.client.publishes)
        co._cancel_pool_connect_timers()

    asyncio.run(run())
