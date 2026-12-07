"""Entity actions for native E1 and EE1 eaves patterns."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_platform_entity_service

from .const import DOMAIN

SERVICE_PLAY_PATTERN = "play_pattern"
SERVICE_SAVE_EFFECT = "save_effect"
SERVICE_DELETE_EFFECT = "delete_effect"

_BRIGHTNESS_PCT = vol.All(vol.Coerce(int), vol.Range(min=1, max=100))


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the pattern actions once for every Lepro Cloud light."""
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_PLAY_PATTERN,
        entity_domain="light",
        func="async_play_pattern",
        schema={
            vol.Required("pattern"): cv.string,
            vol.Optional("brightness_pct"): _BRIGHTNESS_PCT,
        },
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SAVE_EFFECT,
        entity_domain="light",
        func="async_save_effect",
        schema={
            vol.Required("name"): cv.string,
            vol.Required("pattern"): cv.string,
            vol.Optional("brightness_pct", default=100): _BRIGHTNESS_PCT,
        },
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_DELETE_EFFECT,
        entity_domain="light",
        func="async_delete_effect",
        schema={vol.Required("name"): cv.string},
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "apply_shared_effect",
        entity_domain="light",
        func="async_apply_shared_effect",
        schema={vol.Required("code"): cv.string},
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "save_current_effect",
        entity_domain="light",
        func="async_save_current_effect",
        schema={vol.Required("name"): cv.string},
    )
