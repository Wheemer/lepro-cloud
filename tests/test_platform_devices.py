"""Tests for Home Assistant platform device classification and plug switches."""

from __future__ import annotations

import asyncio
import sys
import types
from collections.abc import Callable
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

import pytest

PACKAGE_PATH = Path(__file__).resolve().parents[1] / "custom_components" / "lepro_cloud"


def _install_platform_import_stubs() -> None:
    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []

    light_component = types.ModuleType("homeassistant.components.light")
    light_component.ATTR_BRIGHTNESS = "brightness"
    light_component.ATTR_COLOR_TEMP_KELVIN = "color_temp_kelvin"
    light_component.ATTR_EFFECT = "effect"
    light_component.ATTR_HS_COLOR = "hs_color"
    light_component.ColorMode = types.SimpleNamespace(
        BRIGHTNESS="brightness", COLOR_TEMP="color_temp", HS="hs"
    )
    light_component.LightEntity = RecordingEntity
    light_component.LightEntityFeature = type(
        "LightEntityFeature", (int,), {"EFFECT": 1}
    )

    switch_component = types.ModuleType("homeassistant.components.switch")
    switch_component.SwitchEntity = RecordingEntity

    select_component = types.ModuleType("homeassistant.components.select")
    select_component.SelectEntity = RecordingEntity

    button_component = types.ModuleType("homeassistant.components.button")
    button_component.ButtonEntity = RecordingEntity

    text_component = types.ModuleType("homeassistant.components.text")
    text_component.TextEntity = RecordingEntity

    binary_sensor_component = types.ModuleType("homeassistant.components.binary_sensor")
    binary_sensor_component.BinarySensorDeviceClass = types.SimpleNamespace(
        CONNECTIVITY="connectivity"
    )
    binary_sensor_component.BinarySensorEntity = RecordingEntity

    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = object

    homeassistant_core = types.ModuleType("homeassistant.core")
    homeassistant_core.HomeAssistant = object

    homeassistant_exceptions = types.ModuleType("homeassistant.exceptions")
    homeassistant_exceptions.ServiceValidationError = ServiceValidationError

    entity = types.ModuleType("homeassistant.helpers.entity")
    entity.EntityCategory = types.SimpleNamespace(CONFIG="config")
    entity_platform = types.ModuleType("homeassistant.helpers.entity_platform")
    entity_platform.AddEntitiesCallback = Callable[..., None]

    homeassistant_const = types.ModuleType("homeassistant.const")
    homeassistant_const.EntityCategory = types.SimpleNamespace(DIAGNOSTIC="diagnostic")
    homeassistant_const.Platform = types.SimpleNamespace(
        BINARY_SENSOR="binary_sensor",
        BUTTON="button",
        LIGHT="light",
        SELECT="select",
        SWITCH="switch",
        TEXT="text",
    )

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

    sys.modules["homeassistant"] = homeassistant
    sys.modules.setdefault(
        "homeassistant.components", types.ModuleType("homeassistant.components")
    )
    sys.modules["homeassistant.components.binary_sensor"] = binary_sensor_component
    sys.modules["homeassistant.components.light"] = light_component
    sys.modules["homeassistant.components.switch"] = switch_component
    sys.modules["homeassistant.components.select"] = select_component
    sys.modules["homeassistant.components.button"] = button_component
    sys.modules["homeassistant.components.text"] = text_component
    sys.modules["homeassistant.config_entries"] = config_entries
    sys.modules["homeassistant.core"] = homeassistant_core
    sys.modules["homeassistant.exceptions"] = homeassistant_exceptions
    sys.modules.setdefault(
        "homeassistant.helpers", types.ModuleType("homeassistant.helpers")
    )
    sys.modules["homeassistant.helpers.entity"] = entity
    sys.modules["homeassistant.helpers.entity_platform"] = entity_platform
    sys.modules["homeassistant.const"] = homeassistant_const
    sys.modules.setdefault("paho", paho)
    sys.modules["paho.mqtt"] = paho_mqtt
    sys.modules["paho.mqtt.client"] = paho_mqtt_client

    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda hass: None
    sys.modules["homeassistant.helpers.aiohttp_client"] = aiohttp_client


def _load_module(name: str) -> Any:
    _install_platform_import_stubs()
    package = types.ModuleType("custom_components.lepro_cloud")
    package.__path__ = [str(PACKAGE_PATH)]
    sys.modules.setdefault("custom_components", types.ModuleType("custom_components"))
    sys.modules["custom_components.lepro_cloud"] = package

    spec = spec_from_file_location(
        f"custom_components.lepro_cloud.{name}", PACKAGE_PATH / f"{name}.py"
    )
    assert spec and spec.loader
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class ServiceValidationError(Exception):
    """Stand-in for Home Assistant's user-facing action error."""


