"""Effect name field for capturing an S1 favourite."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .device import device_info, is_light
from .patterns import supports_effect_capture

if TYPE_CHECKING:
    from .custom_effects import CustomEffects


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up the name field on supported S1 device pages."""
    coordinator = entry.runtime_data
    store = getattr(coordinator, "custom_effects", None)
    if store is None:
        return
    entities = [
        LeproCloudEffectName(store, did, device)
        for did, device in coordinator.devices.items()
        if is_light(device) and supports_effect_capture(device)
    ]
    if entities:
        async_add_entities(entities)


class LeproCloudEffectName(TextEntity):
    """Hold the draft name for this light until the entry is unloaded."""

    _attr_has_entity_name = True
    _attr_name = "Effect name"
    _attr_icon = "mdi:form-textbox"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min = 0
    _attr_native_max = 100
    _attr_should_poll = False

    def __init__(self, store: CustomEffects, did: str, device: dict[str, Any]) -> None:
        self.store = store
        self.device_id = did
        self._attr_unique_id = f"{DOMAIN}_{did}_effect_name"
        self._attr_device_info = device_info(device, did, "Lepro Light")

    @property
    def native_value(self) -> str:
        """Return the draft name for this light."""
        return self.store.capture_names.get(self.device_id, "")

    async def async_set_value(self, value: str) -> None:
        """Update the draft name without saving or playing an effect."""
        self.store.capture_names[self.device_id] = value
        self.async_write_ha_state()
