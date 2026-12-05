"""Named eaves-light patterns kept in Home Assistant, per config entry.

Lepro favourites belong to the account that saved them, so a Home Assistant
account that only has shared lights sees none of the owner's. Patterns saved
here are played through the same session and appear in the Effect list next
to the cloud favourites.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN

STORAGE_VERSION = 1


def storage_key(entry_id: str) -> str:
    """Return the storage key for one config entry's custom effects."""
    return f"{DOMAIN}.custom_effects.{entry_id}"


class CustomEffects:
    """Custom patterns by device id, then effect name."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, storage_key(entry_id)
        )
        self._effects: dict[str, dict[str, dict[str, Any]]] = {}

    async def async_load(self) -> None:
        """Load saved effects, ignoring malformed records."""
        data = await self._store.async_load()
        devices = data.get("devices") if isinstance(data, dict) else None
        self._effects = {}
        if not isinstance(devices, dict):
            return
        for did, effects in devices.items():
            if not isinstance(effects, dict):
                continue
            kept = {
                name: {"pattern": entry["pattern"], "brightness": entry["brightness"]}
                for name, entry in effects.items()
                if isinstance(name, str)
                and name.strip()
                and isinstance(entry, dict)
                and isinstance(entry.get("pattern"), str)
                and isinstance(entry.get("brightness"), int)
                and not isinstance(entry.get("brightness"), bool)
            }
            if kept:
                self._effects[str(did)] = kept

    def effects(self, did: str) -> dict[str, tuple[str, int]]:
        """Return name -> (pattern, brightness 1..1000) for one device."""
        return {
            name: (entry["pattern"], entry["brightness"])
            for name, entry in self._effects.get(str(did), {}).items()
        }

    async def async_set(
        self, did: str, name: str, pattern: str, brightness: int
    ) -> None:
        """Add or replace one named pattern and persist it."""
        self._effects.setdefault(str(did), {})[name] = {
            "pattern": pattern,
            "brightness": brightness,
        }
        await self._async_save()

    async def async_remove(self, did: str, name: str) -> bool:
        """Remove one named pattern; return False when it did not exist."""
        effects = self._effects.get(str(did), {})
        if name not in effects:
            return False
        del effects[name]
        if not effects:
            self._effects.pop(str(did), None)
        await self._async_save()
        return True

    async def async_remove_store(self) -> None:
        """Delete the stored file when the config entry is removed."""
        await self._store.async_remove()

    async def _async_save(self) -> None:
        await self._store.async_save({"devices": self._effects})