class RecordingEntity:
    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        self.write_count = 0
        self.remove_callbacks: list[Callable[[], None]] = []

    def async_write_ha_state(self) -> None:
        self.write_count = getattr(self, "write_count", 0) + 1

    def async_on_remove(self, callback: Callable[[], None]) -> None:
        if not hasattr(self, "remove_callbacks"):
            self.remove_callbacks = []
        self.remove_callbacks.append(callback)


class FakeHass:
    async def async_add_executor_job(
        self, target: Callable[..., Any], *args: Any
    ) -> Any:
        return target(*args)


class FakeCoordinator:
    def __init__(self) -> None:
        self.devices = {
            "light-1": {"did": "light-1", "type": 1, "name": "Light"},
            "plug-1": {"did": "plug-1", "type": 2, "name": "Plug"},
            "legacy-1": {"did": "legacy-1", "name": "Unknown"},
        }
        self.states: dict[str, dict[str, Any]] = {}
        self.capture_reports: dict[str, tuple[str, int]] = {}
        self.effect_types: dict[str, str] = {}
        self.connected = True
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.listeners: list[Callable[[str], None]] = []

    def device_available(self, did: str) -> bool:
        return self.connected and self.states.get(did, {}).get("online") == 1

    def command(self, did: str, values: dict[str, Any]) -> None:
        self.commands.append((did, values))

    def request_capture_state(self, did: str) -> int | None:
        return None

    def listen(self, listener: Callable[[str], None]) -> Callable[[], None]:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)


def test_platforms_expose_only_verified_device_types() -> None:
    device = _load_module("device")
    light = _load_module("light")
    switch = _load_module("switch")

    assert device.device_type({"type": 1}) == device.DEVICE_TYPE_LIGHT
    assert device.device_type({"deviceType": "2"}) == device.DEVICE_TYPE_PLUG
    assert device.device_type({"type": "camera"}) is None

    assert device.device_type({}) is None
    assert device.is_light({"type": 1})
    assert device.is_plug({"type": 2})

    assert light._is_supported_light({"type": 1})
    assert light._is_supported_light({"deviceType": "1"})
    assert not light._is_supported_light({"type": 2})
    assert not light._is_supported_light({})

    assert switch._is_supported_switch({"type": 2})
    assert switch._is_supported_switch({"devType": "2"})
    assert not switch._is_supported_switch({"type": 1})
    assert not switch._is_supported_switch({})


def test_device_name_preserves_user_text_and_only_cleans_a_proven_factory_name() -> (
    None
):
    device = _load_module("device")
    assert device.device_name({"name": "Kitchen_ABCD"}) == "Kitchen_ABCD"
    assert (
        device.device_name({"name": "girls room_U5O5", "friendlyName": "girls room"})
        == "girls room"
    )
    assert (
        device.device_name({"name": "TB1_U5O5", "series": "TB1", "deviceSn": "U5O5"})
        == "TB1"
    )
    assert (
        device.device_name(
            {"name": "girls room_U5O5", "series": "TB1", "deviceSn": "U5O5"}
        )
        == "girls room_U5O5"
    )


def test_setup_entry_adds_lights_and_switches() -> None:
    light = _load_module("light")
    switch = _load_module("switch")
    coordinator = FakeCoordinator()
    entry = types.SimpleNamespace(runtime_data=coordinator)

    added_lights: list[Any] = []
    added_switches: list[Any] = []

    asyncio.run(
        light.async_setup_entry(
            FakeHass(), entry, lambda entities: added_lights.extend(entities)
        )
    )
    asyncio.run(
        switch.async_setup_entry(
            FakeHass(), entry, lambda entities: added_switches.extend(entities)
        )
    )

    assert [entity.device_id for entity in added_lights] == ["light-1"]
    assert [entity.device_id for entity in added_switches] == ["plug-1"]


def test_plug_switch_uses_d1_state_command_and_availability() -> None:
    switch = _load_module("switch")
    coordinator = FakeCoordinator()
    entity = switch.LeproCloudPlugSwitch(
        coordinator, "plug-1", coordinator.devices["plug-1"]
    )
    entity.hass = FakeHass()

    assert entity.available is False
    assert entity.is_on is None

    asyncio.run(entity.async_turn_on())

    assert coordinator.commands == [("plug-1", {"d1": 1})]
    assert coordinator.states.get("plug-1", {}).get("d1") is None
    coordinator.states["plug-1"] = {"d1": 1, "online": 1}
    assert entity.is_on is True
    assert getattr(entity, "write_count", 0) == 0

    coordinator.states["plug-1"]["online"] = 0
    assert entity.available is False
    coordinator.states["plug-1"]["online"] = 1
    coordinator.connected = False
    assert entity.available is False

    asyncio.run(entity.async_turn_off())

    assert coordinator.commands[-1] == ("plug-1", {"d1": 0})
    assert entity.is_on is True  # Publish acceptance alone is not a device report.
    coordinator.states["plug-1"]["d1"] = 0
    assert entity.is_on is False


