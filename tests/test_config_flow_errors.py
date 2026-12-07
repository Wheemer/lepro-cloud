"""Tests for Lepro config-flow error mapping."""

from __future__ import annotations

import asyncio
import logging
import sys
import types
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock


def _load_config_flow_module() -> Any:
    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []
    homeassistant_const = types.ModuleType("homeassistant.const")
    homeassistant_const.CONF_PASSWORD = "password"
    homeassistant_const.CONF_USERNAME = "username"
    homeassistant_const.Platform = types.SimpleNamespace(
        BINARY_SENSOR="binary_sensor",
        BUTTON="button",
        LIGHT="light",
        SELECT="select",
        SWITCH="switch",
        TEXT="text",
    )

    class ConfigFlow:
        def __init_subclass__(cls, **_kwargs: Any) -> None:
            super().__init_subclass__()

        def __init__(self) -> None:
            self.context: dict[str, Any] = {}
            self.flow_id = "flow-id"
            self.handler = "lepro_cloud"
            self.hass: Any = None

        async def async_set_unique_id(
            self, unique_id: str | None = None, *, raise_on_progress: bool = True
        ) -> Any:
            self.context["unique_id"] = unique_id
            return self.hass.config_entries.async_entry_for_domain_unique_id(
                self.handler, unique_id
            )

        def _abort_if_unique_id_configured(self) -> None:
            return None

        def _get_reconfigure_entry(self) -> Any:
            return self.hass.config_entries.reconfigure_entry

        def _get_reauth_entry(self) -> Any:
            return self.hass.config_entries.reauth_entry

        def async_show_form(self, **kwargs: Any) -> dict[str, Any]:
            return {"type": "form", **kwargs}

        def async_abort(self, **kwargs: Any) -> dict[str, Any]:
            return {"type": "abort", **kwargs}

        def async_create_entry(self, **kwargs: Any) -> dict[str, Any]:
            return {"type": "create_entry", **kwargs}

        def async_update_reload_and_abort(
            self, entry: Any, **kwargs: Any
        ) -> dict[str, Any]:
            data_updates = kwargs.get("data_updates", {})
            self.hass.config_entries.async_update_entry(
                entry,
                data=kwargs.get("data", {**entry.data, **data_updates}),
                title=kwargs.get("title", entry.title),
                unique_id=kwargs.get("unique_id", entry.unique_id),
            )
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return {
                "type": "abort",
                "reason": kwargs.get("reason", "reconfigure_successful"),
            }

    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigFlow = ConfigFlow
    homeassistant_core = types.ModuleType("homeassistant.core")
    homeassistant_core.HomeAssistant = object
    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda hass: None
    selector = types.ModuleType("homeassistant.helpers.selector")
    selector.SelectOptionDict = lambda **kwargs: kwargs
    selector.SelectSelectorConfig = lambda **kwargs: kwargs
    selector.SelectSelector = lambda config: {"selector": "select", **config}

    voluptuous = types.ModuleType("voluptuous")

    class RequiredMarker:
        def __init__(self, key: str, default: Any = None) -> None:
            self.key = key
            self.default = default

        def __hash__(self) -> int:
            return hash((self.key, self.default))

        def __eq__(self, other: object) -> bool:
            return (
                isinstance(other, RequiredMarker)
                and other.key == self.key
                and other.default == self.default
            )

    class OptionalMarker(RequiredMarker):
        pass

    voluptuous.Required = RequiredMarker
    voluptuous.Optional = OptionalMarker
    voluptuous.In = lambda values: values
    voluptuous.Schema = lambda schema: schema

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
    sys.modules["homeassistant.config_entries"] = config_entries
    sys.modules["homeassistant.const"] = homeassistant_const
    sys.modules["homeassistant.core"] = homeassistant_core
    sys.modules.setdefault(
        "homeassistant.helpers", types.ModuleType("homeassistant.helpers")
    )
    oauth2 = types.ModuleType("homeassistant.helpers.config_entry_oauth2_flow")
    oauth2.AbstractOAuth2FlowHandler = ConfigFlow
    sys.modules["homeassistant.helpers.config_entry_oauth2_flow"] = oauth2
    sys.modules["homeassistant.helpers.aiohttp_client"] = aiohttp_client
    sys.modules["homeassistant.helpers.selector"] = selector
    sys.modules["voluptuous"] = voluptuous
    sys.modules.setdefault("paho", paho)
    sys.modules["paho.mqtt"] = paho_mqtt
    sys.modules["paho.mqtt.client"] = paho_mqtt_client

    package = types.ModuleType("custom_components.lepro_cloud")
    package.__path__ = [
        str(Path(__file__).resolve().parents[1] / "custom_components" / "lepro_cloud")
    ]
    sys.modules.setdefault("custom_components", types.ModuleType("custom_components"))
    sys.modules["custom_components.lepro_cloud"] = package

    config_flow_path = Path(package.__path__[0]) / "config_flow.py"
    spec = spec_from_file_location(
        "custom_components.lepro_cloud.config_flow", config_flow_path
    )
    assert spec and spec.loader
    module = module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_flow_error_distinguishes_response_failures() -> None:
    module = _load_config_flow_module()

    assert (
        module._flow_error(module.LeproAuthError("bad credentials")) == "invalid_auth"
    )
    assert (
        module._flow_error(module.LeproResponseError("Timestamp requires 10 digits"))
        == "invalid_response"
    )
    assert module._flow_error(module.LeproApiError("network down")) == "cannot_connect"


