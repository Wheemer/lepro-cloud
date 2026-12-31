"""Light platform for Lepro Cloud."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .capabilities import (
    has_native_cct,
    pattern_length,
    resolved_picker,
    uses_native_rgb,
    uses_pattern_cct,
)
from .catalog import BULB_PRESETS, PRODUCT_CONFIGS
from .client import LeproApiError, LeproCoordinator
from .const import DOMAIN
from .device import device_info, is_light, product_series
from .log_helpers import device_details, device_index, safe_picker, state_fields
from .patterns import (
    PatternError,
    custom_label,
    custom_name,
    parse_pattern,
    supports_custom_patterns,
    supports_effect_capture,
    supports_saved_effects,
    tb1_motion_payloads,
    validate_pattern,
)
from .protocol import (
    DP_BRIGHTNESS,
    DP_COLOR,
    DP_RGBIC_BRIGHTNESS,
    DP_TEMPERATURE,
    DP_WORK_MODE,
    MAX_HA_KELVIN,
    MIN_HA_KELVIN,
    RGBIC_MULTIPART_SCENE_SERIES,
    WORK_MODE_COLOR,
    WORK_MODE_SCENE,
    WORK_MODE_WHITE,
    brightness_payload,
    color_payload,
    device_brightness,
    ha_to_lepro_brightness,
    lepro_hsv_to_hs,
    lepro_temperature_to_kelvin,
    lepro_to_ha_brightness,
    on_payload,
    parse_lepro_hsv,
    parse_rgbic_solid,
    parse_rgbic_white,
    parse_wire_integer,
    rgbic_colour_payload,
    rgbic_white_payload,
    scene_brightness,
    state_datapoints_for_series,
    state_is_on,
    white_payload,
)
from .scenes import effect_family, favourite_entries, selected_effect

_LOGGER = logging.getLogger(__name__)

ATTR_LED_COUNT = "led_count"
ATTR_CUSTOM_EFFECTS = "custom_effects"
CAPTURE_REFRESH_TIMEOUT = 5


def _current_capture(coordinator: LeproCoordinator, did: str) -> tuple[str, int] | None:
    state = coordinator.states.get(did, {})
    if (
        not coordinator.device_available(did)
        or not state_is_on(state)
        or (
            state.get(DP_WORK_MODE) is not None
            and parse_wire_integer(state.get(DP_WORK_MODE)) != WORK_MODE_SCENE
        )
    ):
        return None
    if state.get(DP_WORK_MODE) is None and did not in coordinator._capture_untagged:
        return None
    pattern, level = coordinator.capture_reports.get(did, ("", 0))
    # Capture the native frame without applying the E1 editor grammar.
    if re.fullmatch(r"N01:P[0-9][A-Za-z0-9]{8,8189};", pattern) and 1 <= level <= 1000:
        return pattern, level
    return None


async def async_capture_current_effect(
    coordinator: LeproCoordinator, did: str, device: dict[str, Any], name: str
) -> None:
    """Store the active S1 pattern for the entity action and device-page button."""
    if not supports_effect_capture(device):
        raise ServiceValidationError("Saving the current effect requires an S1 strip")
    capture = _current_capture(coordinator, did)
    if capture is None:
        updated = asyncio.Event()

        def on_report(device_id: str) -> None:
            if device_id == did:
                updated.set()

        remove_listener = coordinator.listen(on_report)
        identifier = None
        try:
            identifier = coordinator.request_capture_state(did)
            if identifier is not None:
                async with asyncio.timeout(CAPTURE_REFRESH_TIMEOUT):
                    while (capture := _current_capture(coordinator, did)) is None:
                        await updated.wait()
                        updated.clear()
        except TimeoutError:
            pass
        finally:
            if identifier is not None:
                coordinator.finish_capture_state(did, identifier)
            remove_listener()
    if capture is None:
        raise ServiceValidationError(
            "The S1 strip has not reported a complete effect and brightness. "
            "Wait for the strip to come online. In the Lepro app, select another "
            "effect, then return to the effect you want to save. Wait until "
            "Effect ready to save is On before saving."
        )
    pattern, level = capture
    await _save_named_pattern(
        coordinator,
        did,
        name,
        pattern,
        level,
        favourite_entries(device, effect_family(device, coordinator.effect_types)),
    )


async def _save_named_pattern(
    coordinator: LeproCoordinator,
    did: str,
    name: str,
    pattern: str,
    level: int,
    cloud_effects: dict[str, tuple[str, str, int]],
) -> None:
    store = getattr(coordinator, "custom_effects", None)
    if store is None:
        raise ServiceValidationError("Custom effects are not available for this entry")
    name = custom_name(name)
    if not name:
        raise ServiceValidationError("Effect name must not be empty")
    if custom_label(name) in cloud_effects:
        raise ServiceValidationError(
            f"A Lepro favourite is already called {custom_label(name)!r}"
        )
    await store.async_set(did, name, pattern, level)


async def async_play_saved_effect(
    coordinator: LeproCoordinator,
    did: str,
    device: dict[str, Any],
    name: str,
    hass: HomeAssistant,
) -> None:
    """Play one effect saved in Home Assistant, for the device-page button.

    Goes through the light's own Effect path, so pattern validation and
    brightness handling are exactly what choosing the effect on the light
    would do.
    """
    store = getattr(coordinator, "custom_effects", None)
    if store is None or name not in store.effects(did):
        raise ServiceValidationError(f"No saved effect called {name!r}")
    entity = LeproCloudLight(coordinator, did, device)
    entity.hass = hass
    await entity.async_turn_on(effect=custom_label(name))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Lepro Cloud lights."""
    coordinator: LeproCoordinator = entry.runtime_data
    entities = []
    for did, device in coordinator.devices.items():
        if not _is_supported_light(device):
            continue
        entity = LeproCloudLight(coordinator, did, device)
        _LOGGER.debug(
            "Lepro light setup: %s device=%s picker=%r "
            "supported_color_modes=%s state_fields=%s",
            device_details(device),
            device_index(coordinator.devices, did),
            safe_picker(resolved_picker(device, PRODUCT_CONFIGS)),
            sorted(str(mode) for mode in entity.supported_color_modes),
            state_fields(coordinator.states.get(did, {})),
        )
        entities.append(entity)
    async_add_entities(entities)