def test_p1_plug_exposes_and_controls_its_button_lock() -> None:
    switch = _load_module("switch")
    coordinator = FakeCoordinator()
    device = {"did": "p1-1", "type": 2, "series": "P1", "name": "P1 Plug"}
    coordinator.devices["p1-1"] = device
    entry = types.SimpleNamespace(runtime_data=coordinator)
    entities: list[Any] = []

    asyncio.run(
        switch.async_setup_entry(
            FakeHass(), entry, lambda added: entities.extend(added)
        )
    )

    lock = next(
        entity
        for entity in entities
        if entity.device_id == "p1-1" and entity._attr_name == "Button Lock"
    )
    lock.hass = FakeHass()
    assert lock._attr_entity_category == "config"
    assert lock.is_on is None

    asyncio.run(lock.async_turn_on())
    assert coordinator.commands[-1] == ("p1-1", {"d102": 1})
    coordinator.states.setdefault("p1-1", {}).update(coordinator.commands[-1][1])
    assert lock.is_on is True

    asyncio.run(lock.async_turn_off())
    assert coordinator.commands[-1] == ("p1-1", {"d102": 0})
    coordinator.states.setdefault("p1-1", {}).update(coordinator.commands[-1][1])
    assert lock.is_on is False

    memory = next(
        entity
        for entity in entities
        if entity.device_id == "p1-1" and entity._attr_name == "Power Memory"
    )
    memory.hass = FakeHass()
    assert memory._attr_entity_category == "config"
    assert memory.is_on is None

    asyncio.run(memory.async_turn_on())
    assert coordinator.commands[-1] == ("p1-1", {"d100": 2})
    coordinator.states.setdefault("p1-1", {}).update(coordinator.commands[-1][1])
    assert memory.is_on is True

    asyncio.run(memory.async_turn_off())
    assert coordinator.commands[-1] == ("p1-1", {"d100": 0})
    coordinator.states.setdefault("p1-1", {}).update(coordinator.commands[-1][1])
    assert memory.is_on is False

    indicator = next(
        entity
        for entity in entities
        if entity.device_id == "p1-1" and entity._attr_name == "Indicator Light"
    )
    indicator.hass = FakeHass()
    assert len({entity._attr_unique_id for entity in entities}) == len(entities)
    assert indicator.is_on is None
    asyncio.run(indicator.async_turn_on())
    assert coordinator.commands[-1] == ("p1-1", {"d101": "100000000"})
    coordinator.states.setdefault("p1-1", {}).update(coordinator.commands[-1][1])
    assert indicator.is_on is True
    asyncio.run(indicator.async_turn_off())
    assert coordinator.commands[-1] == ("p1-1", {"d101": "000000000"})
    coordinator.states.setdefault("p1-1", {}).update(coordinator.commands[-1][1])
    assert indicator.is_on is False


def test_stv1_screen_sync_button_sends_apk_command() -> None:
    button = _load_module("button")
    coordinator = FakeCoordinator()
    coordinator.devices.update(
        {
            "tv": {"did": "tv", "type": 1, "series": "STV1", "control": 3},
            "other": {"did": "other", "type": 1, "series": "STV1", "control": 1},
        }
    )
    entry = types.SimpleNamespace(runtime_data=coordinator)
    entities = []
    asyncio.run(button.async_setup_entry(None, entry, entities.extend))
    (sync,) = entities
    assert sync._attr_unique_id == "lepro_cloud_tv_screen_sync"
    sync.hass = FakeHass()
    asyncio.run(sync.async_added_to_hass())
    assert not sync.available
    coordinator.states["tv"] = {"online": 1, "d2": 2}
    coordinator.listeners[0]("tv")
    assert sync.available
    assert sync.write_count == 1
    asyncio.run(sync.async_press())
    assert coordinator.commands == [("tv", {"d2": 5})]
    assert coordinator.states["tv"]["d2"] == 2
    sync.remove_callbacks[0]()
    assert coordinator.listeners == []


def test_stv1_exposes_verified_status_and_auto_toggle_switches() -> None:
    switch = _load_module("switch")
    coordinator = FakeCoordinator()
    device = {"did": "stv-1", "type": 1, "series": "STV1", "name": "TV Strip"}
    coordinator.devices["stv-1"] = device
    coordinator.states["stv-1"] = {"online": 1, "d157": 1, "d172": 0}
    entry = types.SimpleNamespace(runtime_data=coordinator)
    entities: list[Any] = []
    asyncio.run(
        switch.async_setup_entry(
            FakeHass(), entry, lambda added: entities.extend(added)
        )
    )
    settings = [entity for entity in entities if entity.device_id == "stv-1"]
    assert [entity._attr_name for entity in settings] == [
        "Status LED",
        "Auto-Toggle Lights",
    ]
    assert all(entity._attr_entity_category == "config" for entity in settings)
    assert settings[0].is_on is True
    assert settings[1].is_on is False
    settings[1].hass = FakeHass()
    asyncio.run(settings[1].async_turn_on())
    assert coordinator.commands[-1] == ("stv-1", {"d172": 1})