def test_invalid_credentials_return_form_error(monkeypatch: Any) -> None:
    module = _load_config_flow_module()
    flow = module.LeproCloudFlow()
    flow.hass = types.SimpleNamespace(data={})

    async def invalid(*_args: Any) -> str:
        raise module.LeproAuthError("Invalid credentials")

    monkeypatch.setattr(module, "_async_account_region", invalid)
    result = asyncio.run(
        flow.async_step_user(
            {"username": "audit@example.invalid", "password": "invalid"}
        )
    )
    assert result["errors"] == {"base": "invalid_auth"}


def test_log_api_error_includes_type_without_unstructured_messages(caplog: Any) -> None:
    module = _load_config_flow_module()

    caplog.set_level(
        logging.WARNING, logger="custom_components.lepro_cloud.config_flow"
    )
    module._log_api_error(module.LeproResponseError("Timestamp requires 10 digits"))

    assert "LeproResponseError" in caplog.text
    assert "Timestamp requires 10 digits" not in caplog.text
    assert "code=None" in caplog.text
    assert "stage=unknown" in caplog.text
    assert "username" not in caplog.text
    assert "password" not in caplog.text
    assert "token" not in caplog.text
    assert "secret" not in caplog.text


def test_login_input_matches_app_whitespace_trimming() -> None:
    """The Android login activity trims both credentials before submission."""
    assert "password = user_input[CONF_PASSWORD].strip()" in (
        Path(__file__)
        .resolve()
        .parents[1]
        .joinpath("custom_components", "lepro_cloud", "config_flow.py")
        .read_text(encoding="utf-8")
    )


def _entry(
    *,
    entry_id: str,
    username: str,
    password: str,
    region: str,
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        entry_id=entry_id,
        data={"username": username, "password": password, "region": region},
        title=f"Lepro Cloud ({username})",
        unique_id=f"{region}:{username.lower()}",
    )


class _ConfigEntries:
    def __init__(self, entries: list[Any], reconfigure_entry: Any) -> None:
        self.entries = entries
        self.reconfigure_entry = reconfigure_entry
        self.reloads: list[str] = []

    def async_entry_for_domain_unique_id(
        self, _domain: str, unique_id: str | None
    ) -> Any:
        return next(
            (entry for entry in self.entries if entry.unique_id == unique_id),
            None,
        )

    def async_update_entry(self, entry: Any, **kwargs: Any) -> bool:
        if "data" in kwargs:
            entry.data = kwargs["data"]
        if "title" in kwargs:
            entry.title = kwargs["title"]
        if "unique_id" in kwargs:
            entry.unique_id = kwargs["unique_id"]
        return True

    def async_schedule_reload(self, entry_id: str) -> None:
        self.reloads.append(entry_id)


def test_initial_schema_asks_for_credentials_only() -> None:
    module = _load_config_flow_module()

    fields = {field.key: field.default for field in module._credentials_schema()}
    assert fields == {"username": None, "password": None, "region_override": "auto"}


