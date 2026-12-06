"""Pattern designer: a sidebar panel for building eaves-light patterns.

The panel is plain JavaScript in ``frontend/``. It holds no pattern grammar:
it asks these websocket commands to describe and build patterns, then plays
and saves them through the integration's own actions, which validate them
against the light as usual.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .device import is_light, product_series
from .patterns import (
    DEFAULT_SPEED,
    KIND_RGB,
    KIND_WHITE,
    MAX_SPEED,
    MIN_SPEED,
    MOTIONS,
    PatternError,
    build_pattern,
    describe_pattern,
    fit_runs,
    runs_from_text,
    speed_from_level,
    supports_custom_patterns,
)
from .scenes import effect_family, favourite_entries

_LOGGER = logging.getLogger(__name__)

PANEL_URL_PATH = "lepro-patterns"
PANEL_ELEMENT = "lepro-pattern-designer"
STATIC_URL = f"/{DOMAIN}_static"
MODULE_FILE = "pattern-designer.js"
FRONTEND_DIR = Path(__file__).parent / "frontend"
_DATA_KEY = f"{DOMAIN}_designer"
# An entry updates the panel as the last step of its own setup, before Home
# Assistant marks it loaded; an unloading entry is already excluded.
_USABLE_STATES = (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS)

_RUN = vol.Schema(
    {
        vol.Required("colour"): str,
        vol.Required("length"): vol.All(int, vol.Range(min=1, max=0xFFFF)),
    }
)


@callback
def async_setup_designer(hass: HomeAssistant) -> None:
    """Register the designer's websocket commands once."""
    websocket_api.async_register_command(hass, ws_lights)
    websocket_api.async_register_command(hass, ws_describe)
    websocket_api.async_register_command(hass, ws_build)
    websocket_api.async_register_command(hass, ws_generate)


async def async_update_panel(hass: HomeAssistant) -> None:
    """Show the panel while a loaded entry has an eaves light, else remove it."""
    if "frontend" not in hass.config.components or hass.http is None:
        return
    data: dict[str, Any] = hass.data.setdefault(_DATA_KEY, {})
    wanted = bool(_eaves_lights(hass))
    if wanted == data.get("panel", False):
        return
    from homeassistant.components import frontend, panel_custom

    if not wanted:
        frontend.async_remove_panel(hass, PANEL_URL_PATH)
        data["panel"] = False
        return
    if not data.get("static"):
        from homeassistant.components.http import StaticPathConfig

        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(FRONTEND_DIR), True)]
        )
        data["static"] = True
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name=PANEL_ELEMENT,
        sidebar_title="Lepro patterns",
        sidebar_icon="mdi:led-strip-variant",
        module_url=f"{STATIC_URL}/{MODULE_FILE}?v={_module_version()}",
        require_admin=True,
    )
    data["panel"] = True


def _module_version() -> str:
    """Change the module URL whenever the file changes, so browsers reload it."""
    try:
        return str(int((FRONTEND_DIR / MODULE_FILE).stat().st_mtime))
    except OSError:
        return "0"