def test_light_reports_modes_from_state_datapoints() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    entity = light.LeproCloudLight(
        coordinator, "light-1", coordinator.devices["light-1"]
    )

    assert entity.supported_color_modes == {"brightness"}
    assert entity.color_mode == "brightness"
    assert entity.brightness is None

    coordinator.states["light-1"] = {
        "d2": 0,
        "d3": 500,
        "d4": 0,
        "d5": "00b403e803e8",
    }

    assert entity.supported_color_modes == {"color_temp", "hs"}
    assert entity.color_mode == "color_temp"
    assert entity.brightness == 128
    assert entity.color_temp_kelvin == 2700
    assert entity.hs_color == (180.0, 100.0)

    coordinator.states["light-1"]["d2"] = 1
    assert entity.color_mode == "hs"
    assert entity.brightness == 255


def test_light_turn_on_honors_brightness_color_temp_and_hs_color() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    coordinator.states["light-1"] = {"d3": 64, "d4": 500, "d5": "000000000000"}
    entity = light.LeproCloudLight(
        coordinator, "light-1", coordinator.devices["light-1"]
    )
    entity.hass = FakeHass()

    asyncio.run(entity.async_turn_on(brightness=128))
    assert coordinator.commands[-1] == (
        "light-1",
        {"d1": 1, "d2": 0, "d3": 502, "d4": 500},
    )

    coordinator.states["light-1"].update(coordinator.commands[-1][1])
    asyncio.run(entity.async_turn_on(color_temp_kelvin=2700))
    assert coordinator.commands[-1] == (
        "light-1",
        {"d1": 1, "d2": 0, "d3": 502, "d4": 0},
    )

    asyncio.run(entity.async_turn_on(hs_color=(120, 50), brightness=255))
    assert coordinator.commands[-1] == (
        "light-1",
        {"d1": 1, "d2": 1, "d5": "007801F403E8"},
    )


def test_scene_mode_uses_a_supported_color_mode() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    coordinator.states["light-1"] = {
        "d2": 2,
        "d4": 500,
        "d5": "007801F403E8",
    }
    entity = light.LeproCloudLight(
        coordinator, "light-1", coordinator.devices["light-1"]
    )

    assert entity.supported_color_modes == {"hs", "color_temp"}
    assert entity.color_mode == "hs"


def test_tb1_uses_app_supplied_multipart_scenes() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    device = coordinator.devices["light-1"]
    device.update(
        {
            "series": "TB1",
            "scenes": [
                {
                    "scene": "Aurora",
                    "earthlight": {
                        "dp": "d50",
                        "res": "N01:P10001FF9700F2100010054R6U200020054V2000640000E1;",
                        "scene": "brightness=500",
                    },
                }
            ],
        }
    )
    coordinator.effect_types = {"TB1": "earthlight"}
    coordinator.states["light-1"] = {"d52": 500}
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    entity.hass = FakeHass()

    assert entity.effect_list == ["Aurora"]
    assert entity.supported_features == 1
    asyncio.run(entity.async_turn_on(effect="Aurora"))
    assert coordinator.commands[-1] == (
        "light-1",
        {
            "d1": 1,
            "d2": 2,
            "d50": "N01:P10001FF9700F2100010054R6U200020054V2000640000E1;",
            "d52": 500,
        },
    )
    coordinator.states["light-1"].update(coordinator.commands[-1][1])
    assert entity.effect == "Aurora"
    coordinator.states["light-1"]["d2"] = 0
    assert entity.effect is None


@pytest.mark.parametrize("series", ["TB1", "TB1-PRO"])
def test_tb1_motion_keeps_palette_and_brightness(series: str) -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    device = {"type": 1, "series": series}
    prefix = "N01:P10003FF000000FF000000FFF2100030004000500BB"
    tails = {
        "Steady": "000640000E1",
        "Breathe": "000640000E400B0000000B01664",
        "Rightward": "0026400B0E1",
        "Leftward": "0016400B0E1",
        "Gradient": "100640000E300B0C2O600B0",
        "Circle": "100640000E1C2O600B0",
    }
    state = {"d1": 1, "d2": 2, "d50": f"{prefix}U3V3{tails['Breathe']};", "d52": 437}
    coordinator.states["light-1"] = state
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    entity.hass = FakeHass()
    assert entity.effect == "Breathe (motion)"
    assert entity.effect_list == [f"{name} (motion)" for name in tails]
    for name, tail in tails.items():
        effect = f"{name} (motion)"
        asyncio.run(entity.async_turn_on(effect=effect))
        expected = {"d1": 1, "d2": 2, "d50": f"{prefix}U3V3{tail};", "d52": 437}
        assert coordinator.commands[-1] == ("light-1", expected)
        assert state["d50"] == f"{prefix}U3V3{tails['Breathe']};"


