"""Tests for APK-derived Lepro protocol helpers."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_PROTOCOL_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "lepro_cloud"
    / "protocol.py"
)
_SPEC = spec_from_file_location("lepro_cloud_protocol", _PROTOCOL_PATH)
assert _SPEC and _SPEC.loader
protocol = module_from_spec(_SPEC)
_SPEC.loader.exec_module(protocol)

DP_BRIGHTNESS = protocol.DP_BRIGHTNESS
DP_RGBIC_BRIGHTNESS = protocol.DP_RGBIC_BRIGHTNESS
DP_COLOR = protocol.DP_COLOR
DP_ON = protocol.DP_ON
DP_TEMPERATURE = protocol.DP_TEMPERATURE
DP_WORK_MODE = protocol.DP_WORK_MODE
WORK_MODE_COLOR = protocol.WORK_MODE_COLOR
WORK_MODE_WHITE = protocol.WORK_MODE_WHITE
brightness_payload = protocol.brightness_payload
color_payload = protocol.color_payload
kelvin_to_lepro_temperature = protocol.kelvin_to_lepro_temperature
lepro_to_ha_brightness = protocol.lepro_to_ha_brightness
lepro_hsv_to_hs = protocol.lepro_hsv_to_hs
lepro_hsv_to_rgb = protocol.lepro_hsv_to_rgb
lepro_temperature_to_kelvin = protocol.lepro_temperature_to_kelvin
on_payload = protocol.on_payload
parse_lepro_hsv = protocol.parse_lepro_hsv
rgb_to_hs = protocol.rgb_to_hs
hs_to_lepro_hsv = protocol.hs_to_lepro_hsv
state_is_on = protocol.state_is_on
state_datapoints_for_series = protocol.state_datapoints_for_series
pool_search_status_datapoints = protocol.pool_search_status_datapoints
subscription_topics = protocol.subscription_topics
topic_get = protocol.topic_get
topic_set = protocol.topic_set
make_get_payload = protocol.make_get_payload
make_set_payload = protocol.make_set_payload


def test_topics() -> None:
    assert topic_get("123") == "le/123/prp/get"
    assert topic_set("123") == "le/123/prp/set"
    assert subscription_topics("123") == (
        "le/123/prp/rpt",
        "le/123/prp/setr",
        "le/123/prp/getr",
        "le/123/prp/dsr/app/getr",
    )


def test_wire_payloads_use_the_app_numeric_message_id() -> None:
    for payload in (
        make_get_payload(("online", "d1")),
        make_set_payload({"d1": 1}),
    ):
        assert isinstance(payload["id"], int)
        assert 0 <= payload["id"] < 1_000_000_000


def test_pool_search_status_matches_apk_series_lists() -> None:
    assert pool_search_status_datapoints("BC1") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
    )
    assert pool_search_status_datapoints("S1-30") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
        "d50",
        "d52",
    )
    assert pool_search_status_datapoints("STV1") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
        "d50",
        "d52",
    )
    assert pool_search_status_datapoints("E1-60") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
        "d50",
        "d52",
        "d53",
    )
    assert pool_search_status_datapoints("P1") == (
        "online",
        "d100",
        "d101",
        "d102",
        "d4",
        "d5",
    )
    assert pool_search_status_datapoints("TB1") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
    )


def test_state_queries_match_the_apk_product_families() -> None:
    assert state_datapoints_for_series("B3") == ("online", "d1", "d2", "d3", "d4", "d5")
    assert state_datapoints_for_series("S1-10") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
        "d50",
        "d52",
    )
    assert state_datapoints_for_series("TB1-PRO") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
        "d50",
        "d52",
    )
    assert state_datapoints_for_series("E1-60") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
        "d50",
        "d52",
        "d53",
    )
    assert state_datapoints_for_series("e1-plus-60") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
        "d50",
        "d52",
        "d53",
    )
    assert state_datapoints_for_series("P1") == (
        "online",
        "d1",
        "d100",
        "d101",
        "d102",
        "d4",
        "d5",
    )
    assert state_datapoints_for_series("future-product") == (
        "online",
        "d1",
        "d2",
        "d3",
        "d4",
        "d5",
    )


def test_complete_standard_state_means_online_when_online_is_omitted() -> None:
    assert protocol.is_complete_standard_state(
        {"d1": 1, "d2": 0, "d3": 500, "d4": 0, "d5": "00b403e803e8"}
    )
    assert not protocol.is_complete_standard_state({"d1": 1, "d2": 0, "d3": 500})


def test_on_payload() -> None:
    assert on_payload(True) == {DP_ON: 1}
    assert on_payload(False) == {DP_ON: 0}


def test_brightness_payload_uses_verified_datapoints() -> None:
    payload = brightness_payload(128)
    assert payload[DP_WORK_MODE] == WORK_MODE_WHITE
    assert WORK_MODE_WHITE == 0
    assert payload[DP_BRIGHTNESS] == 502
    assert set(payload) == {DP_WORK_MODE, DP_BRIGHTNESS}


def test_brightness_payload_clamps() -> None:
    assert brightness_payload(-1)[DP_BRIGHTNESS] == 10
    assert brightness_payload(999)[DP_BRIGHTNESS] == 1000


def test_rgbic_brightness_payload_preserves_the_active_mode() -> None:
    assert brightness_payload(128, datapoint=DP_RGBIC_BRIGHTNESS, work_mode=2) == {
        DP_WORK_MODE: 2,
        DP_RGBIC_BRIGHTNESS: 502,
    }


def test_lepro_to_ha_brightness() -> None:
    assert lepro_to_ha_brightness(1) == 1
    assert lepro_to_ha_brightness(1000) == 255
    assert lepro_to_ha_brightness("500") == 128
    assert lepro_to_ha_brightness("bad") is None


def test_temperature_scale_maps_warm_to_cool_kelvin_range() -> None:
    assert kelvin_to_lepro_temperature(6500) == 1000
    assert kelvin_to_lepro_temperature(2700) == 0
    assert kelvin_to_lepro_temperature(4600) == 500
    assert kelvin_to_lepro_temperature(9999) == 1000
    assert kelvin_to_lepro_temperature(1) == 0
    assert lepro_temperature_to_kelvin(0) == 2700
    assert lepro_temperature_to_kelvin(1000) == 6500
    assert lepro_temperature_to_kelvin("500") == 4600
    assert lepro_temperature_to_kelvin("bad") is None


def test_hsv_hex_parsing_accepts_the_app_uppercase_wire_format() -> None:
    assert parse_lepro_hsv("000003e803e8") == (0, 1000, 1000)
    assert parse_lepro_hsv("03e803e803e8") is None
    assert parse_lepro_hsv("016803e803e8") == (360, 1000, 1000)
    assert parse_lepro_hsv("03e803e803e") is None
    assert parse_lepro_hsv("03e903e803e8") is None


def test_hs_rgb_helpers_convert_lepro_hsv() -> None:
    assert hs_to_lepro_hsv((120, 50), 250) == "007801F400FA"
    assert lepro_hsv_to_hs("00b403e803e8") == (180.0, 100.0)
    assert lepro_hsv_to_rgb("000003e803e8") == (255, 0, 0)
    assert rgb_to_hs(0, 255, 0) == (120.0, 100.0)


def test_color_payload_uses_verified_datapoints() -> None:
    assert color_payload((240, 75), 128) == {
        DP_WORK_MODE: WORK_MODE_COLOR,
        DP_COLOR: "00F002EE01F6",
    }


def test_state_is_on() -> None:
    assert state_is_on({DP_ON: 1}) is True
    assert state_is_on({DP_ON: 0}) is False
    assert state_is_on({DP_ON: "bad"}) is None
    assert state_is_on({}) is None


def test_d6_group_is_an_apk_string_not_a_hex_integer() -> None:
    # Dp6Scene.fromProtocolString keeps group and mode as two word characters.
    value = "G10032006401007803E803E800000000"
    assert protocol.scene_brightness(value, 500) == "G10032006401007803E801F400000000"


def test_eaves_native_encoder_fixtures_and_solid_decoder():
    import json

    fixtures = json.loads(
        (Path(__file__).parent / "fixtures/e1_native_colours.json").read_text()
    )
    for hs, fixture in zip(
        [(0, 100), (120, 100), (240, 100), (0, 0)], fixtures, strict=True
    ):
        values = protocol.rgbic_colour_payload(hs, 502, 30)
        assert values == {"d2": 2, "d50": fixture["payload"], "d52": 502}
        assert protocol.parse_rgbic_solid(fixture["payload"]) == (hs, 30)
    # Length is device-specific; never assume a fixed strip length.
    assert "003C" in protocol.rgbic_colour_payload((120, 100), 500, 60)["d50"]


def test_eaves_decoder_rejects_non_solid_incomplete_or_white_channel_patterns():
    fixture = "N01:P10001FF0000F210001001EU3V3000640000E1;"
    for value in (
        None,
        {},
        "",
        fixture[:-1],
        fixture + "garbage",
        fixture.replace("001E", "0000"),
        fixture.replace("P1", "P4"),
        fixture.replace("E1;", "E4;"),
        fixture.replace("FF0000", "ZZ0000"),
    ):
        assert protocol.parse_rgbic_solid(value) is None
    import pytest

    for length in (None, 0, -1, 65536, True, "30"):
        with pytest.raises(ValueError, match="length"):
            protocol.rgbic_colour_payload((120, 100), 500, length)
