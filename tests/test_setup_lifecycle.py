"""Tests for Lepro Cloud integration lifecycle setup."""

from __future__ import annotations

import asyncio
import sys
import types
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any, ClassVar

PACKAGE_PATH = Path(__file__).resolve().parents[1] / "custom_components" / "lepro_cloud"


def _load_integration_module() -> Any:
    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []
    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = object
    const = types.ModuleType("homeassistant.const")
    const.EVENT_HOMEASSISTANT_STOP = "homeassistant_stop"
    core = types.ModuleType("homeassistant.core")
    core.Event = object
    core.HomeAssistant = object
    exceptions = types.ModuleType("homeassistant.exceptions")

    class ConfigEntryAuthFailed(Exception):
        pass

    class ConfigEntryNotReady(Exception):
        pass

    exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    exceptions.ConfigEntryNotReady = ConfigEntryNotReady

    package = types.ModuleType("custom_components.lepro_cloud")
    package.__path__ = [str(PACKAGE_PATH)]
    client = types.ModuleType("custom_components.lepro_cloud.client")

    class LeproError(Exception):
        pass

    class LeproApiError(LeproError):
        pass

    class LeproAuthError(LeproError):
        pass

    class LeproMqttError(LeproError):
        pass

    class LeproCoordinator:
        def __init__(self, _hass: Any, _entry: Any, api: Any = None) -> None:
            self.api = api
            self.started = False
            self.stopped = False

        async def async_start(self) -> None:
            self.started = True

        async def async_stop(self) -> None:
            self.stopped = True

    client.LeproApiError = LeproApiError
    client.LeproAuthError = LeproAuthError
    client.LeproCoordinator = LeproCoordinator
    client.LeproMqttError = LeproMqttError
    client.take_authenticated_api = lambda _hass, _account_id: None
    client.cache_authenticated_api = lambda *_args, **_kwargs: None

    integration_const = types.ModuleType("custom_components.lepro_cloud.const")
    integration_const.PLATFORMS = []
    integration_const.DOMAIN = "lepro_cloud"
    integration_const.REGIONS = {
        "europe": "api-eu-iot.lepro.com",
        "north_america": "api-na-iot.lepro.com",
        "far_east": "api-fe-iot.lepro.com",
    }

    custom_effects = types.ModuleType("custom_components.lepro_cloud.custom_effects")

    class CustomEffects:
        loaded: ClassVar[list[str]] = []
        removed: ClassVar[list[str]] = []

        def __init__(self, _hass: Any, entry_id: str) -> None:
            self.entry_id = entry_id

        async def async_load(self) -> None:
            CustomEffects.loaded.append(self.entry_id)

        async def async_remove_store(self) -> None:
            CustomEffects.removed.append(self.entry_id)

    custom_effects.CustomEffects = CustomEffects

    designer = types.ModuleType("custom_components.lepro_cloud.designer")
    designer.panel_updates = 0

    async def async_update_panel(_hass: Any) -> None:
        designer.panel_updates += 1

    designer.async_update_panel = async_update_panel

    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []
    config_validation = types.ModuleType("homeassistant.helpers.config_validation")
    config_validation.config_entry_only_config_schema = lambda domain: domain
    helpers.config_validation = config_validation
    helper_typing = types.ModuleType("homeassistant.helpers.typing")
    helper_typing.ConfigType = dict

    sys.modules["homeassistant"] = homeassistant
    sys.modules["homeassistant.helpers"] = helpers
    sys.modules["homeassistant.helpers.config_validation"] = config_validation
    sys.modules["homeassistant.helpers.typing"] = helper_typing
    sys.modules["homeassistant.config_entries"] = config_entries
    sys.modules["homeassistant.const"] = const
    sys.modules["homeassistant.core"] = core
    sys.modules["homeassistant.exceptions"] = exceptions
    sys.modules.setdefault("custom_components", types.ModuleType("custom_components"))
    sys.modules["custom_components.lepro_cloud"] = package
    sys.modules["custom_components.lepro_cloud.client"] = client
    sys.modules["custom_components.lepro_cloud.const"] = integration_const
    sys.modules["custom_components.lepro_cloud.custom_effects"] = custom_effects
    sys.modules["custom_components.lepro_cloud.designer"] = designer

    spec = spec_from_file_location(
        "custom_components.lepro_cloud", PACKAGE_PATH / "__init__.py"
    )
    assert spec and spec.loader
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeBus:
    def __init__(self) -> None:
        self.event_type: str | None = None
        self.listener: Any = None

    def async_listen_once(self, event_type: str, listener: Any) -> Any:
        self.event_type = event_type
        self.listener = listener
        return lambda: None


class FakeConfigEntries:
    async def async_forward_entry_setups(
        self, _entry: Any, _platforms: list[Any]
    ) -> None:
        return None

    async def async_unload_platforms(self, _entry: Any, _platforms: list[Any]) -> bool:
        return True


class FakeHass:
    def __init__(self) -> None:
        self.bus = FakeBus()
        self.data: dict[str, Any] = {}
        self.config_entries = FakeConfigEntries()


class FakeEntry:
    def __init__(self) -> None:
        self.data = {"region": "north_america"}
        self.entry_id = "entry-1"
        self.runtime_data: Any = None
        self.unique_id = "north_america:user.com"
        self.unload_callbacks: list[Any] = []

    def async_on_unload(self, callback: Any) -> None:
        self.unload_callbacks.append(callback)


def test_core_stop_cleans_up_the_mqtt_coordinator() -> None:
    module = _load_integration_module()
    hass = FakeHass()
    entry = FakeEntry()

    assert asyncio.run(module.async_setup_entry(hass, entry)) is True
    assert entry.runtime_data.started is True
    assert entry.runtime_data.custom_effects.entry_id == "entry-1"
    assert hass.bus.event_type == "homeassistant_stop"
    assert len(entry.unload_callbacks) == 1

    asyncio.run(hass.bus.listener(None))
    assert entry.runtime_data.stopped is True


def test_platform_setup_failure_stops_the_mqtt_coordinator() -> None:
    module = _load_integration_module()
    hass = FakeHass()
    entry = FakeEntry()

    class FailingConfigEntries(FakeConfigEntries):
        async def async_forward_entry_setups(
            self, _entry: Any, _platforms: list[Any]
        ) -> None:
            raise RuntimeError("platform setup failed")

    hass.config_entries = FailingConfigEntries()
    try:
        asyncio.run(module.async_setup_entry(hass, entry))
    except RuntimeError as err:
        assert str(err) == "platform setup failed"
    else:
        raise AssertionError("expected platform setup failure")
    assert entry.runtime_data.started is True
    assert entry.runtime_data.stopped is True


def test_unload_stops_mqtt_and_a_later_setup_creates_a_fresh_coordinator() -> None:
    module = _load_integration_module()
    hass = FakeHass()
    entry = FakeEntry()

    assert asyncio.run(module.async_setup_entry(hass, entry)) is True
    first_coordinator = entry.runtime_data

    assert asyncio.run(module.async_unload_entry(hass, entry)) is True
    assert first_coordinator.stopped is True

    assert asyncio.run(module.async_setup_entry(hass, entry)) is True
    assert entry.runtime_data is not first_coordinator
    assert entry.runtime_data.started is True


def test_removing_the_entry_deletes_its_custom_effects() -> None:
    module = _load_integration_module()
    custom_effects = sys.modules["custom_components.lepro_cloud.custom_effects"]
    custom_effects.CustomEffects.removed.clear()

    asyncio.run(module.async_remove_entry(FakeHass(), FakeEntry()))

    assert custom_effects.CustomEffects.removed == ["entry-1"]