def test_reconfigure_schema_prefills_username_only() -> None:
    module = _load_config_flow_module()

    schema = module._credentials_schema(username="user@example.com")
    fields = {field.key: field.default for field in schema}
    assert fields == {
        "username": "user@example.com",
        "password": None,
        "region_override": "auto",
    }


def test_initial_setup_resolves_account_region_before_login(monkeypatch: Any) -> None:
    module = _load_config_flow_module()
    config_entries = _ConfigEntries([], reconfigure_entry=None)
    flow = module.LeproCloudFlow()
    flow.hass = types.SimpleNamespace(config_entries=config_entries, data={})

    async def account_region(hass: Any, username: str) -> str:
        assert hass is flow.hass
        assert username == "user@example.com"
        return "europe"

    class Api:
        def __init__(self, hass: Any, region: str) -> None:
            assert hass is flow.hass
            assert region == "europe"

        async def async_login(self, username: str, password: str) -> None:
            assert username == "user@example.com"
            assert password == "secret"

    monkeypatch.setattr(module, "_async_account_region", account_region)
    monkeypatch.setattr(module, "LeproApi", Api)

    result = asyncio.run(
        flow.async_step_user({"username": " user@example.com ", "password": " secret "})
    )

    assert result["type"] == "create_entry"
    assert result["data"] == {
        "username": "user@example.com",
        "password": "secret",
        "region": "europe",
    }


def test_reconfigure_form_prefills_username_only() -> None:
    module = _load_config_flow_module()
    entry = _entry(
        entry_id="one",
        username="user@example.com",
        password="secret",
        region="europe",
    )
    flow = module.LeproCloudFlow()
    flow.hass = types.SimpleNamespace(
        config_entries=_ConfigEntries([entry], reconfigure_entry=entry)
    )

    result = asyncio.run(flow.async_step_reconfigure())

    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"
    fields = {field.key: field.default for field in result["data_schema"]}
    assert fields == {
        "username": "user@example.com",
        "password": None,
        "region_override": "auto",
    }


def test_reconfigure_resolves_account_region_and_reloads_existing_entry(
    monkeypatch: Any,
) -> None:
    module = _load_config_flow_module()
    entry = _entry(
        entry_id="one",
        username="old@example.com",
        password="old-password",
        region="north_america",
    )
    config_entries = _ConfigEntries([entry], reconfigure_entry=entry)
    flow = module.LeproCloudFlow()
    flow.hass = types.SimpleNamespace(config_entries=config_entries, data={})

    async def account_region(hass: Any, username: str) -> str:
        assert hass is flow.hass
        assert username == "new@example.com"
        return "europe"

    class Api:
        def __init__(self, hass: Any, region: str) -> None:
            assert hass is flow.hass
            assert region == "europe"

        async def async_login(self, username: str, password: str) -> None:
            assert username == "new@example.com"
            assert password == "new-password"

    monkeypatch.setattr(module, "_async_account_region", account_region)
    monkeypatch.setattr(module, "LeproApi", Api)

    result = asyncio.run(
        flow.async_step_reconfigure(
            {
                "username": " new@example.com ",
                "password": " new-password ",
            }
        )
    )

    assert result == {"type": "abort", "reason": "reconfigure_successful"}
    assert entry.entry_id == "one"
    assert entry.title == "Lepro Cloud (new@example.com)"
    assert entry.unique_id == "europe:new@example.com"
    assert entry.data == {
        "username": "new@example.com",
        "password": "new-password",
        "region": "europe",
    }
    assert config_entries.reloads == ["one"]


def test_reconfigure_rejects_duplicate_other_entry_after_login(
    monkeypatch: Any,
) -> None:
    module = _load_config_flow_module()
    entry = _entry(
        entry_id="one",
        username="one@example.com",
        password="one-password",
        region="north_america",
    )
    duplicate = _entry(
        entry_id="two",
        username="two@example.com",
        password="two-password",
        region="europe",
    )
    flow = module.LeproCloudFlow()
    flow.hass = types.SimpleNamespace(
        config_entries=_ConfigEntries([entry, duplicate], reconfigure_entry=entry)
    )

    async def account_region(_hass: Any, username: str) -> str:
        assert username == "TWO@example.com"
        return "europe"

    class Api:
        def __init__(self, _hass: Any, region: str) -> None:
            assert region == "europe"

        async def async_login(self, _username: str, _password: str) -> None:
            pass

    monkeypatch.setattr(module, "_async_account_region", account_region)
    monkeypatch.setattr(module, "LeproApi", Api)

    result = asyncio.run(
        flow.async_step_reconfigure(
            {
                "username": " TWO@example.com ",
                "password": " new-password ",
            }
        )
    )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "already_configured"}
    assert entry.data["username"] == "one@example.com"