def _eaves_lights(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Describe every eaves light of every loaded entry for the panel."""
    registry = er.async_get(hass)
    lights: list[dict[str, Any]] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        coordinator = getattr(entry, "runtime_data", None)
        if entry.state not in _USABLE_STATES or coordinator is None:
            continue
        store = getattr(coordinator, "custom_effects", None)
        for did, device in (getattr(coordinator, "devices", None) or {}).items():
            if not is_light(device) or not supports_custom_patterns(device):
                continue
            entity_id = registry.async_get_entity_id("light", DOMAIN, f"{DOMAIN}_{did}")
            if entity_id is None:
                continue
            state = hass.states.get(entity_id)
            attributes = state.attributes if state is not None else {}
            ee1 = product_series(device).startswith("EE1-")
            saved = store.effects(did) if store is not None else {}
            family = effect_family(device, getattr(coordinator, "effect_types", {}))
            favourites = favourite_entries(device, family)
            lights.append(
                {
                    "entity_id": entity_id,
                    "name": attributes.get("friendly_name") or entity_id,
                    "model": product_series(device) or None,
                    "led_count": attributes.get("led_count"),
                    # EE1 strips come in 15-LED sections.
                    "section": 15 if ee1 else None,
                    # EE1 accepts RGB patterns only.
                    "kinds": [KIND_RGB] if ee1 else [KIND_RGB, KIND_WHITE],
                    "effects": [
                        {
                            "name": name,
                            "brightness_pct": max(1, round(level / 10)),
                            "pattern": pattern,
                            "design": describe_pattern(pattern),
                        }
                        for name, (pattern, level) in saved.items()
                    ],
                    # Lepro app favourites, read-only: edits are saved as HA
                    # effects, since favourites cannot be written back.
                    "favourites": [
                        {
                            "name": name,
                            "brightness_pct": max(1, round(level / 10)),
                            "pattern": payload,
                            "design": describe_pattern(payload),
                        }
                        for name, (datapoint, payload, level) in favourites.items()
                        if datapoint == "d50"
                    ],
                }
            )
    return lights


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/designer/lights"})
@websocket_api.require_admin
@callback
def ws_lights(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Return the eaves lights, their saved effects and the motion choices."""
    connection.send_result(
        msg["id"],
        {
            "lights": _eaves_lights(hass),
            "motions": list(MOTIONS),
            "speed": {"min": MIN_SPEED, "max": MAX_SPEED, "default": DEFAULT_SPEED},
            "ai_tasks": _ai_tasks(hass),
        },
    )


def _ai_tasks(hass: HomeAssistant) -> list[dict[str, str]]:
    """List AI Task entities that can be asked for a design."""
    return [
        {"entity_id": state.entity_id, "name": state.name}
        for state in hass.states.async_all("ai_task")
        if state.state != "unavailable"
    ]


def _default_ai_task(hass: HomeAssistant) -> str | None:
    """Pick the AI Task entity to use when the panel names none.

    Home Assistant's own preferred entity is left to Home Assistant; without
    one, the first available AI Task entity is used, so a single AI service
    works without being set as the default.
    """
    preferences = hass.data.get("ai_task_preferences")
    if getattr(preferences, "gen_data_entity_id", None):
        return None
    tasks = _ai_tasks(hass)
    return tasks[0]["entity_id"] if tasks else None


# What each motion looks like, for the model choosing one.
_MOTION_GUIDE = {
    "steady": "still colours",
    "breathe": "the whole pattern fades in and out",
    "rightward": "the colours travel along the strip to the right",
    "leftward": "the colours travel along the strip to the left",
    "gradient": "the colours flow along the strip, blending into each other",
    "circle": "the colours rotate around the strip and wrap",
}


def _design_instructions(prompt: str, led_count: int) -> str:
    motions = "\n".join(f"- {name}: {text}" for name, text in _MOTION_GUIDE.items())
    return (
        "Design a pattern for an outdoor addressable LED strip.\n"
        f"The strip has exactly {led_count} LEDs, numbered from the left.\n\n"
        "Describe the colours as runs in strip order, each written COLOURxCOUNT"
        " where COLOUR is a 6-digit RGB hex code and COUNT is how many LEDs in a"
        " row show it, separated by commas, for example"
        " FF0000x5, FFFFFFx5, 00FF00x5. The counts must add up to"
        f" {led_count}. Write repeating patterns out in full. 000000 is off."
        " Warm white is FFA757, natural white FFCEA6, cool white FFF9FD.\n\n"
        f"Choose one motion:\n{motions}\n\n"
        "Choose a speed from 1 (slowest) to 10 (fastest); it is ignored for"
        " steady. Suggest a short name for the design.\n\n"
        f"The request: {prompt}"
    )


_DESIGN_STRUCTURE = {
    "runs": {
        "description": "Colour runs in strip order, like FF0000x5, FFFFFFx5",
        "required": True,
        "selector": {"text": {}},
    },
    "motion": {
        "description": "One of the motions offered",
        "required": True,
        "selector": {"select": {"options": list(MOTIONS)}},
    },
    "speed": {
        "description": "1 (slowest) to 10 (fastest)",
        "required": True,
        "selector": {"number": {"min": 1, "max": 10, "step": 1}},
    },
    "name": {
        "description": "A short name for the design",
        "required": True,
        "selector": {"text": {}},
    },
}


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/designer/generate",
        vol.Required("entity_id"): str,
        vol.Required("prompt"): vol.All(str, vol.Length(min=1, max=1000)),
        vol.Optional("ai_task"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_generate(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Ask an AI Task entity for a design that fits the light."""
    light = next(
        (item for item in _eaves_lights(hass) if item["entity_id"] == msg["entity_id"]),
        None,
    )
    if light is None or not light["led_count"]:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            "That light is not available or has not reported its LED count",
        )
        return
    led_count = int(light["led_count"])
    request: dict[str, Any] = {
        "task_name": "Lepro pattern design",
        "instructions": _design_instructions(msg["prompt"].strip(), led_count),
        "structure": _DESIGN_STRUCTURE,
    }
    if ai_task := msg.get("ai_task") or _default_ai_task(hass):
        request["entity_id"] = ai_task
    try:
        response = await hass.services.async_call(
            "ai_task", "generate_data", request, blocking=True, return_response=True
        )
    except HomeAssistantError as err:
        connection.send_error(
            msg["id"], websocket_api.ERR_HOME_ASSISTANT_ERROR, str(err)
        )
        return
    data = (response or {}).get("data")
    try:
        if not isinstance(data, dict):
            raise PatternError("The AI did not return a design")
        runs = runs_from_text(data.get("runs"))
        fitted = fit_runs(runs, led_count)
        motion = data.get("motion") if data.get("motion") in MOTIONS else "steady"
        speed = speed_from_level(data.get("speed"))
        # Build once so the design is checked exactly as a painted one is.
        build_pattern(fitted, motion=motion, speed=speed)
    except PatternError as err:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(err))
        return
    covered = sum(length for _, length in runs)
    connection.send_result(
        msg["id"],
        {
            "design": {
                "kind": KIND_RGB,
                "runs": [
                    {"colour": colour, "length": length} for colour, length in fitted
                ],
                "motion": motion,
                "speed": speed,
            },
            "name": str(data.get("name") or "").strip()[:60],
            "adjusted": covered != led_count,
            "covered": covered,
        },
    )


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/designer/describe", vol.Required("pattern"): str}
)
@websocket_api.require_admin
@callback
def ws_describe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Turn pasted pattern text into editable runs."""
    design = describe_pattern(msg["pattern"])
    if design is None:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            "Not a single-section eaves pattern the designer can edit",
        )
        return
    connection.send_result(msg["id"], design)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/designer/build",
        vol.Required("kind"): vol.In([KIND_RGB, KIND_WHITE]),
        vol.Required("runs"): vol.All([_RUN], vol.Length(min=1)),
        vol.Required("motion"): vol.In(list(MOTIONS)),
        vol.Required("speed"): int,
    }
)
@websocket_api.require_admin
@callback
def ws_build(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Build pattern text from the panel's runs."""
    try:
        pattern = build_pattern(
            [(run["colour"], run["length"]) for run in msg["runs"]],
            kind=msg["kind"],
            motion=msg["motion"],
            speed=msg["speed"],
        )
    except PatternError as err:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(err))
        return
    connection.send_result(msg["id"], {"pattern": pattern})
