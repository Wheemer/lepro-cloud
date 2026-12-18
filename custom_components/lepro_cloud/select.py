"""Select platform: choose an effect saved in Home Assistant on E1 and EE1 eaves lights."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import LeproCoordinator
from .const import DOMAIN
from .custom_effects import CustomEffects
from .device import device_info, is_light
from .patterns import custom_label, custom_name, supports_saved_effects

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a saved-effect picker for each supported eaves light."""
    coordinator: LeproCoordinator = entry.runtime_data
    store = getattr(coordinator, "custom_effects", None)
    if store is None:
        return
    async_add_entities(
        LeproCloudSavedEffectSelect(coordinator, store, did, device)
        for did, device in coordinator.devices.items()
        if is_light(device) and supports_saved_effects(device)
    )


class LeproCloudSavedEffectSelect(SelectEntity):
    """Pick one of the light's Home Assistant effects, ready to play or delete."""

    _attr_has_entity_name = True
    _attr_name = "Saved effect"
    _attr_icon = "mdi:playlist-star"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: LeproCoordinator,
        store: CustomEffects,
        device_id: str,
        device: dict[str, Any],
    ) -> None:
        self.coordinator = coordinator
        self.store = store
        self.device_id = device_id
        self._attr_unique_id = f"{DOMAIN}_{device_id}_saved_effect"
        self._attr_device_info = device_info(device, device_id, "Lepro Light")

    async def async_added_to_hass(self) -> None:
        """Follow changes to the saved effects."""
        self.async_on_remove(
            self.store.listen(
                lambda did: (
                    self.async_write_ha_state() if did == self.device_id else None
                )
            )
        )

    @property
    def options(self) -> list[str]:
        """Return the saved effects as the Effect list names them."""
        return [custom_label(name) for name in self.store.effects(self.device_id)]

    @property
    def current_option(self) -> str | None:
        """Return the chosen effect, if it is still saved."""
        name = self.store.selected(self.device_id)
        return custom_label(name) if name is not None else None

    async def async_select_option(self, option: str) -> None:
        """Choose a saved effect."""
        if not self.store.select(self.device_id, custom_name(option)):
            raise ServiceValidationError(f"No saved effect called {option!r}")