def test_reauth_updates_credentials_and_reloads_existing_entry(
    monkeypatch: Any,
) -> None:
    module = _load_config_flow_module()
    entry = _entry(
        entry_id="one",
        username="user@example.com",
        password="old-password",
        region="north_america",
    )
    config_entries = _ConfigEntries([entry], reconfigure_entry=None)
    config_entries.reauth_entry = entry
    flow = module.LeproCloudFlow()
    flow.hass = types.SimpleNamespace(config_entries=config_entries, data={})

    async def account_region(hass: Any, username: str) -> str:
        assert hass is flow.hass
        assert username == "user@example.com"
        return "europe"

    class Api:
        def __init__(self, hass: Any, region: str) -> None:
            assert hass is flow.hass
            assert region == "europe"

        async def async_login(self, username: str, password: str) -> None:
            assert username == "user@example.com"
            assert password == "new-password"

    monkeypatch.setattr(module, "_async_account_region", account_region)
    monkeypatch.setattr(module, "LeproApi", Api)

    result = asyncio.run(
        flow.async_step_reauth_confirm(
            {"username": " user@example.com ", "password": " new-password "}
        )
    )

    assert result == {"type": "abort", "reason": "reauth_successful"}
    assert entry.data == {
        "username": "user@example.com",
        "password": "new-password",
        "region": "europe",
    }
    assert entry.unique_id == "europe:user@example.com"
    assert config_entries.reloads == ["one"]


def test_reauth_starts_confirmation_with_stored_username() -> None:
    module = _load_config_flow_module()
    entry = _entry(
        entry_id="one",
        username="user@example.com",
        password="secret",
        region="europe",
    )
    config_entries = _ConfigEntries([entry], reconfigure_entry=None)
    config_entries.reauth_entry = entry
    flow = module.LeproCloudFlow()
    flow.hass = types.SimpleNamespace(config_entries=config_entries)

    result = asyncio.run(flow.async_step_reauth(entry.data))

    assert result["type"] == "form"
    assert result["step_id"] == "reauth_confirm"
    fields = {field.key: field.default for field in result["data_schema"]}
    assert fields == {
        "username": "user@example.com",
        "password": None,
        "region_override": "auto",
    }


def test_legacy_app_entry_can_switch_to_email_via_configure(monkeypatch: Any) -> None:
    module = _load_config_flow_module()
    entry = _entry(
        entry_id="one", username="unused", password="unused", region="europe"
    )
    entry.unique_id = "app:42"
    entry.data = {
        "auth_implementation": "lepro_cloud",
        "token": {"uid": "42"},
        "region": "europe",
    }
    entries = _ConfigEntries([entry], reconfigure_entry=entry)
    entries.reauth_entry = entry
    flow = module.LeproCloudFlow()
    flow.hass = types.SimpleNamespace(config_entries=entries, data={})
    api = types.SimpleNamespace(uid="42", region="europe", async_login=AsyncMock())
    monkeypatch.setattr(module, "LeproApi", lambda *_args: api)
    assert asyncio.run(flow.async_step_user())["step_id"] == "email"
    assert (
        asyncio.run(flow.async_step_reauth_confirm())["reason"] == "legacy_app_reauth"
    )
    assert asyncio.run(flow.async_step_reconfigure())["step_id"] == "reconfigure"
    result = asyncio.run(
        flow.async_step_reconfigure(
            {
                "username": "shared@example.com",
                "password": "test",
                "region_override": "europe",
            }
        )
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == "europe:shared@example.com"
    assert "auth_implementation" not in entry.data and "token" not in entry.data
    assert entries.reloads == ["one"]