class LeproCloudLight(LightEntity):
    """A Lepro cloud-controlled light."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False

    def __init__(
        self, coordinator: LeproCoordinator, device_id: str, device: dict[str, Any]
    ) -> None:
        self.coordinator = coordinator
        self.device_id = device_id
        self.device = device
        self._numeric_scene: tuple[str, str, int] | None = None
        self._attr_unique_id = f"{DOMAIN}_{device_id}"
        self._attr_device_info = device_info(device, device_id, "Lepro Light")

    async def async_added_to_hass(self) -> None:
        """Register for MQTT state updates and saved-effect changes."""
        self.async_on_remove(self.coordinator.listen(self._async_device_updated))
        store = getattr(self.coordinator, "custom_effects", None)
        if store is not None and supports_saved_effects(self.device):
            self.async_on_remove(store.listen(self._async_device_updated))

    def _async_device_updated(self, did: str) -> None:
        if did == self.device_id:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Return if the light is available."""
        return self.coordinator.device_available(self.device_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose the LED count and the effects saved in Home Assistant."""
        if not supports_saved_effects(self.device):
            return None
        attributes: dict[str, Any] = {
            ATTR_CUSTOM_EFFECTS: [custom_label(name) for name in self._custom_effects],
        }
        if self._supports_custom_patterns:
            attributes[ATTR_LED_COUNT] = self._led_count
        return attributes

    @property
    def is_on(self) -> bool | None:
        """Return true if the light is on."""
        return state_is_on(self.coordinator.states.get(self.device_id, {}))

    @property
    def brightness(self) -> int | None:
        """Return brightness in Home Assistant scale."""
        state = self.coordinator.states.get(self.device_id, {})
        if self._work_mode == WORK_MODE_SCENE:
            active = self._scene_effects.get(self.effect)
            if active and active[0] in {"d3", "d52"}:
                return lepro_to_ha_brightness(state.get(active[0]))
        if self._uses_pattern_white:
            # DiyBaseFragment.H1 reads neon_bright, not ordinary d3/d5 fields.
            return lepro_to_ha_brightness(state.get(DP_RGBIC_BRIGHTNESS))
        if self._work_mode == WORK_MODE_WHITE and DP_BRIGHTNESS in state:
            return lepro_to_ha_brightness(state[DP_BRIGHTNESS])
        if (
            self._work_mode == WORK_MODE_SCENE
            and effect_family(self.device, self.coordinator.effect_types) == "smartbulb"
        ):
            value = state.get("d6")
            if isinstance(value, str):
                try:
                    scene_brightness(value, 1000)
                    units = [
                        value[index : index + 22] for index in range(10, len(value), 22)
                    ]
                    return lepro_to_ha_brightness(
                        max(
                            int(
                                unit[14:18]
                                if int(unit[2:14], 16) == 0
                                else unit[10:14],
                                16,
                            )
                            for unit in units
                        )
                    )
                except ValueError:
                    return None
        if self._work_mode == WORK_MODE_COLOR or (
            self._work_mode == WORK_MODE_SCENE
            and self._brightness_datapoint == DP_BRIGHTNESS
            and "d6" not in state
        ):
            hsv = parse_lepro_hsv(state.get(DP_COLOR))
            if hsv is not None:
                return lepro_to_ha_brightness(hsv[2])
        return lepro_to_ha_brightness(state.get(self._brightness_datapoint))

    @property
    def _brightness_datapoint(self) -> str:
        """Select the reported brightness datapoint for this product family."""
        state = self.coordinator.states.get(self.device_id, {})
        series = product_series(self.device)
        if (
            self._work_mode == WORK_MODE_WHITE
            and not self._uses_pattern_white
            and ColorMode.COLOR_TEMP in self.supported_color_modes
        ):
            # Mixed palettes use d3 for the conventional white tab even when
            # the same product uses native d50/d52 on its RGB/effect tabs.
            return DP_BRIGHTNESS
        if (
            self._uses_native_pattern
            or DP_RGBIC_BRIGHTNESS in state
            or DP_RGBIC_BRIGHTNESS in state_datapoints_for_series(series)
            or any(
                datapoint == "d50" for datapoint, _value in self._scene_effects.values()
            )
        ):
            return DP_RGBIC_BRIGHTNESS
        return DP_BRIGHTNESS

    @property
    def _work_mode(self) -> int:
        """Return the active device work mode without inventing a mode."""
        try:
            return int(
                self.coordinator.states.get(self.device_id, {}).get(DP_WORK_MODE)
            )
        except (TypeError, ValueError):
            return WORK_MODE_WHITE

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        """Return color modes supported by currently reported datapoints."""
        state = self.coordinator.states.get(self.device_id, {})
        modes = set()
        picker = resolved_picker(self.device, PRODUCT_CONFIGS)
        series = product_series(self.device)
        if has_native_cct(series, picker):
            return {ColorMode.HS, ColorMode.COLOR_TEMP}
        if uses_native_rgb(series, picker):
            return {ColorMode.HS}
        if picker == "":
            return {ColorMode.BRIGHTNESS}
        if picker == "rgbcw":
            return {ColorMode.HS, ColorMode.COLOR_TEMP}
        if picker == "rgb":
            modes = {ColorMode.HS}
            if effect_family(
                self.device, self.coordinator.effect_types
            ) == "smartbulb" and (
                self.device.get("_native_color_temp")
                or (
                    DP_TEMPERATURE in state
                    and lepro_temperature_to_kelvin(state[DP_TEMPERATURE]) is not None
                )
            ):
                modes.add(ColorMode.COLOR_TEMP)
            return modes
        if picker in {
            "diy",
            "diy2",
            "diyEaves",
            "diyStar",
            "diyString",
            "diyMusic",
        }:
            return {ColorMode.HS}
        if parse_lepro_hsv(state.get(DP_COLOR)) is not None:
            modes.add(ColorMode.HS)
        if lepro_temperature_to_kelvin(state.get(DP_TEMPERATURE)) is not None:
            modes.add(ColorMode.COLOR_TEMP)
        return modes or {ColorMode.BRIGHTNESS}

    @property
    def color_mode(self) -> ColorMode:
        """Return the active HA color mode from Lepro d2 work mode."""
        work_mode = self._work_mode

        supported = self.supported_color_modes
        if self._uses_pattern_white:
            # E1's RGB/white tab follows the native pattern (P1 versus P4);
            # placeholder or legacy ordinary work modes do not select d4/d5.
            if (
                work_mode in (WORK_MODE_WHITE, WORK_MODE_COLOR, WORK_MODE_SCENE)
                and self._uses_pattern_white
                and parse_rgbic_white(
                    self.coordinator.states.get(self.device_id, {}).get("d50")
                )
                is not None
            ):
                return ColorMode.COLOR_TEMP
            return ColorMode.HS
        if work_mode == WORK_MODE_COLOR and ColorMode.HS in supported:
            return ColorMode.HS
        if work_mode == WORK_MODE_WHITE and ColorMode.COLOR_TEMP in supported:
            return ColorMode.COLOR_TEMP
        if (
            work_mode == WORK_MODE_SCENE
            and self._uses_native_pattern
            and parse_rgbic_white(
                self.coordinator.states.get(self.device_id, {}).get("d50")
            )
            is not None
            and ColorMode.COLOR_TEMP in supported
        ):
            return ColorMode.COLOR_TEMP
        if ColorMode.HS in supported:
            return ColorMode.HS
        if ColorMode.COLOR_TEMP in supported:
            return ColorMode.COLOR_TEMP
        return ColorMode.BRIGHTNESS

    @property
    def supported_features(self) -> LightEntityFeature:
        """Return the features backed by app-provided device data."""
        return (
            LightEntityFeature.EFFECT if self._scene_effects else LightEntityFeature(0)
        )

    @property
    def effect_list(self) -> list[str] | None:
        """Return the scenes and motions available for this light."""
        effects = self._scene_effects
        return list(effects) or None

    @property
    def effect(self) -> str | None:
        """Return the selected scene when its exact payload is reported."""
        if self._work_mode != WORK_MODE_SCENE:
            return None
        state = self.coordinator.states.get(self.device_id, {})
        if self._numeric_scene is not None:
            name, dp, level = self._numeric_scene
            if (
                self._scene_effects.get(name, (None, None))[0] == dp
                and state.get(dp) == level
            ):
                return name
        numeric_matches = []
        for name, (datapoint, value, level) in self._scene_entries.items():
            current = state.get(datapoint)
            if datapoint in {"d3", "d52"}:
                expected = device_brightness(
                    level,
                    effect=True,
                    series=product_series(self.device),
                    firmware=str(self.device.get("fwVersion") or ""),
                )
                if current == expected:
                    numeric_matches.append(name)
                continue
            if current == value:
                return name
            if datapoint == "d6" and isinstance(current, str):
                try:
                    if scene_brightness(current, 1000) == scene_brightness(value, 1000):
                        return name
                except ValueError:
                    pass
            if (
                datapoint == DP_COLOR
                and isinstance(current, str)
                and re.fullmatch(r"[0-9a-fA-F]{12}", value)
                and re.fullmatch(r"[0-9a-fA-F]{12}", current)
                and current[:8].lower() == value[:8].lower()
            ):
                return name
        return numeric_matches[0] if len(numeric_matches) == 1 else None

    @property
    def _scene_effects(self) -> dict[str, tuple[str, str]]:
        return {
            name: (dp, payload)
            for name, (dp, payload, _) in self._scene_entries.items()
        }

    @property
    def _scene_entries(self) -> dict[str, tuple[str, str, int]]:
        """Combine cloud favourites, custom patterns and compatible motions."""
        effects = dict(self._cloud_scene_entries)
        for name, (pattern, level) in self._custom_effects.items():
            effects.setdefault(custom_label(name), ("d50", pattern, level))
        if product_series(self.device) in RGBIC_MULTIPART_SCENE_SERIES:
            state = self.coordinator.states.get(self.device_id, {})
            brightness = parse_wire_integer(state.get(DP_RGBIC_BRIGHTNESS)) or 1000
            for name, payload in tb1_motion_payloads(state.get("d50")).items():
                effects.setdefault(name, ("d50", payload, brightness))
        return effects

    @property
    def _custom_effects(self) -> dict[str, tuple[str, int]]:
        store = getattr(self.coordinator, "custom_effects", None)
        if store is None or not supports_saved_effects(self.device):
            return {}
        return store.effects(self.device_id)

    @property
    def _cloud_scene_entries(self) -> dict[str, tuple[str, str, int]]:
        """Keep each named payload with its own saved brightness."""
        effect_type = effect_family(self.device, self.coordinator.effect_types)
        effects = favourite_entries(self.device, effect_type)
        if effect_type == "smartbulb":
            for name, value in BULB_PRESETS.items():
                effects.setdefault(name, ("d6", value, 1000))
        return effects

    @property
    def _uses_native_pattern(self) -> bool:
        series = product_series(self.device)
        return uses_native_rgb(series, resolved_picker(self.device, PRODUCT_CONFIGS))

    @property
    def _uses_pattern_white(self) -> bool:
        series = product_series(self.device)
        return uses_pattern_cct(series, resolved_picker(self.device, PRODUCT_CONFIGS))

    def _pattern_length(self) -> int:
        state = self.coordinator.states.get(self.device_id, {})
        series = product_series(self.device)
        if series.startswith("E1-") and not state.get("d53"):
            parsed = parse_rgbic_solid(state.get("d50")) or parse_rgbic_white(
                state.get("d50")
            )
            if parsed is not None:
                return parsed[1]
        return pattern_length(self.device, state)

    @property
    def _supports_custom_patterns(self) -> bool:
        """Return whether this light supports custom eaves patterns."""
        return supports_custom_patterns(self.device)

    @property
    def _led_count(self) -> int | None:
        """Return the reported LED count, or the running pattern's coverage."""
        state = self.coordinator.states.get(self.device_id, {})
        reported = parse_wire_integer(state.get("d53"))
        ee1 = product_series(self.device).startswith("EE1-")
        if ee1:
            if reported is not None and 15 <= reported <= 65535 and reported % 15 == 0:
                return reported
            # The app's 90-LED default is for editing before discovery.
            # Require a real count before writing a pattern to the device.
            return None
        if reported is not None and 1 <= reported <= 65535:
            return reported
        try:
            return parse_pattern(state.get("d50")).led_count
        except PatternError:
            return None

    def _checked_pattern(self, pattern: str) -> str:
        if not self._supports_custom_patterns:
            raise ServiceValidationError(
                "Custom patterns are not available for this light model"
            )
        series = product_series(self.device)
        coverage = (
            self._pattern_length()
            if series in {"TB1", "TB1-PRO"}
            else self._led_count
        )
        try:
            validate_pattern(
                pattern,
                coverage,
                ee1=series.startswith("EE1-"),
            )
        except PatternError as err:
            raise ServiceValidationError(str(err)) from None
        return pattern.strip()

    def _pattern_level(self, brightness_pct: int | None) -> int:
        series = product_series(self.device)
        firmware = str(self.device.get("fwVersion") or "")
        if brightness_pct is not None:
            return device_brightness(
                int(brightness_pct) * 10, effect=True, series=series, firmware=firmware
            )
        return ha_to_lepro_brightness(
            self.brightness or 255, effect=True, series=series, firmware=firmware
        )

    async def async_apply_shared_effect(self, code: str) -> None:
        """Apply a Lepro community share code to this light."""
        code = code.strip()
        if not code or len(code) > 128:
            raise ServiceValidationError("Enter a valid Lepro share code")
        if not self.available:
            raise ServiceValidationError("The Lepro light is unavailable")
        try:
            effect = await self.coordinator.api.async_shared_effect(
                self.device_id, code
            )
        except LeproApiError:
            raise ServiceValidationError(
                "Lepro could not resolve the shared effect for this light"
            ) from None
        selected = selected_effect({"d5": effect}, None)
        if selected is None:
            raise ServiceValidationError("Lepro returned an unsupported shared effect")
        datapoint, value = selected
        level = self._pattern_level(None)
        values: dict[str, Any] = {
            **on_payload(True),
            DP_WORK_MODE: WORK_MODE_SCENE,
            datapoint: value,
        }
        if datapoint == "d50":
            values[DP_RGBIC_BRIGHTNESS] = level
        elif datapoint == DP_COLOR:
            values[DP_COLOR] = f"{value[:8]}{level:04X}"
        elif datapoint in {DP_BRIGHTNESS, DP_RGBIC_BRIGHTNESS}:
            values[datapoint] = level
        await self.hass.async_add_executor_job(
            self.coordinator.command, self.device_id, values
        )
        self._numeric_scene = None

    async def async_play_pattern(
        self, pattern: str, brightness_pct: int | None = None
    ) -> None:
        """Play a native pattern without saving it."""
        values: dict[str, Any] = on_payload(True)
        values.update(
            {
                DP_WORK_MODE: WORK_MODE_SCENE,
                "d50": self._checked_pattern(pattern),
                DP_RGBIC_BRIGHTNESS: self._pattern_level(brightness_pct),
            }
        )
        await self.hass.async_add_executor_job(
            self.coordinator.command, self.device_id, values
        )
        self._numeric_scene = None

    async def async_save_effect(
        self, name: str, pattern: str, brightness_pct: int = 100
    ) -> None:
        """Save a named pattern in Home Assistant for the Effect list."""
        await _save_named_pattern(
            self.coordinator,
            self.device_id,
            name,
            self._checked_pattern(pattern),
            int(brightness_pct) * 10,
            self._cloud_scene_entries,
        )

    async def async_save_current_effect(self, name: str) -> None:
        """Save the active S1 pattern reported by the light."""
        await async_capture_current_effect(
            self.coordinator, self.device_id, self.device, name
        )

    async def async_delete_effect(self, name: str) -> None:
        """Remove a pattern saved in Home Assistant."""
        store = getattr(self.coordinator, "custom_effects", None)
        name = custom_name(name)
        if store is None or not await store.async_remove(self.device_id, name):
            raise ServiceValidationError(f"No custom effect called {name!r}")

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """Read eaves RGB scene colour or the ordinary d5 HSV value."""
        if self._uses_pattern_white or (
            self._uses_native_pattern and self._work_mode == WORK_MODE_SCENE
        ):
            if self._work_mode not in (
                WORK_MODE_WHITE,
                WORK_MODE_COLOR,
                WORK_MODE_SCENE,
            ):
                return None
            parsed = parse_rgbic_solid(
                self.coordinator.states.get(self.device_id, {}).get("d50")
            )
            return parsed[0] if parsed is not None else None
        return lepro_hsv_to_hs(
            self.coordinator.states.get(self.device_id, {}).get(DP_COLOR)
        )

    @property
    def color_temp_kelvin(self) -> int | None:
        """Return color temperature from Lepro d4."""
        state = self.coordinator.states.get(self.device_id, {})
        if self._uses_pattern_white:
            if self._work_mode not in (
                WORK_MODE_WHITE,
                WORK_MODE_COLOR,
                WORK_MODE_SCENE,
            ):
                return None
            parsed = parse_rgbic_white(state.get("d50"))
            return parsed[0] if parsed is not None else None
        return lepro_temperature_to_kelvin(state.get(DP_TEMPERATURE))

    @property
    def min_color_temp_kelvin(self) -> int:
        """Return warmest supported white temperature."""
        return MIN_HA_KELVIN

    @property
    def max_color_temp_kelvin(self) -> int:
        """Return coolest supported white temperature."""
        return MAX_HA_KELVIN

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        requested_name = kwargs.get(ATTR_EFFECT)
        requested = self._scene_entries.get(requested_name)
        if ATTR_EFFECT in kwargs and requested is None:
            raise ValueError("Unknown Lepro effect")
        values: dict[str, Any] = on_payload(True)
        brightness = kwargs.get(ATTR_BRIGHTNESS, self.brightness or 255)
        scene_level = (
            requested[2] if requested and ATTR_BRIGHTNESS not in kwargs else None
        )
        numeric_scene = self._numeric_scene

        def level(*, effect: bool = False) -> int:
            if scene_level is not None:
                return device_brightness(
                    scene_level,
                    effect=True,
                    series=product_series(self.device),
                    firmware=str(self.device.get("fwVersion") or ""),
                )
            return ha_to_lepro_brightness(
                brightness,
                effect=effect,
                series=product_series(self.device),
                firmware=str(self.device.get("fwVersion") or ""),
            )

        if requested is not None:
            datapoint, value, saved_level = requested
            captured = (
                supports_effect_capture(self.device)
                and custom_name(requested_name) in self._custom_effects
                and requested_name not in self._cloud_scene_entries
            )
            if (
                datapoint == "d50"
                and self._supports_custom_patterns
                and requested_name not in self._cloud_scene_entries
            ):
                value = self._checked_pattern(value)
            numeric_scene = None
            values.update({DP_WORK_MODE: 2, datapoint: value})
            # The app sends scene brightness separately only for d50 RGBIC
            # payloads. All other scene datapoints already encode their own
            # values and must remain byte-for-byte intact.
            if datapoint == "d50":
                values[DP_RGBIC_BRIGHTNESS] = (
                    saved_level
                    if captured and ATTR_BRIGHTNESS not in kwargs
                    else level(effect=True)
                )
            elif datapoint == "d6" and ATTR_BRIGHTNESS in kwargs:
                values["d6"] = scene_brightness(value, level(effect=True))
            elif datapoint == "d5":
                values["d5"] = f"{value[:8]}{level(effect=True):04X}"
            elif datapoint in {"d3", "d52"}:
                values[datapoint] = level(effect=True)
                numeric_scene = (requested_name, datapoint, values[datapoint])
        elif ATTR_HS_COLOR in kwargs:
            numeric_scene = None
            if self._uses_native_pattern:
                values.update(
                    rgbic_colour_payload(
                        kwargs[ATTR_HS_COLOR],
                        level(effect=True),
                        self._pattern_length(),
                        floor=product_series(self.device) == "O1",
                    )
                )
            else:
                values.update(color_payload(kwargs[ATTR_HS_COLOR], brightness))
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            numeric_scene = None
            if self._uses_pattern_white:
                values.update(
                    rgbic_white_payload(
                        kwargs[ATTR_COLOR_TEMP_KELVIN],
                        level(effect=True),
                        self._pattern_length(),
                    )
                )
            else:
                values.update(white_payload(brightness, kwargs[ATTR_COLOR_TEMP_KELVIN]))
        elif ATTR_BRIGHTNESS in kwargs:
            active_name = self.effect
            active = self._scene_effects.get(active_name)
            if active and active[0] in {"d3", "d52"}:
                dp = active[0]
                values.update({DP_WORK_MODE: WORK_MODE_SCENE, dp: level(effect=True)})
                numeric_scene = (active_name, dp, values[dp])
            elif self._uses_native_pattern and self._work_mode in (
                WORK_MODE_WHITE,
                WORK_MODE_COLOR,
            ) and (
                self._uses_pattern_white
                or self._work_mode == WORK_MODE_COLOR
                or ColorMode.COLOR_TEMP not in self.supported_color_modes
            ):
                # LightBaseActivity.setBrightness calls rgbicBright(mode=2).
                # E1/PG1 RGB and white palettes never dim via d3/d4/d5.
                values.update(
                    {
                        DP_WORK_MODE: WORK_MODE_SCENE,
                        DP_RGBIC_BRIGHTNESS: level(effect=True),
                    }
                )
            # Keep active scene/music/TV modes and their existing native pattern.
            elif self._work_mode in (WORK_MODE_SCENE, 3, 5):
                if self._work_mode == 3 and self._brightness_datapoint == DP_BRIGHTNESS:
                    raise ValueError(
                        "Brightness control in app music mode is unavailable for this product"
                    )
                values[DP_WORK_MODE] = self._work_mode
                if self._work_mode == WORK_MODE_SCENE and (
                    effect_family(self.device, self.coordinator.effect_types)
                    == "smartbulb"
                    or self._brightness_datapoint == DP_BRIGHTNESS
                ):
                    state = self.coordinator.states.get(self.device_id, {})
                    if (active is not None and active[0] == "d5") or (
                        "d6" not in state
                        and parse_lepro_hsv(state.get("d5")) is not None
                    ):
                        values["d5"] = f"{state['d5'][:8]}{level(effect=True):04X}"
                    else:
                        current = state.get("d6")
                        if not isinstance(current, str):
                            raise ValueError(
                                "No valid scene data available for brightness adjustment"
                            )
                        values["d6"] = scene_brightness(current, level(effect=True))
                elif self._work_mode == 5:
                    # TVModeFragment's 0–100 seekbar writes progress * 10 directly.
                    values[DP_RGBIC_BRIGHTNESS] = max(
                        0, min(1000, round(int(brightness) * 1000 / 255))
                    )
                else:
                    values[DP_RGBIC_BRIGHTNESS] = level(effect=True)
            # A brightness-only service call must not change the active colour mode.
            elif self._work_mode == WORK_MODE_COLOR and self.hs_color is not None:
                values.update(color_payload(self.hs_color, kwargs[ATTR_BRIGHTNESS]))
            elif (
                self._work_mode == WORK_MODE_WHITE
                and self.color_temp_kelvin is not None
            ):
                values.update(
                    white_payload(kwargs[ATTR_BRIGHTNESS], self.color_temp_kelvin)
                )
            else:
                values.update(
                    brightness_payload(
                        kwargs[ATTR_BRIGHTNESS],
                        datapoint=self._brightness_datapoint,
                        work_mode=self._work_mode,
                    )
                )
        if DP_WORK_MODE in values and values[DP_WORK_MODE] in (0, 1):
            if DP_BRIGHTNESS in values:
                values[DP_BRIGHTNESS] = level()
            if DP_COLOR in values:
                values[DP_COLOR] = f"{values[DP_COLOR][:8]}{level():04X}"
        await self.hass.async_add_executor_job(
            self.coordinator.command, self.device_id, values
        )

        self._numeric_scene = numeric_scene

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        values = on_payload(False)
        await self.hass.async_add_executor_job(
            self.coordinator.command, self.device_id, values
        )


def _is_supported_light(device: dict[str, Any]) -> bool:
    """Return true when a discovered device is safe to expose as a basic light."""
    return is_light(device)
