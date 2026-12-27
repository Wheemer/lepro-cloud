"""APK-sized pools with connection-local packet ID and callback isolation."""

import types
from unittest.mock import Mock

import pytest
from test_client_mqtt_tls import RecordingMqttClient, _load_client_module


class PoolClient(RecordingMqttClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stops = 0
        self.disconnects = 0
        self.fail_stop = False
        self.fail_start = False
        self.subscription_batches = []

    def subscribe(self, topic, qos=0):
        if isinstance(topic, list):
            self.subscription_batches.append(topic)
            for item, level in topic:
                super().subscribe(item, level)
            return (0, len(self.subscriptions))
        return super().subscribe(topic, qos)

    def publish(self, topic, payload, qos=0):
        super().publish(topic, payload, qos)
        return types.SimpleNamespace(rc=0, mid=1)

    def loop_start(self):
        if self.fail_start:
            raise RuntimeError("fixture start failure")
        return 0

    def disconnect(self):
        self.disconnects += 1

    def loop_stop(self):
        self.stops += 1
        if self.fail_stop:
            raise RuntimeError("fixture stop failure")


def make_pool(monkeypatch, count=23):
    module = _load_client_module()
    mqtt_module = module.MqttDevicePool.__init__.__globals__["mqtt"]
    monkeypatch.setattr(mqtt_module, "Client", PoolClient)
    return module.MqttDevicePool("fixture-secret", [str(index) for index in range(count)])


def test_pool_client_ids_groups_and_account_subscription_match_apk(monkeypatch):
    pool = make_pool(monkeypatch)
    assert [client.client_id for client in pool.clients] == [
        "lepro-app-fixture-secret", "lepro-app-fixture-secret-1", "lepro-app-fixture-secret-2"
    ]
    for did in range(23):
        pool.subscribe(f"le/{did}/prp/getr", qos=0)
        assert pool.clients[did // 10].subscriptions[-1][0] == f"le/{did}/prp/getr"
    pool.subscribe("le/fixture-secret/act/app/exe", qos=0)
    assert pool.clients[0].subscriptions[-1][0] == "le/fixture-secret/act/app/exe"
    assert [len(client.subscriptions) for client in pool.clients] == [11, 10, 3]


def test_identical_packet_ids_on_different_connections_stay_distinct(monkeypatch):
    pool = make_pool(monkeypatch)
    receipts = [pool.publish(f"le/{did}/prp/get", '{}') for did in (0, 10, 20)]
    assert [item.mid for item in receipts] == [1, 65537, 131073]
    pool.on_publish = Mock()
    pool.on_subscribe = Mock()
    for index, client in enumerate(pool.clients):
        client.on_publish(client, None, 1, 0, None)
        client.on_subscribe(client, None, 1, [0], None)
        assert pool.on_publish.call_args.args[2] == receipts[index].mid
        assert pool.on_subscribe.call_args.args[2] == receipts[index].mid
    assert all(call.args[0] is pool for call in pool.on_publish.call_args_list)


def test_pool_disconnect_and_reconnect_do_not_claim_partial_readiness(monkeypatch):
    pool = make_pool(monkeypatch)
    pool.on_connect, pool.on_disconnect = Mock(), Mock()
    for client in pool.clients[:-1]:
        client.on_connect(client, None, None, 0, None)
    pool.on_connect.assert_not_called()
    last = pool.clients[-1]
    last.on_connect(last, None, None, 0, None)
    assert pool.on_connect.call_count == 1
    first = pool.clients[0]
    first.on_disconnect(first, None, None, 7, None)
    assert pool.on_disconnect.call_count == 1
    last.on_connect(last, None, None, 0, None)
    assert pool.on_connect.call_count == 1
    first.on_connect(first, None, None, 0, None)
    assert pool.on_connect.call_count == 2


def test_pool_options_and_shutdown_cover_every_client_even_after_failure(monkeypatch):
    pool = make_pool(monkeypatch)
    pool.connect_timeout = 10
    pool.tls_set(ca_certs="fixture-ca")
    pool.reconnect_delay_set(min_delay=1, max_delay=128)
    pool.connect_async("fixture.invalid", 8883, 20)
    assert all(client.connect_timeout == 10 for client in pool.clients)
    assert all(client.tls_kwargs == {"ca_certs": "fixture-ca"} for client in pool.clients)
    assert all(client.connected_to == ("fixture.invalid", 8883, 20) for client in pool.clients)
    pool.clients[0].fail_stop = True
    pool.disconnect()
    with pytest.raises(RuntimeError):
        pool.loop_stop()
    assert all(client.stops == 1 and client.disconnects == 1 for client in pool.clients)


def test_partial_loop_start_failure_stops_started_workers(monkeypatch):
    pool = make_pool(monkeypatch)
    pool.clients[1].fail_start = True
    with pytest.raises(RuntimeError):
        pool.loop_start()
    assert all(client.stops == 1 for client in pool.clients)


def test_unknown_route_is_refused_instead_of_using_another_device_client(monkeypatch):
    pool = make_pool(monkeypatch)
    with pytest.raises(ValueError):
        pool.publish("le/unknown/prp/set", '{}')
    assert all(not client.publishes for client in pool.clients)


def test_subscription_batch_routes_as_one_packet_and_refuses_cross_client_batch(monkeypatch):
    pool = make_pool(monkeypatch)
    topics = [(f"le/12/prp/{suffix}", 0) for suffix in ("rpt", "setr", "getr", "dsr/app/getr")]
    result = pool.subscribe(topics)
    assert pool.clients[1].subscription_batches == [topics]
    assert result == (0, 65540)
    with pytest.raises(ValueError):
        pool.subscribe([("le/1/prp/rpt", 0), ("le/22/prp/rpt", 0)])
    assert pool.clients[0].subscriptions == []
    assert pool.clients[2].subscriptions == []


def test_pool_callback_sanitizes_thread_before_its_own_logging(monkeypatch, caplog):
    import logging
    import threading
    pool = make_pool(monkeypatch)
    with caplog.at_level(logging.DEBUG):
        thread = threading.Thread(
            target=lambda: pool.clients[0].on_connect(pool.clients[0], None, None, 0, None),
            name="paho-mqtt-client-lepro-app-fixture-secret")
        thread.start()
        thread.join()
    assert caplog.records
    assert all("fixture-secret" not in record.threadName for record in caplog.records)