@pytest.mark.parametrize(
    "payload",
    [
        None,
        "N01:P10001FFFFFFF2100010019U3V3000640000E1;",
        "N01:P10001FF9700F2100010054R6U200020054V2000640000E1;",
    ],
)
def test_tb1_motion_requires_compatible_multicolour_palette(payload) -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    coordinator.states["light-1"] = {"d2": 2, "d50": payload}
    entity = light.LeproCloudLight(coordinator, "light-1", {"type": 1, "series": "TB1"})
    entity.hass = FakeHass()
    assert entity.effect_list is None
    with pytest.raises(ValueError, match="Unknown Lepro effect"):
        asyncio.run(entity.async_turn_on(effect="Breathe (motion)"))
    assert coordinator.commands == []


def test_striplight_uses_neonlight_scene_fallback() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    device = coordinator.devices["light-1"]
    device.update(
        {
            "series": "S1-5",
            "scenes": [
                {
                    "name": "Wave",
                    "neonlight": {"dp": "d50", "res": "N01:P10001FF9700E1;"},
                }
            ],
        }
    )
    coordinator.effect_types = {"S1-5": "striplight"}
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    entity.hass = FakeHass()

    assert entity.effect_list == ["Wave"]
    asyncio.run(entity.async_turn_on(effect="Wave"))
    assert coordinator.commands[-1] == (
        "light-1",
        {"d1": 1, "d2": 2, "d50": "N01:P10001FF9700E1;", "d52": 1000},
    )


def test_known_rgbic_uses_d52_before_its_first_state_report() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    device = coordinator.devices["light-1"]
    device["series"] = "S1-10"
    entity = light.LeproCloudLight(coordinator, "light-1", device)

    assert entity._brightness_datapoint == "d52"


def test_rgbic_light_uses_its_own_brightness_datapoint() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    coordinator.states["light-1"] = {
        "d2": 2,
        "d5": "007801F403E8",
        "d50": "N01:P10001FF9700E1;",
        "d52": 500,
    }
    entity = light.LeproCloudLight(
        coordinator, "light-1", coordinator.devices["light-1"]
    )
    entity.hass = FakeHass()

    assert entity.brightness == 128
    asyncio.run(entity.async_turn_on(brightness=128))
    assert coordinator.commands[-1] == ("light-1", {"d1": 1, "d2": 2, "d52": 502})


def test_light_preserves_non_d50_scene_payloads() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    device = coordinator.devices["light-1"]
    device.update(
        {
            "series": "B1",
            "scenes": [
                {
                    "name": "Breath",
                    "smartbulb": {
                        "dp": "d6",
                        "res": "000032006401007803E803E800000000",
                    },
                }
            ],
        }
    )
    coordinator.effect_types = {"B1": "smartbulb"}
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    entity.hass = FakeHass()

    assert set(entity.effect_list) == {"Breath", "Gradient", "Rainbow"}
    asyncio.run(entity.async_turn_on(effect="Breath"))
    assert coordinator.commands[-1] == (
        "light-1",
        {"d1": 1, "d2": 2, "d6": "000032006401007803E803E800000000"},
    )


def test_unknown_family_uses_root_d5_container_with_a_valid_d6_payload() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    value = "000032006401007803E803E800000000"
    device = {
        "type": 1,
        "series": "future-product",
        "scenes": [{"name": "Saved", "d5": {"dp": "d6", "res": value}}],
    }
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    entity.hass = FakeHass()
    asyncio.run(entity.async_turn_on(effect="Saved", brightness=128))
    assert coordinator.commands[-1] == (
        "light-1",
        {"d1": 1, "d2": 2, "d6": "000032006401007803E801F600000000"},
    )
    assert "light-1" not in coordinator.states


def test_family_payload_selection_never_chooses_an_arbitrary_nested_effect() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    device = {
        "type": 1,
        "series": "unknown",
        "scenes": [
            {"name": "Wrong family", "floorlight": {"dp": "d50", "res": "pattern"}}
        ],
    }
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    assert entity.effect_list is None


