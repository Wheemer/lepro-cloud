"""Native E1 eaves patterns: grammar, LED count, actions and saved effects.

The pattern samples are favourites saved by the Lepro app on an E1-60
(firmware 2.3.18) and returned by Lepro Cloud's scene list. Import stubs only;
no Home Assistant instance, vendor account or device.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from itertools import permutations
from typing import Any

import pytest
from test_platform_devices import (
    FakeCoordinator,
    FakeHass,
    ServiceValidationError,
    _load_module,
)

E1_60_SAMPLES = {
    "white_dots": (
        "N01:P40011ffff00ffffff00ffffff00ffffff00ffffff00ffffff00ffffff00ffffff00"
        "ffffffF210011000100010001000100010001000100010008000C000200080002000A"
        "000200050003U3V3000640000E1;"
    ),
    "dim_white": "N01:P40001ffffF210001003CU3V3000640000E1;",
    "bright_white": "N01:P10001FFFFFFF210001003CU3V3000640000E1;",
    "red_steady": "N01:P10001FF0000F210001003CU3V3000640000E1;",
    "red_breathe": "N01:P10001FF0000F210001003CU3V3000640000E4007E0000007E1664;",
    "red_leftward": "N01:P10001FF0000F210001003CU3V300164007EE1;",
    "red_leftward_74": "N01:P10001FF0000F210001003CU3V300164004AE1;",
    "red_off_blue": ("N01:P10003FF00000000002800FFF210003000A0028000AU3V3000640000E1;"),
    "one_red": "N01:P10002FF0000000000F2100020001003BU3V3000640000E1;",
    "rgb_then_off": (
        "N01:P10004FF000000FF1C1200FF000000F2100040001000100010039U3V3000640000E1;"
    ),
    "warm_white": "N01:P40001ff56F210001003CU3V3000640000E1;",
    "red_gradient": "N01:P10001FF0000F210001003CU3V3100640000E3007EC2O6007E;",
    "red_rightward": "N01:P10001FF0000F210001003CU3V300264007EE1;",
    "red_circle": "N01:P10001FF0000F210001003CU3V3100640000E1C2O6007E;",
    "red_leftward_slowest": "N01:P10001FF0000F210001003CU3V3001641000E1;",
    "red_leftward_fastest": "N01:P10001FF0000F210001003CU3V3001640040E1;",
    "rgb_leftward": (
        "N01:P10004FF00001900FF00FF00000000F2100040001000100010039U3V3001640040E1;"
    ),
}

E1 = {"type": 1, "series": "E1-60", "_color_picker": "diyEaves"}


@pytest.mark.parametrize("name", sorted(E1_60_SAMPLES))
def test_every_app_saved_pattern_parses_and_rebuilds_byte_for_byte(name: str) -> None:
    patterns = _load_module("patterns")
    value = E1_60_SAMPLES[name]

    parsed = patterns.parse_pattern(value)

    assert parsed.led_count == 60
    rebuilt = patterns.build_pattern(
        list(zip(parsed.colours, parsed.lengths)),
        kind=parsed.kind,
        motion=parsed.motion,
        speed=parsed.speed or patterns.DEFAULT_SPEED,
    )
    assert rebuilt == value


def test_parsed_motion_and_speed_follow_the_app_modes() -> None:
    patterns = _load_module("patterns")
    expected = {
        "red_steady": ("steady", None),
        "red_breathe": ("breathe", 0x7E),
        "red_leftward_74": ("leftward", 0x4A),
        "red_rightward": ("rightward", 0x7E),
        "red_gradient": ("gradient", 0x7E),
        "red_circle": ("circle", 0x7E),
        "red_leftward_slowest": ("leftward", 0x1000),
        "red_leftward_fastest": ("leftward", 0x40),
    }
    for name, (motion, speed) in expected.items():
        parsed = patterns.parse_pattern(E1_60_SAMPLES[name])
        assert (parsed.motion, parsed.speed) == (motion, speed), name
    white = patterns.parse_pattern(E1_60_SAMPLES["warm_white"])
    assert white.kind == "white" and white.colours == ("ff56",)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "T01:M05P5000100FF0000B6L0010R0000S0000T0000;",
        # Colour count says 2, one colour supplied.
        "N01:P10002FF0000F210002001E001EU3V3000640000E1;",
        # Length count differs from colour count.
        "N01:P10001FF0000F210002001E001EU3V3000640000E1;",
        # Zero-length run.
        "N01:P10001FF0000F2100010000U3V3000640000E1;",
        # Unknown motion.
        "N01:P10001FF0000F210001003CU3V3999E1;",
        # Speed faster than the app allows.
        "N01:P10001FF0000F210001003CU3V3001640001E1;",
        # Breathe with two different speeds.
        "N01:P10001FF0000F210001003CU3V3000640000E4007E0000004A1664;",
        # Missing terminator.
        "N01:P10001FF0000F210001003CU3V3000640000E1",
    ],
)
def test_unsafe_patterns_are_rejected(value: Any) -> None:
    patterns = _load_module("patterns")
    with pytest.raises(patterns.PatternError):
        patterns.parse_pattern(value)


def test_describe_pattern_gives_the_designer_runs_that_rebuild_the_pattern() -> None:
    patterns = _load_module("patterns")
    design = patterns.describe_pattern(E1_60_SAMPLES["red_off_blue"])
    assert design == {
        "kind": "rgb",
        "runs": [
            {"colour": "FF0000", "length": 10},
            {"colour": "000000", "length": 40},
            {"colour": "2800FF", "length": 10},
        ],
        "motion": "steady",
        "speed": patterns.DEFAULT_SPEED,
    }
    for name, sample in E1_60_SAMPLES.items():
        design = patterns.describe_pattern(sample)
        rebuilt = patterns.build_pattern(
            [(run["colour"], run["length"]) for run in design["runs"]],
            kind=design["kind"],
            motion=design["motion"],
            speed=design["speed"],
        )
        assert patterns.parse_pattern(rebuilt).colours == tuple(
            run["colour"] for run in design["runs"]
        ), name
        assert patterns.describe_pattern(rebuilt) == design, name


def test_describe_pattern_declines_what_the_designer_cannot_edit() -> None:
    patterns = _load_module("patterns")
    ee1 = patterns.build_ee1_pattern([("FF0000", 15)], [("00FF00", 15)])
    for value in (ee1, "N01:nonsense;", None, 42):
        assert patterns.describe_pattern(value) is None


def test_runs_from_text_reads_what_an_ai_writes() -> None:
    patterns = _load_module("patterns")
    assert patterns.runs_from_text("FF0000x5, #ffd700 X 3,00ff00×2 and 000000*0") == [
        ("FF0000", 5),
        ("FFD700", 3),
        ("00FF00", 2),
    ]
    for value in ("red, gold, green", "", None, 12):
        with pytest.raises(patterns.PatternError):
            patterns.runs_from_text(value)


def test_fit_runs_stretches_or_shrinks_to_the_strip() -> None:
    patterns = _load_module("patterns")
    exact = [("FF0000", 30), ("00FF00", 30)]
    assert patterns.fit_runs(exact, 60) == exact
    assert patterns.fit_runs([("FF0000", 5), ("00FF00", 5)], 60) == [
        ("FF0000", 30),
        ("00FF00", 30),
    ]
    shrunk = patterns.fit_runs([("FF0000", 100), ("00FF00", 1), ("0000FF", 99)], 10)
    assert sum(n for _, n in shrunk) == 10
    assert all(n >= 1 for _, n in shrunk)
    assert [c for c, _ in shrunk] == ["FF0000", "00FF00", "0000FF"]
    # More runs than LEDs: the strip shows the first ones, one LED each.
    many = [(f"{i:06X}", 1) for i in range(70)]
    assert patterns.fit_runs(many, 60) == many[:60]
    for led_count in (1, 7, 15, 59, 61, 300):
        fitted = patterns.fit_runs(
            [("FF0000", 3), ("FFFFFF", 7), ("00FF00", 11)], led_count
        )
        assert sum(n for _, n in fitted) == led_count
    with pytest.raises(patterns.PatternError):
        patterns.fit_runs(exact, 0)


def test_speed_from_level_spans_the_designer_range() -> None:
    patterns = _load_module("patterns")
    assert patterns.speed_from_level(1) == patterns.MAX_SPEED
    assert patterns.speed_from_level(10) == patterns.MIN_SPEED
    levels = [patterns.speed_from_level(level) for level in range(1, 11)]
    assert levels == sorted(levels, reverse=True)
    assert patterns.speed_from_level("7") == patterns.speed_from_level(7)
    assert patterns.speed_from_level(0) == patterns.MAX_SPEED
    assert patterns.speed_from_level(99) == patterns.MIN_SPEED
    for bad in (None, "fast", float("nan")):
        assert patterns.speed_from_level(bad) == patterns.DEFAULT_SPEED


def test_build_pattern_rejects_bad_input() -> None:
    patterns = _load_module("patterns")
    for kwargs in (
        {"runs": []},
        {"runs": [("FF00", 60)]},
        {"runs": [("FF0000", 0)]},
        {"runs": [("FF0000", 60)], "motion": "sideways"},
        {"runs": [("FF0000", 60)], "speed": 0x20},
        {"runs": [("FF0000", 60)], "kind": "rainbow"},
    ):
        runs = kwargs.pop("runs")
        with pytest.raises(patterns.PatternError):
            patterns.build_pattern(runs, **kwargs)


def test_validate_requires_the_lights_exact_led_count() -> None:
    patterns = _load_module("patterns")
    value = E1_60_SAMPLES["red_steady"]
    assert patterns.validate_pattern(value, 60).led_count == 60
    with pytest.raises(patterns.PatternError, match="has 30"):
        patterns.validate_pattern(value, 30)
    with pytest.raises(patterns.PatternError, match="LED count"):
        patterns.validate_pattern(value, None)


class FakeCustomEffects:
    def __init__(self) -> None:
        self.saved: dict[str, dict[str, tuple[str, int]]] = {}
        self.listeners: list[Any] = []

    def listen(self, listener: Any) -> Any:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def _notify(self, did: str) -> None:
        for listener in list(self.listeners):
            listener(did)

    def effects(self, did: str) -> dict[str, tuple[str, int]]:
        return dict(self.saved.get(did, {}))

    async def async_set(
        self, did: str, name: str, pattern: str, brightness: int
    ) -> None:
        self.saved.setdefault(did, {})[name] = (pattern, brightness)
        self._notify(did)

    async def async_remove(self, did: str, name: str) -> bool:
        removed = self.saved.get(did, {}).pop(name, None) is not None
        if removed:
            self._notify(did)
        return removed


def _e1_light(
    state: dict[str, Any] | None = None, device: dict[str, Any] | None = None
) -> tuple[Any, Any]:
    light = _load_module("light")
    coordinator = FakeCoordinator()
    coordinator.custom_effects = FakeCustomEffects()
    coordinator.states["light-1"] = {"online": 1, "d1": 1, "d2": 2, "d53": 60}
    coordinator.states["light-1"].update(state or {})
    entity = light.LeproCloudLight(coordinator, "light-1", dict(device or E1))
    entity.hass = FakeHass()
    asyncio.run(entity.async_added_to_hass())
    return entity, coordinator


def test_e1_exposes_the_reported_led_count() -> None:
    entity, _ = _e1_light()
    assert entity.extra_state_attributes == {"led_count": 60, "custom_effects": []}


def test_led_count_falls_back_to_the_running_pattern_then_unknown() -> None:
    entity, coordinator = _e1_light({"d53": 0, "d50": E1_60_SAMPLES["red_off_blue"]})
    assert entity.extra_state_attributes["led_count"] == 60
    coordinator.states["light-1"].pop("d50")
    assert entity.extra_state_attributes["led_count"] is None


def test_non_e1_lights_do_not_offer_custom_patterns() -> None:
    entity, coordinator = _e1_light(
        device={"type": 1, "series": "S1-5", "_color_picker": "diy"}
    )
    assert entity.extra_state_attributes is None
    with pytest.raises(ServiceValidationError, match="only available for E1 or EE1"):
        asyncio.run(entity.async_play_pattern(E1_60_SAMPLES["red_steady"]))
    assert coordinator.commands == []


def test_play_pattern_sends_the_native_scene_command() -> None:
    entity, coordinator = _e1_light()
    pattern = E1_60_SAMPLES["rgb_leftward"]

    asyncio.run(entity.async_play_pattern(f"  {pattern} ", brightness_pct=40))

    assert coordinator.commands == [
        ("light-1", {"d1": 1, "d2": 2, "d50": pattern, "d52": 400})
    ]


def test_play_pattern_keeps_current_brightness_and_respects_the_floor() -> None:
    entity, coordinator = _e1_light({"d52": 500})
    asyncio.run(entity.async_play_pattern(E1_60_SAMPLES["red_steady"]))
    assert coordinator.commands[-1][1]["d52"] == 502  # 128/255 of 1000, rounded
    asyncio.run(
        entity.async_play_pattern(E1_60_SAMPLES["red_steady"], brightness_pct=1)
    )
    assert coordinator.commands[-1][1]["d52"] == 100  # app minimum for effects


def test_play_pattern_refuses_a_pattern_for_a_different_length() -> None:
    entity, coordinator = _e1_light({"d53": 30})
    with pytest.raises(
        ServiceValidationError, match="covers 60 LEDs but the light has 30"
    ):
        asyncio.run(entity.async_play_pattern(E1_60_SAMPLES["red_steady"]))
    assert coordinator.commands == []


def test_saved_effect_rechecks_led_count_before_playback() -> None:
    entity, coordinator = _e1_light()
    asyncio.run(entity.async_save_effect("Roof", E1_60_SAMPLES["red_steady"]))
    coordinator.states["light-1"]["d53"] = 30

    with pytest.raises(
        ServiceValidationError, match="covers 60 LEDs but the light has 30"
    ):
        asyncio.run(entity.async_turn_on(effect="Roof (HA)"))

    assert coordinator.commands == []


def test_saved_effect_joins_the_effect_list_marked_ha_and_plays() -> None:
    entity, coordinator = _e1_light()
    pattern = E1_60_SAMPLES["red_off_blue"]

    asyncio.run(entity.async_save_effect("Ends", pattern, brightness_pct=70))

    assert entity.effect_list == ["Ends (HA)"]
    assert entity.extra_state_attributes["custom_effects"] == ["Ends (HA)"]
    assert entity.write_count == 1
    asyncio.run(entity.async_turn_on(effect="Ends (HA)"))
    assert coordinator.commands[-1] == (
        "light-1",
        {"d1": 1, "d2": 2, "d50": pattern, "d52": 700},
    )
    coordinator.states["light-1"]["d50"] = pattern
    assert entity.effect == "Ends (HA)"


def test_saving_with_the_marker_does_not_double_it() -> None:
    entity, coordinator = _e1_light()
    asyncio.run(entity.async_save_effect("Ends (HA)", E1_60_SAMPLES["red_off_blue"]))
    assert list(coordinator.custom_effects.saved["light-1"]) == ["Ends"]
    assert entity.effect_list == ["Ends (HA)"]


def _with_cloud_favourite(name: str) -> tuple[Any, Any]:
    cloud = {
        **E1,
        "scenes": [
            {
                "groupName": name,
                "striplight": {"dp": "d50", "res": E1_60_SAMPLES["dim_white"]},
            }
        ],
    }
    entity, coordinator = _e1_light(device=cloud)
    coordinator.effect_types = {"E1-60": "striplight"}
    return entity, coordinator


def test_a_saved_effect_can_share_a_favourites_name() -> None:
    entity, _ = _with_cloud_favourite("Dim White")
    asyncio.run(entity.async_save_effect("Dim White", E1_60_SAMPLES["red_steady"]))
    assert entity.effect_list == ["Dim White", "Dim White (HA)"]


def test_a_favourite_already_using_the_marked_name_is_not_shadowed() -> None:
    entity, coordinator = _with_cloud_favourite("Red (HA)")
    with pytest.raises(ServiceValidationError, match=r"already called 'Red \(HA\)'"):
        asyncio.run(entity.async_save_effect("Red", E1_60_SAMPLES["red_steady"]))
    assert coordinator.custom_effects.saved == {}


def test_delete_effect_accepts_either_name_and_removes_only_saved_patterns() -> None:
    entity, _ = _e1_light()
    asyncio.run(entity.async_save_effect("Ends", E1_60_SAMPLES["red_off_blue"]))
    asyncio.run(entity.async_save_effect("Middle", E1_60_SAMPLES["red_steady"]))
    asyncio.run(entity.async_delete_effect("Ends"))
    asyncio.run(entity.async_delete_effect("Middle (HA)"))
    assert entity.effect_list is None
    with pytest.raises(ServiceValidationError, match="No custom effect"):
        asyncio.run(entity.async_delete_effect("Ends"))


def test_invalid_pattern_is_not_saved() -> None:
    entity, coordinator = _e1_light()
    with pytest.raises(ServiceValidationError):
        asyncio.run(entity.async_save_effect("Bad", "N01:nonsense;"))
    with pytest.raises(ServiceValidationError, match="must not be empty"):
        asyncio.run(entity.async_save_effect("  ", E1_60_SAMPLES["red_steady"]))
    assert coordinator.custom_effects.saved == {}


def _load_custom_effects(stored: Any) -> tuple[Any, dict[str, Any]]:
    disk: dict[str, Any] = {"data": stored}

    class Store:
        def __init__(self, _hass: Any, version: int, key: str) -> None:
            disk["version"], disk["key"] = version, key

        async def async_load(self) -> Any:
            return disk["data"]

        async def async_save(self, data: Any) -> None:
            disk["data"] = data

        async def async_remove(self) -> None:
            disk["data"] = None

    storage = types.ModuleType("homeassistant.helpers.storage")
    storage.Store = Store
    sys.modules["homeassistant.helpers.storage"] = storage
    module = _load_module("custom_effects")
    return module.CustomEffects(object(), "entry-1"), disk


def test_custom_effects_persist_per_entry_and_skip_malformed_records() -> None:
    effects, disk = _load_custom_effects(
        {
            "devices": {
                "light-1": {
                    "Good": {"pattern": E1_60_SAMPLES["red_steady"], "brightness": 500},
                    "No pattern": {"brightness": 500},
                    "Bool level": {"pattern": "x", "brightness": True},
                },
                "light-2": "not a dict",
            }
        }
    )
    asyncio.run(effects.async_load())

    assert disk["key"] == "lepro_cloud.custom_effects.entry-1"
    assert effects.effects("light-1") == {"Good": (E1_60_SAMPLES["red_steady"], 500)}
    assert effects.effects("light-2") == {}

    asyncio.run(
        effects.async_set("light-2", "Ends", E1_60_SAMPLES["red_off_blue"], 700)
    )
    assert disk["data"]["devices"]["light-2"] == {
        "Ends": {"pattern": E1_60_SAMPLES["red_off_blue"], "brightness": 700}
    }
    assert asyncio.run(effects.async_remove("light-2", "Ends")) is True
    assert "light-2" not in disk["data"]["devices"]
    assert asyncio.run(effects.async_remove("light-2", "Ends")) is False

    asyncio.run(effects.async_remove_store())
    assert disk["data"] is None


def test_custom_effects_notify_listeners_and_track_the_chosen_effect() -> None:
    effects, _disk = _load_custom_effects(None)
    asyncio.run(effects.async_load())
    heard: list[str] = []
    stop = effects.listen(heard.append)

    asyncio.run(effects.async_set("light-1", "Ends", E1_60_SAMPLES["red_steady"], 500))
    asyncio.run(effects.async_set("light-1", "Mid", E1_60_SAMPLES["one_red"], 500))
    assert heard == ["light-1", "light-1"]

    assert effects.selected("light-1") is None
    assert effects.select("light-1", "Missing") is False
    assert effects.select("light-1", "Ends") is True
    assert effects.selected("light-1") == "Ends"
    assert heard[-1] == "light-1" and len(heard) == 3

    assert asyncio.run(effects.async_remove("light-1", "Mid")) is True
    assert effects.selected("light-1") == "Ends"
    assert asyncio.run(effects.async_remove("light-1", "Ends")) is True
    assert effects.selected("light-1") is None

    stop()
    asyncio.run(effects.async_set("light-1", "Ends", E1_60_SAMPLES["red_steady"], 500))
    assert len(heard) == 5


E1_DEVICES = {
    "eaves": {"did": "eaves", **E1},
    "bulb": {"did": "bulb", "type": 1, "series": "B1"},
    "plug": {"did": "plug", "type": 2, "series": "P1"},
}


def _effect_controls(series: str = "E1-60") -> tuple[Any, Any, Any, Any, Any]:
    effects, _disk = _load_custom_effects(None)
    asyncio.run(effects.async_load())
    coordinator = FakeCoordinator()
    coordinator.devices = {
        **E1_DEVICES,
        "eaves": {
            **E1_DEVICES["eaves"],
            "series": series,
            "_color_picker": "diy2" if series.startswith("S1-") else "diyEaves",
        },
    }
    coordinator.custom_effects = effects
    entry = types.SimpleNamespace(runtime_data=coordinator)
    added: dict[str, list[Any]] = {}
    for platform in ("select", "button"):
        module = _load_module(platform)
        asyncio.run(
            module.async_setup_entry(
                None,
                entry,
                lambda items, key=platform: added.setdefault(key, []).extend(items),
            )
        )
    (picker,) = added["select"]
    delete = next(
        entity
        for entity in added["button"]
        if entity._attr_name == "Delete saved effect"
    )
    play = next(
        entity for entity in added["button"] if entity._attr_name == "Play saved effect"
    )
    play.hass = FakeHass()
    asyncio.run(picker.async_added_to_hass())
    return effects, coordinator, picker, delete, play


def test_compatible_lights_get_the_saved_effect_controls() -> None:
    _effects, _coordinator, picker, delete, play = _effect_controls()

    assert picker.device_id == delete.device_id == play.device_id == "eaves"
    assert picker._attr_unique_id == "lepro_cloud_eaves_saved_effect"
    assert delete._attr_unique_id == "lepro_cloud_eaves_delete_saved_effect"
    assert play._attr_unique_id == "lepro_cloud_eaves_play_saved_effect"
    assert picker._attr_entity_category == "config"
    assert delete._attr_entity_category == "config"
    assert play._attr_entity_category == "config"


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_s1_captures_replays_and_deletes_a_home_assistant_effect(series):
    store, coordinator, picker, delete, _play = _effect_controls(series)
    light = _load_module("light")
    pattern = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    coordinator.states["eaves"] = {
        "online": 1,
        "d1": 1,
        "d2": 2,
        "d50": pattern,
        "d52": 537,
    }
    coordinator.capture_reports["eaves"] = (pattern, 537)
    entity = light.LeproCloudLight(coordinator, "eaves", coordinator.devices["eaves"])
    entity.hass = FakeHass()
    asyncio.run(entity.async_added_to_hass())
    asyncio.run(entity.async_save_current_effect("Evening"))
    assert coordinator.commands == []
    assert store.effects("eaves") == {"Evening": (pattern, 537)}
    assert entity.effect_list == ["Evening (HA)"]
    assert picker.options == ["Evening (HA)"]
    asyncio.run(entity.async_turn_on(effect="Evening (HA)"))
    assert coordinator.commands[-1] == (
        "eaves",
        {"d1": 1, "d2": 2, "d50": pattern, "d52": 537},
    )
    asyncio.run(picker.async_select_option("Evening (HA)"))
    asyncio.run(delete.async_press())
    assert entity.effect_list is None
    assert len(coordinator.commands) == 1


@pytest.mark.parametrize(
    "state",
    [
        {"d50": "N01:partial", "d52": 400},
        {"d50": "N01:P1000500AA00Y4540064101;"},
        {"d2": 1, "d50": "N01:P1000500AA00Y4540064101;", "d52": 400},
    ],
)
def test_s1_capture_requires_a_complete_active_effect(state):
    entity, coordinator = _e1_light(state, {"type": 1, "series": "S1-5"})
    with pytest.raises(ServiceValidationError):
        asyncio.run(entity.async_save_current_effect("Evening"))
    assert coordinator.custom_effects.effects("light-1") == {}
    assert coordinator.commands == []


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize(
    ("had_previous_effect", "reply_kind"),
    [
        (False, "split"),
        (True, "full"),
        (True, "reverse"),
        (True, "unrelated"),
        (True, "unidentified"),
    ],
)
def test_s1_refreshes_capture_without_reusing_stale_brightness(
    series, had_previous_effect, reply_kind, monkeypatch
):
    light = _load_module("light")
    client = _load_module("client")
    coordinator = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    did = "123"
    device = {"type": 1, "series": series}
    coordinator.devices[did] = device
    coordinator.connected = True
    coordinator.custom_effects = FakeCustomEffects()
    previous = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    current = previous.replace("FF0000", "EE0000", 1)
    initial = {"online": 1, "d1": 1, "d2": 2, "d50": previous}
    if had_previous_effect:
        initial["d52"] = 537
    coordinator._apply_report(did, initial)
    coordinator._apply_report(did, {"d50": current})
    queries = []

    def publish(topic, payload, *, qos):
        data = json.loads(payload)
        queries.append((topic, data["d"], qos))
        identifier = next(iter(coordinator._capture_queries))[1]
        loop = asyncio.get_running_loop()

        def reply(fields, query_id):
            message = types.SimpleNamespace(
                topic=f"le/{did}/prp/getr",
                payload=json.dumps({"id": query_id, "d": fields}).encode(),
            )
            coordinator._on_message(coordinator.client, None, message)

        # An older query's brightness arrives before the reply to Save.
        if len(queries) == 1:
            loop.call_soon(reply, {"d52": 537}, identifier + 1)
        if reply_kind == "full":
            loop.call_soon(reply, {"d50": current, "d52": 643}, None)
        elif reply_kind == "reverse":
            loop.call_soon(reply, {"d52": 643}, None)
            loop.call_soon(reply, {"d50": current}, None)
        else:
            loop.call_soon(reply, {"d50": current}, None)
            reply_id = {
                "unrelated": identifier + 1,
                "unidentified": identifier + 1,
            }.get(reply_kind)
            loop.call_soon(reply, {"d52": 643}, reply_id)

    coordinator.client = types.SimpleNamespace(publish=publish)
    monkeypatch.setattr(light, "CAPTURE_REFRESH_TIMEOUT", 0.1)
    entity = light.LeproCloudLight(coordinator, did, device)

    async def save():
        coordinator.hass = types.SimpleNamespace(loop=asyncio.get_running_loop())
        await entity.async_save_current_effect("Evening")

    if reply_kind in {"full", "split", "reverse"}:
        asyncio.run(save())
        assert coordinator.custom_effects.effects(did) == {"Evening": (current, 643)}
    else:
        with pytest.raises(ServiceValidationError, match="complete effect"):
            asyncio.run(save())
        assert coordinator.custom_effects.effects(did) == {}
    assert 1 <= len(queries) <= 3
    assert all(
        query
        == (
            f"le/{did}/prp/dsr/app/get",
            ["d1", "d2", "d3", "d4", "d5", "d50", "d52", "d53"],
            0,
        )
        for query in queries
    )
    assert not coordinator.listeners
    assert not coordinator._capture_queries


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize("status_fails", [False, True])
@pytest.mark.parametrize(
    "response", ["complete", "split", "reverse", "missing_brightness", "unconfirmed"]
)
def test_s1_targeted_capture_pair_without_cached_brightness(
    series, status_fails, response, monkeypatch
):
    client = _load_module("client")
    light = _load_module("light")
    co = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.connected = True
    co.devices = {"123": {"type": 1, "series": series}}
    co.custom_effects = FakeCustomEffects()
    pattern = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    co.states["123"] = {"online": 1, "d1": 1, "d2": 2, "d50": pattern, "d52": 537}
    co._fresh.add("123")
    published = []

    def publish(topic, payload, *, qos):
        data = json.loads(payload)
        published.append((topic, data, qos))
        if topic == "le/123/prp/get":
            return types.SimpleNamespace(rc=1 if status_fails else 0)

        def reply(fields):
            co._on_message(
                co.client,
                None,
                types.SimpleNamespace(
                    topic="le/123/prp/dsr/app/getr",
                    payload=json.dumps({"d": fields}).encode(),
                ),
            )

        loop = asyncio.get_running_loop()
        if (
            response == "unconfirmed"
            and sum(topic.endswith("dsr/app/get") for topic, _, _ in published) > 1
        ):
            return types.SimpleNamespace(rc=0)
        if response == "complete":
            loop.call_soon(reply, {"d50": pattern, "d52": 643})
        else:
            if response == "reverse":
                loop.call_soon(reply, {"d52": 643})
            loop.call_soon(reply, {"d50": pattern})
            if response in {"split", "unconfirmed"}:
                loop.call_soon(reply, {"d52": 643})
        # The targeted pair may arrive before the current work mode.
        loop.call_soon(reply, {"d2": 2})
        return types.SimpleNamespace(rc=0)

    co.client = types.SimpleNamespace(publish=publish)
    monkeypatch.setattr(light, "CAPTURE_REFRESH_TIMEOUT", 0.02)
    entity = light.LeproCloudLight(co, "123", co.devices["123"])

    async def save():
        co.hass = types.SimpleNamespace(loop=asyncio.get_running_loop())
        await entity.async_save_current_effect("Evening")

    if response in {"complete", "split", "reverse"}:
        asyncio.run(save())
        assert co.custom_effects.effects("123") == {"Evening": (pattern, 643)}
    else:
        with pytest.raises(ServiceValidationError, match="complete effect"):
            asyncio.run(save())
        assert co.custom_effects.effects("123") == {}
    assert (
        "le/123/prp/dsr/app/get",
        {"d": ["d1", "d2", "d3", "d4", "d5", "d50", "d52", "d53"]},
        0,
    ) in published
    assert all(topic.endswith("/get") for topic, _, _ in published)
    assert not co.listeners
    assert not co._capture_queries
    assert not co._capture_untagged


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize("order", list(permutations(range(4))))
def test_s1_capture_preserves_correlated_split_reports_before_power_and_mode(
    series, order
):
    client = _load_module("client")
    light = _load_module("light")
    co = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.connected = True
    did = "123"
    device = {"type": 1, "series": series}
    co.devices[did] = device
    co.custom_effects = FakeCustomEffects()
    co._capture_queries[did, 7] = {}
    pattern = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    reports = [
        {"online": 1, "d1": 1},
        {"d2": 2},
        {"d50": pattern},
        {"d52": 643},
    ]
    for index in order:
        co._apply_report(did, reports[index], 7)
    entity = light.LeproCloudLight(co, did, device)
    asyncio.run(entity.async_save_current_effect("Evening"))
    assert co.custom_effects.effects(did) == {"Evening": (pattern, 643)}


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_s1_capture_keeps_untagged_complete_pair_until_power_and_mode_arrive(
    series, order
):
    client = _load_module("client")
    light = _load_module("light")
    co = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.connected = True
    did = "123"
    device = {"type": 1, "series": series}
    co.devices[did] = device
    co.custom_effects = FakeCustomEffects()
    # A previously known white mode must not discard a new coherent pair.
    co.states[did] = {"d2": 0}
    pattern = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    reports = [
        {"online": 1, "d1": 1},
        {"d2": 2},
        {"d50": pattern, "d52": 643},
    ]
    for index in order:
        co._apply_report(did, reports[index])
    entity = light.LeproCloudLight(co, did, device)
    asyncio.run(entity.async_save_current_effect("Evening"))
    assert co.custom_effects.effects(did) == {"Evening": (pattern, 643)}
    co._apply_report(did, {"d2": 0})
    co._apply_report(did, {"d2": 2})
    assert light._current_capture(co, did) is None


def test_s1_device_page_name_and_button_capture_only_the_target():
    store, _ = _load_custom_effects(None)
    asyncio.run(store.async_load())
    coordinator = FakeCoordinator()
    coordinator.custom_effects = store
    coordinator.devices = {
        "one": {"type": 1, "series": "S1-5"},
        "two": {"type": 1, "series": "S1-30"},
        "bulb": {"type": 1, "series": "B1"},
    }
    pattern = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    coordinator.states["two"] = {
        "online": 1,
        "d1": 1,
        "d2": 2,
        "d50": pattern,
        "d52": 537,
    }
    coordinator.capture_reports["two"] = (pattern, 537)
    entry = types.SimpleNamespace(runtime_data=coordinator)
    names, buttons = [], []
    asyncio.run(_load_module("text").async_setup_entry(None, entry, names.extend))
    asyncio.run(_load_module("button").async_setup_entry(None, entry, buttons.extend))
    first, second = names
    capture = next(
        button
        for button in buttons
        if button._attr_name == "Save current effect" and button.device_id == "two"
    )
    assert [entity.device_id for entity in names] == ["one", "two"]
    assert first._attr_entity_category == capture._attr_entity_category == "config"
    assert second._attr_device_info == capture._attr_device_info
    with pytest.raises(ServiceValidationError, match="name must not be empty"):
        asyncio.run(capture.async_press())
    asyncio.run(first.async_set_value("Other strip"))
    asyncio.run(second.async_set_value("Evening"))
    assert first.native_value == "Other strip"
    assert second.native_value == "Evening"
    asyncio.run(capture.async_press())
    assert store.effects("one") == {}
    assert store.effects("two") == {"Evening": (pattern, 537)}
    assert coordinator.commands == []


def test_saved_effect_controls_keep_stable_ids_and_join_the_lights_device() -> None:
    _effects, coordinator, picker, delete, play = _effect_controls()
    light = _load_module("light").LeproCloudLight(
        coordinator, "eaves", dict(E1_DEVICES["eaves"])
    )

    # Changing these would orphan the entities users already have.
    assert picker._attr_unique_id == "lepro_cloud_eaves_saved_effect"
    assert delete._attr_unique_id == "lepro_cloud_eaves_delete_saved_effect"
    assert play._attr_unique_id == "lepro_cloud_eaves_play_saved_effect"
    ids = {
        light._attr_unique_id,
        picker._attr_unique_id,
        delete._attr_unique_id,
        play._attr_unique_id,
    }
    assert len(ids) == 4
    assert (picker._attr_name, picker._attr_icon) == (
        "Saved effect",
        "mdi:playlist-star",
    )
    assert (delete._attr_name, delete._attr_icon) == (
        "Delete saved effect",
        "mdi:delete",
    )
    assert (play._attr_name, play._attr_icon) == ("Play saved effect", "mdi:play")
    assert picker._attr_has_entity_name and delete._attr_has_entity_name
    assert play._attr_has_entity_name
    assert (
        picker._attr_device_info["identifiers"]
        == delete._attr_device_info["identifiers"]
        == play._attr_device_info["identifiers"]
        == light._attr_device_info["identifiers"]
        == {("lepro_cloud", "eaves")}
    )


def test_removed_controls_and_light_stop_following_the_saved_effects() -> None:
    effects, coordinator, picker, _delete, _play = _effect_controls()
    coordinator.states["eaves"] = {"online": 1, "d1": 1, "d2": 2, "d53": 60}
    light = _load_module("light").LeproCloudLight(
        coordinator, "eaves", dict(E1_DEVICES["eaves"])
    )
    light.hass = FakeHass()
    asyncio.run(light.async_added_to_hass())
    asyncio.run(effects.async_set("eaves", "Ends", E1_60_SAMPLES["red_off_blue"], 700))
    assert picker.write_count and light.write_count

    for entity in (picker, light):
        for unsubscribe in entity.remove_callbacks:
            unsubscribe()
    picker_writes, light_writes = picker.write_count, light.write_count

    asyncio.run(effects.async_set("eaves", "Snow", E1_60_SAMPLES["white_dots"], 800))
    asyncio.run(effects.async_remove("eaves", "Ends"))

    assert (picker.write_count, light.write_count) == (picker_writes, light_writes)


def test_controls_are_skipped_without_a_saved_effect_store() -> None:
    _load_custom_effects(None)
    coordinator = FakeCoordinator()
    coordinator.devices = dict(E1_DEVICES)
    entry = types.SimpleNamespace(runtime_data=coordinator)
    added: list[Any] = []
    for platform in ("select", "button"):
        asyncio.run(_load_module(platform).async_setup_entry(None, entry, added.extend))
    assert added == []


def test_picker_lists_saved_effects_and_delete_removes_the_chosen_one() -> None:
    effects, _coordinator, picker, delete, _play = _effect_controls()
    asyncio.run(effects.async_set("eaves", "Ends", E1_60_SAMPLES["red_off_blue"], 700))
    asyncio.run(effects.async_set("eaves", "Snow", E1_60_SAMPLES["white_dots"], 800))

    assert picker.options == ["Ends (HA)", "Snow (HA)"]
    assert picker.current_option is None
    writes = picker.write_count

    asyncio.run(picker.async_select_option("Snow (HA)"))
    assert picker.current_option == "Snow (HA)"
    assert picker.write_count == writes + 1

    asyncio.run(delete.async_press())
    assert effects.effects("eaves") == {"Ends": (E1_60_SAMPLES["red_off_blue"], 700)}
    assert picker.options == ["Ends (HA)"]
    assert picker.current_option is None


def test_picker_refuses_unknown_effects_and_buttons_need_a_choice() -> None:
    effects, coordinator, picker, delete, play = _effect_controls()
    asyncio.run(effects.async_set("eaves", "Ends", E1_60_SAMPLES["red_off_blue"], 700))

    with pytest.raises(ServiceValidationError):
        asyncio.run(picker.async_select_option("Missing (HA)"))
    with pytest.raises(ServiceValidationError, match="Choose an effect"):
        asyncio.run(delete.async_press())
    with pytest.raises(ServiceValidationError, match="Choose an effect"):
        asyncio.run(play.async_press())
    assert list(effects.effects("eaves")) == ["Ends"]
    assert coordinator.commands == []


def test_play_button_applies_the_chosen_saved_effect() -> None:
    # Issue #124: picking an effect on the device page sent nothing, so the
    # Play button must send the same command as the light's Effect selector.
    effects, coordinator, picker, _delete, play = _effect_controls()
    coordinator.states["eaves"] = {"online": 1, "d1": 1, "d2": 2, "d53": 60}
    asyncio.run(effects.async_set("eaves", "Ends", E1_60_SAMPLES["red_off_blue"], 700))
    asyncio.run(effects.async_set("eaves", "Snow", E1_60_SAMPLES["white_dots"], 800))

    asyncio.run(picker.async_select_option("Ends (HA)"))
    assert coordinator.commands == []
    asyncio.run(play.async_press())
    assert coordinator.commands == [
        (
            "eaves",
            {"d1": 1, "d2": 2, "d50": E1_60_SAMPLES["red_off_blue"], "d52": 700},
        )
    ]
    # The effect stays saved and chosen, ready to play again or delete.
    assert picker.current_option == "Ends (HA)"
    assert list(effects.effects("eaves")) == ["Ends", "Snow"]


def test_play_button_replays_a_captured_s1_effect_at_its_saved_level() -> None:
    effects, coordinator, picker, _delete, play = _effect_controls("S1-5")
    pattern = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    coordinator.states["eaves"] = {"online": 1, "d1": 1, "d2": 2, "d52": 537}
    asyncio.run(effects.async_set("eaves", "Evening", pattern, 537))

    asyncio.run(picker.async_select_option("Evening (HA)"))
    asyncio.run(play.async_press())
    assert coordinator.commands == [
        ("eaves", {"d1": 1, "d2": 2, "d50": pattern, "d52": 537})
    ]


def test_deleting_from_the_picker_updates_the_lights_effect_list() -> None:
    effects, coordinator, picker, delete, _play = _effect_controls()
    coordinator.states["eaves"] = {"online": 1, "d1": 1, "d2": 2, "d53": 60}
    light = _load_module("light").LeproCloudLight(
        coordinator, "eaves", dict(E1_DEVICES["eaves"])
    )
    light.hass = FakeHass()
    asyncio.run(light.async_added_to_hass())
    asyncio.run(effects.async_set("eaves", "Ends", E1_60_SAMPLES["red_off_blue"], 700))
    assert light.effect_list == ["Ends (HA)"]
    writes = light.write_count

    asyncio.run(picker.async_select_option("Ends (HA)"))
    asyncio.run(delete.async_press())

    assert light.effect_list in (None, [])
    assert light.write_count > writes


# Outputs from executing diyValueCenterSide in the APK's x86-64 libiot-core.so.
EE1_SIDE_IN = (
    "#V:021428000000003C2800000000;"
    "#I00:N01:P10002FF000000FF00F210002000F0005U3V300264007EE1;"
    "#I01:N01:P100010000FFF2100010028U3V300164007EE1;"
)
EE1_CENTRE_OUT = (
    "#V:021428000000003C2800000000;"
    "#I00:N01:P10002FF000000FF00F210002000F0005U3V300164007EE1;"
    "#I01:N01:P100010000FFF2100010028U3V300264007EE1;"
)


@pytest.mark.parametrize(
    ("motion", "payload"),
    [("centre_out", EE1_CENTRE_OUT), ("side_in", EE1_SIDE_IN)],
)
def test_ee1_builder_matches_apk_native_encoder(motion: str, payload: str) -> None:
    patterns = _load_module("patterns")
    assert (
        patterns.build_ee1_pattern(
            [("FF0000", 15), ("00FF00", 5)], [("0000FF", 40)], motion=motion
        )
        == payload
    )
    assert patterns.ee1_pattern_length(payload) == 60


def test_ee1_play_save_and_delete() -> None:
    store, coordinator, picker, delete, _play = _effect_controls("EE1-60")
    coordinator.states["eaves"] = {"d53": "60", "d1": 1, "d2": 2}
    light = _load_module("light").LeproCloudLight(
        coordinator, "eaves", coordinator.devices["eaves"]
    )
    light.hass = FakeHass()
    assert light.extra_state_attributes["led_count"] == 60
    asyncio.run(light.async_play_pattern(EE1_SIDE_IN, brightness_pct=40))
    asyncio.run(light.async_save_effect("Roof", EE1_SIDE_IN, brightness_pct=40))
    assert light.effect_list == picker.options == ["Roof (HA)"]
    asyncio.run(light.async_turn_on(effect="Roof (HA)"))
    command = ("eaves", {"d1": 1, "d2": 2, "d50": EE1_SIDE_IN, "d52": 400})
    assert coordinator.commands == [command, command]
    asyncio.run(picker.async_select_option("Roof (HA)"))
    asyncio.run(delete.async_press())
    assert light.effect_list is None
    assert picker.options == []
    assert store.effects("eaves") == {}
    assert coordinator.commands == [command, command]


@pytest.mark.parametrize("reported", [None, 0, 59, 75])
def test_ee1_refuses_unverified_or_mismatched_coverage(reported) -> None:
    light, coordinator = _e1_light({"d53": reported}, device={**E1, "series": "EE1-60"})
    with pytest.raises(ServiceValidationError):
        asyncio.run(light.async_play_pattern(EE1_SIDE_IN))
    with pytest.raises(ServiceValidationError):
        asyncio.run(light.async_save_effect("Roof", EE1_SIDE_IN))
    assert coordinator.commands == []
    assert light.effect_list is None


def test_ee1_checks_header_and_refuses_e1_white_patterns() -> None:
    light, coordinator = _e1_light(device={**E1, "series": "EE1-60"})
    with pytest.raises(ServiceValidationError, match="section lengths"):
        asyncio.run(light.async_play_pattern(EE1_SIDE_IN.replace("#V:0214", "#V:0215")))
    with pytest.raises(ServiceValidationError, match="require RGB"):
        asyncio.run(light.async_play_pattern(E1_60_SAMPLES["white_dots"]))
    assert coordinator.commands == []


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_s1_untagged_capture_requires_fresh_confirmation_and_clears_on_change(series):
    client = _load_module("client")
    co = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.connected = True
    did = "123"
    co.devices[did] = {"type": 1, "series": series}
    pattern = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    other = pattern.replace("FF0000", "EE0000", 1)
    co.states[did] = {"online": 1, "d1": 1, "d2": 2, "d50": pattern, "d52": 100}
    sent = []
    co.client = types.SimpleNamespace(publish=lambda *args, **kw: sent.append(args))
    co.hass = types.SimpleNamespace(
        loop=types.SimpleNamespace(
            call_later=lambda *args: types.SimpleNamespace(cancel=lambda: None)
        )
    )
    identifier = co.request_capture_state(did)
    assert identifier is not None
    assert co.request_capture_state(did) is None

    def report(fields, topic="dsr/app/getr"):
        co._update_capture_report(did, fields, None, topic)

    report({"d50": pattern})
    assert did not in co.capture_reports  # cached brightness is not a fragment
    report({"d52": 643})
    assert did not in co.capture_reports  # first pair is only a candidate
    report({"d52": 643})
    report({"d50": other}, "rpt")  # an app change interrupts confirmation
    report({"d50": other})
    assert did not in co.capture_reports
    report({"d52": 750})
    assert did not in co.capture_reports
    report({"d52": 750})
    report({"d50": other})
    assert co.capture_reports[did] == (other, 750)
    co.finish_capture_state(did, identifier)
    assert not co._capture_untagged
    assert not co._capture_queries
    assert len([args for args in sent if args[0].endswith("dsr/app/get")]) <= 3


def test_s1_untagged_brightness_does_not_survive_an_off_report():
    client = _load_module("client")
    co = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.devices["123"] = {"type": 1, "series": "S1-5"}
    co._capture_untagged["123"] = {
        "fields": {"d52": 500},
        "candidate": ("old", 500),
        "reads": 1,
    }
    co._update_capture_report("123", {"d1": 0}, None, "getr")
    assert co._capture_untagged["123"]["fields"] == {}
    assert co._capture_untagged["123"]["candidate"] is None


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
@pytest.mark.parametrize("mode", [None, 0, 2])
@pytest.mark.parametrize("brightness_reply", [False, True])
def test_s1_restart_capture_individual_reads_with_combined_length_only(
    series, mode, brightness_reply, monkeypatch
):
    client = _load_module("client")
    light = _load_module("light")
    co = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    did = "123"
    co.connected = True
    co.devices[did] = {"type": 1, "series": series}
    co.custom_effects = FakeCustomEffects()
    co._apply_report(did, {"online": 1, "d1": 1})
    co.states[did]["d52"] = 100  # old brightness must never satisfy Save
    pattern = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    sent = []

    def publish(topic, payload, *, qos):
        data = json.loads(payload)
        sent.append((topic, data, qos))
        fields = {"d53": 30}
        if data["d"] == ["d2"]:
            fields = {} if mode is None else {"d2": mode}
        elif data["d"] == ["d50"]:
            fields = {"d50": pattern}
        elif data["d"] == ["d52"]:
            fields = {"d52": 643} if brightness_reply else {}
        if fields:
            asyncio.get_running_loop().call_soon(
                co._on_message,
                co.client,
                None,
                types.SimpleNamespace(
                    topic=f"le/{did}/prp/getr",
                    payload=json.dumps({"d": fields}).encode(),
                ),
            )
        return types.SimpleNamespace(rc=0)

    co.client = types.SimpleNamespace(publish=publish)
    monkeypatch.setattr(client, "S1_FIELD_READ_DELAY", 0.001, raising=False)
    monkeypatch.setattr(light, "CAPTURE_REFRESH_TIMEOUT", 0.03)

    async def save():
        co.hass = types.SimpleNamespace(loop=asyncio.get_running_loop())
        await light.async_capture_current_effect(co, did, co.devices[did], "Pastel")

    if mode != 0 and brightness_reply:
        asyncio.run(save())
        assert co.custom_effects.effects(did) == {"Pastel": (pattern, 643)}
        assert sum(data["d"] == ["d52"] for _, data, _ in sent) >= 2
    else:
        with pytest.raises(ServiceValidationError, match="complete effect"):
            asyncio.run(save())
        assert co.custom_effects.effects(did) == {}
    assert len(sent) <= 10
    assert all(topic == f"le/{did}/prp/dsr/app/get" for topic, _, _ in sent)
    assert all("id" not in data for _, data, _ in sent)
    assert not co._capture_queries and not co._capture_untagged
    assert not co._s1_read_timers
    # Single-field success is a hypothetical device response: only the
    # combined-read d53/d1 prefix is supported by the reporter's logs.


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_s1_startup_and_capture_are_separate_and_capture_stops_on_disconnect(series):
    client = _load_module("client")
    handles = []

    def later(*args):
        handle = types.SimpleNamespace(cancelled=False)
        handle.cancel = lambda: setattr(handle, "cancelled", True)
        handles.append(handle)
        return handle

    loop = types.SimpleNamespace(
        call_later=later, call_soon_threadsafe=lambda f, *a: f(*a)
    )
    co = client.LeproCoordinator(
        types.SimpleNamespace(loop=loop), None, api=types.SimpleNamespace()
    )
    co.connected = True
    co.devices["123"] = {"series": series, "type": 1}
    sent = []
    old = co.client = types.SimpleNamespace(publish=lambda *a, **kw: sent.append(a))
    co._publish_state_query(old, "123")
    assert [topic for topic, _ in sent] == ["le/123/prp/get"]
    assert json.loads(sent[0][1])["d"] == ["online", "d1", "d2", "d3", "d4", "d5", "d50", "d52"]
    assert not handles and not co._s1_read_timers
    # Even a stray fallback callback cannot issue reads without an active Save.
    co._schedule_s1_fallback(old, "123")
    co._read_s1_fields(old, "123")
    assert len(sent) == 1 and not handles
    assert co.request_capture_state("123") is not None
    assert len(sent) == 2 and sent[-1][0] == "le/123/prp/dsr/app/get"
    assert handles
    co._set_transport_state(old, False)
    assert handles[0].cancelled and not co._s1_read_timers
    co._read_s1_fields(old, "123")
    assert len(sent) == 2
    co.client = types.SimpleNamespace()
    co.connected = True
    co._read_s1_fields(old, "123")
    assert len(sent) == 2


@pytest.mark.parametrize("series", ["S1-5", "S1-30"])
def test_s1_save_readiness_follows_complete_reports_and_rejects_stale_pair(series):
    client = _load_module("client")
    sensors = _load_module("binary_sensor")
    light = _load_module("light")
    co = client.LeproCoordinator(None, None, api=types.SimpleNamespace())
    co.connected = True
    did = "123"
    device = {"type": 1, "series": series}
    co.devices[did] = device
    co.custom_effects = FakeCustomEffects()
    sensor = sensors.LeproEffectReadySensor(co, did, device)
    pattern = "N01:P10005FF000000FF000000FFFFFF00FFFFFFY4540064101;"
    co._apply_report(did, {"online": 1, "d1": 1, "d2": 2})
    assert sensor.is_on is False
    assert "select another effect" in sensor.extra_state_attributes["instructions"]
    co._apply_report(did, {"d50": pattern})
    assert sensor.is_on is False
    # An uncorrelated brightness report must not complete the old fragment.
    co._apply_report(did, {"d52": 643})
    assert sensor.is_on is False
    co._apply_report(did, {"d50": pattern, "d52": 643})
    assert sensor.is_on is True
    assert "Enter an Effect name" in sensor.extra_state_attributes["instructions"]
    asyncio.run(light.async_capture_current_effect(co, did, device, "Pastel"))
    assert co.custom_effects.effects(did) == {"Pastel": (pattern, 643)}
    co._apply_report(did, {"d50": pattern.replace("FF0000", "00FF00", 1)})
    assert sensor.is_on is False
    co.connected = False
    assert sensor.available is False
    assert sensor.is_on is False


def test_capture_readiness_sensor_scope_and_listener_cleanup():
    sensors = _load_module("binary_sensor")
    co = FakeCoordinator()
    co.devices = {
        "s1": {"type": 1, "series": "S1-5"},
        "bulb": {"type": 1, "series": "BC1"},
        "plug": {"type": 2, "series": "SW1-5"},
    }
    entities = []
    asyncio.run(sensors.async_setup_entry(
        FakeHass(), types.SimpleNamespace(runtime_data=co), entities.extend
    ))
    ready = [e for e in entities if isinstance(e, sensors.LeproEffectReadySensor)]
    assert len(entities) == 4
    assert len(ready) == 1
    entity = ready[0]
    assert entity.device_id == "s1"
    assert entity._attr_unique_id == "lepro_cloud_s1_effect_ready_to_save"
    assert entity._attr_should_poll is False
    asyncio.run(entity.async_added_to_hass())
    for listener in co.listeners:
        listener("bulb")
        listener("s1")
    assert entity.write_count == 1
    for remove in entity.remove_callbacks:
        remove()
    assert not co.listeners
