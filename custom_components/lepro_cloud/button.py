"""Button platform: delete an effect saved in Home Assistant on E1 and EE1 eaves lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import LeproCoordinator
from .const import DOMAIN
from .custom_effects import CustomEffects
from .device import device_info, is_light
from .patterns import supports_custom_patterns


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a delete button for each supported eaves light."""
    coordinator: LeproCoordinator = entry.runtime_data
    store = getattr(coordinator, "custom_effects", None)
    if store is None:
        return
    async_add_entities(
        LeproCloudDeleteSavedEffectButton(store, did, device)
        for did, device in coordinator.devices.items()
        if is_light(device) and supports_custom_patterns(device)
    )


class LeproCloudDeleteSavedEffectButton(ButtonEntity):
    """Delete the effect chosen in the light's Saved effect picker."""

    _attr_has_entity_name = True
    _attr_name = "Delete saved effect"
    _attr_icon = "mdi:delete"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(
        self, store: CustomEffects, device_id: str, device: dict[str, Any]
    ) -> None:
        self.store = store
        self.device_id = device_id
        self._attr_unique_id = f"{DOMAIN}_{device_id}_delete_saved_effect"
        self._attr_device_info = device_info(device, device_id, "Lepro Light")

    async def async_press(self) -> None:
        """Delete the chosen saved effect."""
        name = self.store.selected(self.device_id)
        if name is None:
            raise ServiceValidationError(
                "Choose an effect in Saved effect before deleting"
            )
        await self.store.async_remove(self.device_id, name)
