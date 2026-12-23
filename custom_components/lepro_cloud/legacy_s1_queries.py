"""Original S1 state-query construction from released v0.2.11-2.

Keep these functions identical to the working source. The coordinator selects
this path only for S1; security validation and modern lifecycle guards remain
at its boundary. See docs/S1-BASELINE-SOURCE.md for provenance and limits.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Collection, Mapping
from typing import Any

import paho.mqtt.client as mqtt

from .capabilities import resolved_picker, uses_native_rgb
from .catalog import PRODUCT_CONFIGS
from .device import product_series
from .log_helpers import device_index, log_failure, safe_code, state_fields
from .protocol import make_get_payload, topic_get
from .scenes import effect_family, selected_effect

_LOGGER = logging.getLogger("custom_components.lepro_cloud.client")

# Frozen baseline data; this module is selected only for S1 devices.
DP_ON = "d1"
DP_WORK_MODE = "d2"
DP_BRIGHTNESS = "d3"
DP_RGBIC_BRIGHTNESS = "d52"
DP_TEMPERATURE = "d4"
DP_COLOR = "d5"
DP_ONLINE = "online"
RGBIC_SERIES = frozenset(
    {
        "N1-3",
        "N1-5",
        "N1-6",
        "N1-10",
        "N1-PRO-3",
        "N1-PRO-6",
        "N1-PRO-10",
        "T1",
        "S1-5",
        "S1-10",
        "S1-15",
        "S1-20",
        "S1-30",
        "S1-PRO-5",
        "S1-PRO-10",
        "S1-PRO-15",
        "S1-PRO-20",
        "S1-PRO-30",
        "STV1",
        "ZB1",
        "PG1",
    }
)
RGBIC_LENGTH_SERIES = frozenset(
    {
        "WL1",
        "E1-30",
        "E1-60",
        "E1-90",
        "E1-PLUS-30",
        "E1-PLUS-60",
        "E1-PLUS-90",
        "E1-PLUS-120",
        "E1-PLUS-180",
        "EE1-30",
        "EE1-60",
        "EE1-90",
        "EE1-120",
        "EE1-180",
        "S2-5",
        "S2-10",
        "S2-15",
        "S2-20",
        "S2-30",
        "SW1-5",
        "SW1-6",
        "SW1-10",
        "SW1-15",
        "SW1-20",
        "SW1-30",
    }
)
RGBIC_MULTIPART_SCENE_SERIES = frozenset({"TB1", "TB1-PRO"})
BULB_STATE_DATAPOINTS = (
    DP_ONLINE,
    DP_ON,
    DP_WORK_MODE,
    DP_BRIGHTNESS,
    DP_TEMPERATURE,
    DP_COLOR,
)
RGBIC_STATE_DATAPOINTS = BULB_STATE_DATAPOINTS + ("d50", DP_RGBIC_BRIGHTNESS)
RGBIC_LENGTH_STATE_DATAPOINTS = RGBIC_STATE_DATAPOINTS + ("d53",)
STV_STATE_DATAPOINTS = RGBIC_STATE_DATAPOINTS + ("d157", "d172")
PLUG_STATE_DATAPOINTS = (DP_ONLINE, DP_ON, "d100", "d101", "d102", "d4", "d5")


def state_datapoints_for_series(
    series: Any, extra_datapoints: Collection[str] = ()
) -> tuple[str, ...]:
    """Return the APK's MQTT state query list for a product series."""
    name = str(series or "").upper()
    if name == "P1":
        datapoints = PLUG_STATE_DATAPOINTS
    elif name in RGBIC_LENGTH_SERIES:
        datapoints = RGBIC_LENGTH_STATE_DATAPOINTS
    elif name == "STV1":
        datapoints = STV_STATE_DATAPOINTS
    elif name in RGBIC_MULTIPART_SCENE_SERIES or name in RGBIC_SERIES:
        datapoints = RGBIC_STATE_DATAPOINTS
    else:
        datapoints = BULB_STATE_DATAPOINTS
    return tuple(dict.fromkeys((*datapoints, *extra_datapoints)))

def _state_query_datapoints(self, device: Mapping[str, Any]) -> tuple[str, ...]:
    """Use the same product-aware query for startup and recovery."""
    series = product_series(device)
    family = effect_family(device, getattr(self, "effect_types", {}))
    extra = tuple(
        dict.fromkeys(
            selected[0]
            for scene in device.get("scenes", [])
            if isinstance(scene, dict)
            and (selected := selected_effect(scene, family)) is not None
        )
    )
    # MqttDpDataKt's DIY state JSON includes d50/d52/d53 even for
    # native palette products omitted from the connection-pool series list.
    if family == "smartbulb":
        extra += ("d6",)
    if uses_native_rgb(series, resolved_picker(device, PRODUCT_CONFIGS)):
        extra += ("d50", "d52", "d53")
    elif "d50" in extra:
        extra += ("d52",)
    return state_datapoints_for_series(series, extra)

def _publish_state_query(
    self, client: mqtt.Client, did: str, *, capture_id: int | None = None
) -> bool:
    """Expose queue failure without logging topics or an external traceback."""
    if did in getattr(self, "_pending_device_subscriptions", {}):
        return True
    try:
        datapoints = self._state_query_datapoints(self.devices[did])
        # The APK's ordinary bulb status request omits d6. Query scene
        # data separately so strict firmware can still return basic state.
        optional = {"d6"}
        # The APK connection pool leaves length out of the S1 startup
        # request. Ask for it separately so a strict strip can reply.
        if product_series(self.devices[did]).startswith("S1-"):
            optional.add("d53")
        standard = tuple(dp for dp in datapoints if dp not in optional)
        payload = make_get_payload(standard)
        if capture_id is not None:
            payload["id"] = capture_id
        result = client.publish(topic_get(did), json.dumps(payload), qos=0)
        if result is None or result.rc == mqtt.MQTT_ERR_SUCCESS:
            for datapoint in datapoints:
                if datapoint in optional and capture_id is None:
                    if (
                        datapoint == "d6"
                        and product_series(self.devices[did]) == "BC1"
                        and "d1" not in self.states.get(did, {})
                    ):
                        continue
                    self._publish_optional_state_query(client, did, datapoint)
    except Exception as err:  # noqa: BLE001 - never expose broker/library exception text
        log_failure(
            _LOGGER,
            logging.WARNING,
            "Lepro state query queue failed",
            err,
            device=device_index(self.devices, did),
        )
        return False
    if result is not None and result.rc != mqtt.MQTT_ERR_SUCCESS:
        _LOGGER.warning(
            "Lepro state query queue rejected: device=%s code=%s",
            device_index(self.devices, did),
            safe_code(result.rc),
        )
        return False
    self._log_read_publish(did, "state", result)
    _LOGGER.debug(
        "Lepro state query queued: device=%s datapoints=%s",
        device_index(self.devices, did),
        state_fields(standard),
    )
    return True
