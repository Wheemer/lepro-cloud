"""Buttons for saved eaves effects and TV screen sync."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import LeproCoordinator
from .const import DOMAIN
from .device import device_info, is_light, product_series
from .patterns import supports_custom_patterns
from .protocol import DP_WORK_MODE, WORK_MODE_SCREEN_SYNC

if TYPE_CHECKING:
    from .custom_effects import CustomEffects


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up buttons for supported light models."""
    coordinator: LeproCoordinator = entry.runtime_data
    store = getattr(coordinator, "custom_effects", None)
    entities: list[ButtonEntity] = []
    for did, device in coordinator.devices.items():
        if not is_light(device):
            continue
        if product_series(device) == "STV1":
            entities.append(LeproCloudScreenSyncButton(coordinator, did, device))
        elif store is not None and supports_custom_patterns(device):
            entities.append(LeproCloudDeleteSavedEffectButton(store, did, device))
    if entities:
        async_add_entities(entities)


class LeproCloudScreenSyncButton(ButtonEntity):
    """Start TV screen sync on an STV1 backlight."""

    _attr_has_entity_name = True
    _attr_name = "Start screen sync"
    _attr_icon = "mdi:television-ambient-light"
    _attr_should_poll = False

    def __init__(
        self, coordinator: LeproCoordinator, device_id: str, device: dict[str, Any]
    ) -> None:
        self.coordinator = coordinator
        self.device_id = device_id
        self._attr_unique_id = f"{DOMAIN}_{device_id}_screen_sync"
        self._attr_device_info = device_info(device, device_id, "Lepro TV Light Strip")

    async def async_added_to_hass(self) -> None:
        """Follow changes to device availability."""
        self.async_on_remove(self.coordinator.listen(self._async_device_updated))

    def _async_device_updated(self, did: str) -> None:
        if did == self.device_id:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Return whether the TV backlight can receive a command."""
        return self.coordinator.device_available(self.device_id)

    async def async_press(self) -> None:
        """Send the APK's DpStvPlay command."""
        await self.hass.async_add_executor_job(
            self.coordinator.command,
            self.device_id,
            {DP_WORK_MODE: WORK_MODE_SCREEN_SYNC},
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