def test_hsv_scene_is_supported_as_d5_without_treating_it_as_d6() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    device = {
        "type": 1,
        "series": "B1",
        "scenes": [
            {"name": "Saved HSV", "smartbulb": {"dp": "d5", "res": "007801F403E8"}}
        ],
    }
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    assert entity._scene_effects["Saved HSV"] == ("d5", "007801F403E8")
    assert set(entity.effect_list) == {"Gradient", "Rainbow", "Saved HSV"}


def test_mqtt_entities_disable_home_assistant_polling() -> None:
    light = _load_module("light")
    switch = _load_module("switch")
    binary_sensor = _load_module("binary_sensor")

    assert light.LeproCloudLight._attr_should_poll is False
    assert switch.LeproCloudPlugSwitch._attr_should_poll is False
    assert switch.LeproCloudStvSettingSwitch._attr_should_poll is False
    assert binary_sensor.LeproCloudConnectionSensor._attr_should_poll is False


def test_numeric_favorites_use_named_brightness_and_survive_dimming() -> None:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    device = {
        "type": 1,
        "series": "B1",
        "scenes": [
            {
                "name": name,
                "smartbulb": {"dp": "d3", "res": "", "scene": f"brightness={level}"},
            }
            for name, level in (("Low", 250), ("Mid", 500))
        ],
    }
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    entity.hass = FakeHass()
    asyncio.run(entity.async_turn_on(effect="Mid"))
    assert coordinator.commands[-1][1] == {"d1": 1, "d2": 2, "d3": 500}
    assert entity.effect is None
    coordinator.states["light-1"] = {"d2": 2, "d3": 500}
    assert entity.effect == "Mid"
    asyncio.run(entity.async_turn_on(brightness=64))
    values = coordinator.commands[-1][1]
    assert values == {"d1": 1, "d2": 2, "d3": 251}
    coordinator.states["light-1"].update(values)
    assert entity.effect == "Mid"


@pytest.mark.parametrize(
    "group_source", ["paged", "embedded", "embedded_page_error", "device_ids"]
)
def test_group_favorites_load_and_play_for_compatible_light_members(
    group_source: str,
) -> None:
    client = _load_module("client")
    light = _load_module("light")
    api = client.LeproApi.__new__(client.LeproApi)
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    co.api = api
    co.states = {}
    co.effect_types = {}
    co.devices = {
        did: {"did": did, "type": 1, "series": series, "_family_ids": ["home"]}
        for did, series in (
            ("one", "S1-30"),
            ("two", "S1-5"),
            ("bulb", "B1"),
            ("ceiling", "T1"),
            ("other", "S1-5"),
        )
    }
    co.devices["plug"] = {
        "did": "plug",
        "type": 2,
        "series": "P1",
        "_family_ids": ["home"],
    }
    calls = []
    membership_removed = False
    pattern = "N01:P1000100FF00F210001003CU3V3000640000E1;"

    favorite = {
        "cid": 1,
        "name": "Group favorite",
        "striplight": {"dp": "d50", "res": pattern},
        "smartbulb": {"dp": "d5", "res": "007801F403E8"},
        "d5": {"dp": "d50", "res": pattern},
    }

    async def request(method, path):
        assert method == "GET"
        calls.append(path)
        if "/group/list/" in path:
            assert "/fid/home/type/0/" in path
            if membership_removed:
                return {"list": []}
            return {
                "list": [
                    {
                        "gid": "group",
                        "scenes": []
                        if group_source in {"paged", "device_ids"}
                        else [favorite],
                        "devices": ["one", "two", "bulb", "ceiling", "plug"]
                        if group_source == "device_ids"
                        else None,
                        "devicesInfo": []
                        if group_source == "device_ids"
                        else [
                            {"did": did}
                            for did in ("one", "two", "bulb", "ceiling", "plug")
                        ],
                    },
                    {"gid": "unrelated", "devicesInfo": [{"did": "absent"}]},
                ]
            }
        if "/gid/group/cid/0/limit/6/" in path:
            if group_source == "embedded_page_error":
                raise client.LeproApiError("group scene request unavailable")
            return {
                "list": [favorite] if group_source in {"paged", "device_ids"} else []
            }
        assert "/did/" in path or "/gid/group/cid/1/limit/6/" in path
        return {"list": []}

    api._request = request
    asyncio.run(co._load_device_scenes())
    assert sum("/group/list/" in path for path in calls) == 1
    assert sum("/gid/group/" in path for path in calls) == (
        2 if group_source in {"paged", "device_ids"} else 1
    )
    assert not any("/gid/unrelated/" in path for path in calls)
    controls = FakeCoordinator()
    for did in ("one", "two"):
        entity = light.LeproCloudLight(controls, did, co.devices[did])
        entity.hass = FakeHass()
        assert entity.effect_list == ["Group favorite"]
        asyncio.run(entity.async_turn_on(effect="Group favorite"))
        assert controls.commands[-1] == (
            did,
            {"d1": 1, "d2": 2, "d50": pattern, "d52": 1000},
        )
    assert (
        light.LeproCloudLight(controls, "other", co.devices["other"]).effect_list
        is None
    )
    bulb = light.LeproCloudLight(controls, "bulb", co.devices["bulb"])
    bulb.hass = FakeHass()
    assert "Group favorite" in bulb.effect_list
    asyncio.run(bulb.async_turn_on(effect="Group favorite"))
    assert controls.commands[-1] == ("bulb", {"d1": 1, "d2": 2, "d5": "007801F403E8"})
    assert co.devices["ceiling"]["scenes"] == []
    assert co.devices["plug"]["scenes"] == []
    membership_removed = True
    asyncio.run(co._load_device_scenes())
    assert co.devices["one"]["scenes"] == []
    assert co.devices["two"]["scenes"] == []


