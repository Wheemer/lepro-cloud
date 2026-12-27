"""Route supported devices through APK-sized MQTT connection groups.

The facade keeps coordinator callbacks connection-scoped while preserving each
Paho client's packet identifiers. Availability is conservative at entry level:
a partial pool outage makes the entry disconnected until every client reconnects.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any

import paho.mqtt.client as mqtt

_LOGGER = logging.getLogger(__name__)

DEVICES_PER_CONNECTION = 10


@dataclass(frozen=True)
class PublishReceipt:
    """The only publish-result fields consumed by the coordinator."""

    rc: int
    mid: int


class MqttDevicePool:
    """Expose the coordinator's Paho interface over ten-device connections."""

    def __init__(self, secret: str, devices: list[str]) -> None:
        self._lock = threading.RLock()
        self._connected: set[int] = set()
        self._ready = False
        self._device_clients = {
            did: index // DEVICES_PER_CONNECTION for index, did in enumerate(devices)
        }
        count = max(1, (len(devices) + DEVICES_PER_CONNECTION - 1) // DEVICES_PER_CONNECTION)
        self.clients = [
            mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION2,
                client_id=f"lepro-app-{secret}" + (f"-{index}" if index else ""),
                clean_session=True,
            )
            for index in range(count)
        ]
        self.on_connect = None
        self.on_connect_fail = None
        self.on_disconnect = None
        self.on_message = None
        self.on_subscribe = None
        self.on_publish = None
        for index, client in enumerate(self.clients):
            client.on_connect = self._safe_callback(self._connect_handler(index))
            client.on_connect_fail = self._safe_callback(self._connect_failure_handler(index))
            client.on_disconnect = self._safe_callback(self._disconnect_handler(index))
            client.on_message = self._safe_callback(self._forward("on_message"))
            client.on_subscribe = self._safe_callback(self._identified_handler("on_subscribe", index))
            client.on_publish = self._safe_callback(self._identified_handler("on_publish", index))

    @staticmethod
    def _safe_callback(callback):
        def wrapped(*args):
            thread = threading.current_thread()
            if thread.name.startswith("paho-mqtt-client-lepro-app-"):
                thread.name = "lepro-mqtt"
            callback(*args)
        return wrapped

    @staticmethod
    def _identifier(index: int, mid: int) -> int:
        # Packet IDs are 16-bit *per connection*. The combined ID is local
        # bookkeeping only and is never serialized onto an MQTT socket.
        return (index << 16) | mid

    def _connect_handler(self, index: int):
        def connected(_client, userdata, flags, reason, properties):
            success = getattr(reason, "value", reason) == 0
            with self._lock:
                if success:
                    self._connected.add(index)
                else:
                    self._connected.discard(index)
                ready = len(self._connected) == len(self.clients)
                notify = ready and not self._ready
                self._ready = ready
            _LOGGER.debug(
                "Lepro MQTT pool connection: connection=%d connections=%d connected=%s ready=%s",
                index + 1, len(self.clients), success, ready,
            )
            if (notify or not success) and self.on_connect is not None:
                self.on_connect(self, userdata, flags, reason, properties)
        return connected

    def _disconnect_handler(self, index: int):
        def disconnected(_client, userdata, flags, reason, properties):
            with self._lock:
                notify = self._ready
                self._connected.discard(index)
                self._ready = False
            _LOGGER.debug("Lepro MQTT pool disconnected: connection=%d", index + 1)
            if notify and self.on_disconnect is not None:
                self.on_disconnect(self, userdata, flags, reason, properties)
        return disconnected

    def _connect_failure_handler(self, index: int):
        def failed(_client, userdata):
            _LOGGER.debug("Lepro MQTT pool connection attempt failed: connection=%d", index + 1)
            if self.on_connect_fail is not None:
                self.on_connect_fail(self, userdata)
        return failed

    def _forward(self, name: str):
        def callback(_client, *args):
            handler = getattr(self, name)
            if handler is not None:
                handler(self, *args)
        return callback

    def _identified_handler(self, name: str, index: int):
        def callback(_client, userdata, mid, *args):
            handler = getattr(self, name)
            if handler is not None:
                handler(self, userdata, self._identifier(index, mid), *args)
        return callback

    def _route(self, topic: str) -> int:
        parts = topic.split("/")
        if len(parts) >= 3 and parts[0] == "le":
            if parts[2] == "act":
                return 0  # APK subscribeToken uses the first connection only.
            if parts[2] == "prp" and parts[1] in self._device_clients:
                return self._device_clients[parts[1]]
        raise ValueError("Unknown MQTT pool route")

    def subscribe(self, topic: str, qos: int = 0):
        if isinstance(topic, list):
            routes = {self._route(item[0]) for item in topic}
            if len(routes) != 1:
                raise ValueError("A subscription batch must use one connection")
            index = routes.pop()
        else:
            index = self._route(topic)
        result = self.clients[index].subscribe(topic, qos=qos)
        if result is None:
            return None
        return result[0], self._identifier(index, result[1])

    def publish(self, topic: str, payload: str, qos: int = 0):
        index = self._route(topic)
        result = self.clients[index].publish(topic, payload, qos=qos)
        if result is None:
            return None
        return PublishReceipt(result.rc, self._identifier(index, result.mid))

    @property
    def connect_timeout(self):
        return self.clients[0].connect_timeout

    @connect_timeout.setter
    def connect_timeout(self, value):
        for client in self.clients:
            client.connect_timeout = value

    def tls_set(self, **kwargs: Any) -> None:
        for client in self.clients:
            client.tls_set(**kwargs)

    def reconnect_delay_set(self, **kwargs: Any) -> None:
        for client in self.clients:
            client.reconnect_delay_set(**kwargs)

    def connect_async(self, host: str, port: int, keepalive: int) -> None:
        for client in self.clients:
            client.connect_async(host, port, keepalive)

    def loop_start(self):
        try:
            for client in self.clients:
                result = client.loop_start()
                if result not in (None, mqtt.MQTT_ERR_SUCCESS):
                    self.loop_stop()
                    return result
        except Exception:
            self.loop_stop()
            raise
        return mqtt.MQTT_ERR_SUCCESS

    def _finish_all(self, operation: str) -> None:
        error = None
        for client in self.clients:
            try:
                getattr(client, operation)()
            except Exception as err:  # noqa: BLE001 - finish every socket before propagating
                error = err
        if error is not None:
            raise error

    def disconnect(self) -> None:
        with self._lock:
            notify = self._ready
            self._ready = False
            self._connected.clear()
        if notify and self.on_disconnect is not None:
            self.on_disconnect(self, None, None, 0, None)
        self._finish_all("disconnect")

    def reconnect(self) -> None:
        self._finish_all("reconnect")

    def loop_stop(self) -> None:
        self._finish_all("loop_stop")
