"""Restored APK-backed brightness regressions."""
import asyncio

import pytest
from test_platform_devices import FakeCoordinator, FakeHass, _load_module


@pytest.mark.parametrize("series,picker", [
    ("S1-5", "diy2"), ("S1-30", "diy2"), ("N1-3", "diy"),
    ("TB1", "diyStar"), ("TB1-PRO", "diyStar"), ("TB2", "diyMusic"),
    ("EE1-60", "diyEaves"), ("E1-60", "diyEaves"),
])
@pytest.mark.parametrize("mode", [None, 0, 1])
def test_native_rgb_brightness_never_invents_a_standard_white_mode(series, picker, mode):
    light = _load_module("light")
    co = FakeCoordinator()
    co.states["light-1"] = {"d1": 1}
    if mode is not None:
        co.states["light-1"]["d2"] = mode
    entity = light.LeproCloudLight(co, "light-1", {"type": 1, "series": series, "_color_picker": picker})
    entity.hass = FakeHass()
    asyncio.run(entity.async_turn_on(brightness=128))
    assert co.commands[-1][1] == {"d1": 1, "d2": 2, "d52": 502}


@pytest.mark.parametrize("series,picker", [("S2-5", "diy2"), ("O1", "rgbcw"), ("T1", "rgbcw")])
def test_conventional_white_tab_is_preserved_on_native_rgb_products(series, picker):
    light = _load_module("light")
    co = FakeCoordinator()
    co.states["light-1"] = {"d1": 1, "d2": 0, "d3": 500, "d4": 500}
    entity = light.LeproCloudLight(co, "light-1", {"type": 1, "series": series, "_color_picker": picker})
    entity.hass = FakeHass()
    asyncio.run(entity.async_turn_on(brightness=128))
    command = co.commands[-1][1]
    assert command["d2"] == 0 and command["d3"] == 502
    assert "d52" not in command


@pytest.mark.parametrize("series,picker", [("S2-5", "diy2"), ("O1", "rgbcw"), ("T1", "rgbcw")])
def test_white_brightness_does_not_use_stale_rgbic_brightness_or_need_temperature(series, picker):
    light = _load_module("light")
    co = FakeCoordinator()
    co.states["light-1"] = {"d1": 1, "d2": 0, "d3": 500, "d52": 900}
    entity = light.LeproCloudLight(co, "light-1", {"type": 1, "series": series, "_color_picker": picker})
    entity.hass = FakeHass()
    assert entity.brightness == 128
    asyncio.run(entity.async_turn_on(brightness=128))
    assert co.commands[-1][1] == {"d1": 1, "d2": 0, "d3": 502}