def test_e1_60_direct_favorites_keep_distinct_scene_ids_at_same_cursor() -> None:
    client = _load_module("client")
    light = _load_module("light")
    api = client.LeproApi.__new__(client.LeproApi)
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    co.api = api
    co.effect_types = {}
    device = {"did": "eaves", "series": "E1-60", "type": 1, "_family_ids": ["home"]}
    co.devices = {"eaves": device}
    pattern = "N01:P10002FF00000000FFF210002001E001EU3V3100640000E3007EC2O6007E;"
    favorite = {
        "id": 101,
        "cid": 7,
        "name": "Direct favorite",
        "striplight": {"dp": "d50", "res": pattern},
    }
    incompatible = {
        "id": 102,
        "cid": 7,
        "smartbulb": {"dp": "d5", "res": "007801F403E8"},
    }

    async def request(method, path):
        assert method == "GET"
        if "/v3/scene/list/fid/home/did/eaves/cid/0/limit/6/" in path:
            return {"list": [favorite, incompatible]}
        assert (
            "/v3/scene/list/fid/home/did/eaves/cid/7/limit/6/" in path
            or "/group/list/fid/home/" in path
        )
        return {"list": []}

    api._request = request
    asyncio.run(co._load_device_scenes())
    controls = FakeCoordinator()
    entity = light.LeproCloudLight(controls, "eaves", device)
    entity.hass = FakeHass()
    assert entity.effect_list == ["Direct favorite"]
    asyncio.run(entity.async_turn_on(effect="Direct favorite"))
    assert controls.commands[-1] == (
        "eaves",
        {"d1": 1, "d2": 2, "d50": pattern, "d52": 1000},
    )


@pytest.mark.parametrize(
    ("first_cursor", "remote_effect"),
    [
        (7, "striplight"),
        ("7", "striplight"),
        (7.0, "striplight"),
        ("7.0", "striplight"),
        ("7e0", "striplight"),
        (7, "null"),
    ],
)
def test_e1_60_direct_favorite_on_later_page(
    first_cursor: float | str, remote_effect: str
) -> None:
    client = _load_module("client")
    light = _load_module("light")
    api = client.LeproApi.__new__(client.LeproApi)
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    co.api = api
    co.effect_types = {}
    device = {"did": "eaves", "series": "E1-60", "type": 1, "_family_ids": ["home"]}
    co.devices = {"eaves": device}
    pattern = "N01:P10002FF00000000FFF210002001E001EU3V3100640000E3007EC2O6007E;"
    favorite = {
        "id": 102,
        "cid": 8,
        "name": "Direct favorite",
        "striplight": {"dp": "d50", "res": pattern},
    }
    cursors = []

    async def request(method, path):
        assert method == "GET"
        if "/group/list/fid/home/" in path:
            return {"list": []}
        prefix = "/v3/scene/list/fid/home/did/eaves/cid/"
        assert path.startswith(prefix)
        cursor = int(path.removeprefix(prefix).split("/")[0])
        cursors.append(cursor)
        return {
            "list": {
                0: [{"id": 101, "cid": first_cursor}],
                7: [favorite],
                8: [],
            }[cursor]
        }

    async def product_configs():
        return [{"series": "E1-60", "colorPicker": "diyEaves", "effect": remote_effect}]

    async def load():
        await co._load_product_configs()
        await co._load_device_scenes()

    api._request = request
    api.async_product_configs = product_configs
    asyncio.run(load())
    assert cursors == [0, 7, 8]
    controls = FakeCoordinator()
    controls.effect_types = co.effect_types
    entity = light.LeproCloudLight(controls, "eaves", device)
    entity.hass = FakeHass()
    assert entity.effect_list == ["Direct favorite"]
    asyncio.run(entity.async_turn_on(effect="Direct favorite"))
    assert controls.commands[-1] == (
        "eaves",
        {"d1": 1, "d2": 2, "d50": pattern, "d52": 1000},
    )


def test_strip_device_favorites_survive_a_later_page_failure() -> None:
    client = _load_module("client")
    light = _load_module("light")
    api = client.LeproApi.__new__(client.LeproApi)
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    co.api = api
    co.states = {}
    co.effect_types = {}
    co.devices = {
        did: {"did": did, "type": 1, "series": series, "_family_ids": ["home"]}
        for did, series in (("one", "S1-30"), ("two", "S1-5"))
    }
    for product_id in (69, 70, 116):
        did = str(product_id)
        co.devices[did] = {
            "did": did,
            "type": 1,
            "proId": product_id,
            "_family_ids": ["home"],
        }
    pattern = "N01:P1000100FF00F210001001EU3V3000640000E1;"
    calls = []

    async def request(method, path):
        assert method == "GET"
        calls.append(path)
        if "/group/list/" in path:
            return {"list": []}
        if "/cid/1/" in path:
            raise client.LeproApiError("later page unavailable", http_status=503)
        assert "/v3/scene/list/fid/home/did/" in path and "/cid/0/limit/6/" in path
        return {
            "list": [
                {
                    "cid": 1,
                    "name": "Strip favourite",
                    "striplight": {"dp": "d50", "res": pattern},
                }
            ]
        }

    api._request = request
    asyncio.run(co._load_device_scenes())
    controls = FakeCoordinator()
    for did, device in co.devices.items():
        assert any(f"/did/{did}/cid/1/" in path for path in calls)
        entity = light.LeproCloudLight(controls, did, device)
        entity.hass = FakeHass()
        assert entity.effect_list == ["Strip favourite"]
        asyncio.run(entity.async_turn_on(effect="Strip favourite"))
        assert controls.commands[-1] == (
            did,
            {"d1": 1, "d2": 2, "d50": pattern, "d52": 1000},
        )


def test_apply_shared_effect_sends_pattern_and_rejects_unsupported_commands():
    light = _load_module("light")
    coordinator = FakeCoordinator()
    coordinator.states["light-1"] = {"online": 1}
    pattern = "N01:P1000100FF00F210001001EU3V3000640000E1;"
    returned = {"dp": "d50", "res": pattern}

    async def resolve(did, code):
        assert (did, code) == ("light-1", "shared")
        return returned

    coordinator.api = types.SimpleNamespace(async_shared_effect=resolve)
    device = {"type": 1, "series": "S1-30", "fwVersion": "2.1.13"}
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    entity.hass = FakeHass()
    asyncio.run(entity.async_apply_shared_effect(" shared "))
    assert coordinator.commands == [
        ("light-1", {"d1": 1, "d2": 2, "d50": pattern, "d52": 1000})
    ]
    returned.update({"dp": "d100", "res": "1"})
    with pytest.raises(ServiceValidationError, match="unsupported shared effect"):
        asyncio.run(entity.async_apply_shared_effect("shared"))
    assert len(coordinator.commands) == 1


def test_s1_favorites_accept_apk_hs_prefix_and_brightness_only_without_res():
    light = _load_module("light")
    coordinator = FakeCoordinator()
    device = {
        "type": 1,
        "series": "S1-5",
        "scenes": [
            {
                "name": "Colour",
                "striplight": {
                    "dp": "d5",
                    "res": "007801F4",
                    "scene": "brightness=500",
                },
            },
            {
                "name": "Brightness",
                "striplight": {"dp": "d52", "scene": "brightness=600"},
            },
        ],
    }
    entity = light.LeproCloudLight(coordinator, "light-1", device)
    entity.hass = FakeHass()
    assert entity.effect_list == ["Colour", "Brightness"]
    asyncio.run(entity.async_turn_on(effect="Colour"))
    assert coordinator.commands[-1][1] == {"d1": 1, "d2": 2, "d5": "007801F401F4"}
    coordinator.states["light-1"] = {"d2": 2, "d5": "007801F401F4"}
    assert entity.effect == "Colour"
    asyncio.run(entity.async_turn_on(effect="Brightness"))
    assert coordinator.commands[-1][1] == {"d1": 1, "d2": 2, "d52": 600}


def test_malformed_scene_datapoint_cannot_hide_valid_s1_favorites_or_break_get():
    client = _load_module("client")
    light = _load_module("light")
    device = {
        "type": 1,
        "series": "S1-5",
        "scenes": [
            {"name": "Malformed", "striplight": {"dp": ["d50"], "res": "invalid"}},
            {"name": "Valid", "striplight": {"dp": "d50", "res": "native-pattern"}},
        ],
    }
    controls = FakeCoordinator()
    entity = light.LeproCloudLight(controls, "light-1", device)
    assert entity.effect_list == ["Valid"]
    co = client.LeproCoordinator.__new__(client.LeproCoordinator)
    co.effect_types = {}
    assert co._state_query_datapoints(device) == (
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
