"""Native E1 eaves-light patterns (d50): validation and construction.

The grammar was read from favourites saved by the Lepro app on an E1-60
(firmware 2.3.18), where Lepro Cloud also returns the app's own template with
``[colorNum]``, ``[color]`` and ``[speed]`` placeholders:

    N01:P{t}{n:04X}{colours}F21{n:04X}{lengths}U3V3{motion};

``t`` is 1 for RGB runs (``RRGGBB``) or 4 for white runs (brightness byte then
temperature byte). ``n`` is the number of runs, and each run lasts ``length``
LEDs in strip order. The motion suffix is one of the six app modes below; only
those exact forms are accepted, so Home Assistant never sends a motion the app
cannot produce.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .capabilities import resolved_picker
from .catalog import PRODUCT_CONFIGS
from .device import product_series

PATTERN_PREFIX = "N01:"
KIND_RGB = "rgb"
KIND_WHITE = "white"
_KIND_CODES = {"1": KIND_RGB, "4": KIND_WHITE}
_COLOUR_WIDTH = {KIND_RGB: 6, KIND_WHITE: 4}

# App speed slider: maximum writes 0x0040 (fastest), minimum 0x1000 (slowest).
MIN_SPEED = 0x0040
MAX_SPEED = 0x1000
DEFAULT_SPEED = 0x007E

# diysp numbers are the app's own mode identifiers from the saved metadata.
MOTIONS: dict[str, str] = {
    "steady": "000640000E1",
    "breathe": "000640000E4{s}0000{s}1664",
    "rightward": "00264{s}E1",
    "leftward": "00164{s}E1",
    "gradient": "100640000E3{s}C2O6{s}",
    "circle": "100640000E1C2O6{s}",
}

# Marks patterns saved in Home Assistant in the Effect list, apart from
# favourites saved in the Lepro app.
CUSTOM_MARKER = " (HA)"


def custom_label(name: str) -> str:
    """Return a saved effect's name as the Effect list shows it."""
    return f"{name}{CUSTOM_MARKER}"


def custom_name(value: Any) -> str:
    """Accept a saved name with or without the Effect-list marker."""
    name = str(value).strip()
    if name.endswith(CUSTOM_MARKER):
        name = name[: -len(CUSTOM_MARKER)].rstrip()
    return name


def supports_custom_patterns(device: dict[str, Any]) -> bool:
    """Return whether the Lepro app encodes DIY favourites as native d50 patterns.

    APK ``SmartCommonLightActivity.F5`` routes these pickers to fragments that call
    ``IOTNativeUtil.getDiyMessage`` with the F21 + U3V3 single-section grammar that
    ``parse_pattern`` implements:

    - ``diyEaves``: E1 / EE1 → ``PaletteDIYEStringFragment`` (EE1 also uses
      ``getDiyTypeCenterSideMessage`` for two-section favourites)
    - ``diyStar``: TB1 / TB1-PRO → ``PaletteDiyStarFragment``
    - ``rgbcw`` on PG1 only → ``PaletteDIYEStringFragment``

    ``diy2`` / ``diy`` / ``diyMusic`` / ``diyString`` use other encoders and stay
    on effect capture or built-in scenes only.
    """
    series = product_series(device)
    picker = resolved_picker(device, PRODUCT_CONFIGS)
    if picker == "diyEaves" and series.startswith(("E1-", "EE1-")):
        return True
    if picker == "diyStar" and series in ("TB1", "TB1-PRO"):
        return True
    if picker == "rgbcw" and series == "PG1":
        return True
    return False


def supports_effect_capture(device: dict[str, Any]) -> bool:
    """Return whether this light uses the S1 Doodle pattern format."""
    return product_series(device).startswith("S1-") and (
        resolved_picker(device, PRODUCT_CONFIGS) == "diy2"
    )


def supports_saved_effects(device: dict[str, Any]) -> bool:
    """Return whether the light can store named effects in Home Assistant."""
    return supports_custom_patterns(device) or supports_effect_capture(device)


_MOTION_RES = {
    name: re.compile(
        "^"
        + re.escape(template)
        .replace(re.escape("{s}"), "(?P<s>[0-9A-Fa-f]{4})", 1)
        .replace(re.escape("{s}"), "(?P=s)")
        + "$"
    )
    for name, template in MOTIONS.items()
}

_PATTERN_RE = re.compile(
    r"^N01:P(?P<kind>[14])(?P<count>[0-9A-Fa-f]{4})(?P<colours>[0-9A-Fa-f]*)"
    r"F21(?P<count2>[0-9A-Fa-f]{4})(?P<lengths>[0-9A-Fa-f]*)"
    r"U3V3(?P<motion>[0-9A-Za-z]+);$"
)


class PatternError(ValueError):
    """A pattern Home Assistant must not send to the light."""


@dataclass(frozen=True)
class Pattern:
    """A parsed native eaves pattern."""

    kind: str
    colours: tuple[str, ...]
    lengths: tuple[int, ...]
    motion: str
    speed: int | None

    @property
    def led_count(self) -> int:
        """Return the number of LEDs the pattern covers."""
        return sum(self.lengths)


def parse_pattern(value: object) -> Pattern:
    """Parse a native eaves pattern, raising PatternError when it is unsafe."""
    if not isinstance(value, str):
        raise PatternError("Pattern must be text")
    value = value.strip()
    match = _PATTERN_RE.fullmatch(value)
    if match is None:
        raise PatternError(
            "Pattern is not a native eaves pattern (N01:P..F21..U3V3..;)"
        )
    kind = _KIND_CODES[match["kind"]]
    count = int(match["count"], 16)
    if count < 1:
        raise PatternError("Pattern needs at least one colour run")
    if int(match["count2"], 16) != count:
        raise PatternError("Pattern colour and length counts differ")
    width = _COLOUR_WIDTH[kind]
    colours_text, lengths_text = match["colours"], match["lengths"]
    if len(colours_text) != count * width:
        raise PatternError(f"Pattern needs {count} colours of {width} hex digits")
    if len(lengths_text) != count * 4:
        raise PatternError(f"Pattern needs {count} lengths of 4 hex digits")
    colours = tuple(
        colours_text[index : index + width]
        for index in range(0, len(colours_text), width)
    )
    lengths = tuple(
        int(lengths_text[index : index + 4], 16)
        for index in range(0, len(lengths_text), 4)
    )
    if any(length < 1 for length in lengths):
        raise PatternError("Every colour run must cover at least one LED")
    motion_text = match["motion"]
    for name, motion_re in _MOTION_RES.items():
        motion_match = motion_re.fullmatch(motion_text)
        if motion_match is None:
            continue
        speed_text = motion_match.groupdict().get("s")
        speed = int(speed_text, 16) if speed_text is not None else None
        if speed is not None and not MIN_SPEED <= speed <= MAX_SPEED:
            raise PatternError(
                f"Pattern speed must be between {MIN_SPEED:04X} and {MAX_SPEED:04X}"
            )
        return Pattern(kind, colours, lengths, name, speed)
    raise PatternError("Pattern motion is not one of the Lepro app's modes")


def tb1_motion_payloads(value: object) -> dict[str, str]:
    """Change only the motion suffix of a reported TB1 multicolour palette."""
    if not isinstance(value, str):
        return {}
    try:
        pattern = parse_pattern(value)
    except PatternError:
        return {}
    if pattern.kind != KIND_RGB or len({c.upper() for c in pattern.colours}) < 2:
        return {}
    prefix, _, _ = value.strip().rpartition("U3V3")
    speed = pattern.speed if pattern.speed is not None else DEFAULT_SPEED
    return {
        f"{motion.title()} (motion)": f"{prefix}U3V3{tail.format(s=f'{speed:04X}')};"
        for motion, tail in MOTIONS.items()
    }


def describe_pattern(value: object) -> dict[str, Any] | None:
    """Return a single-section pattern as editable runs, or None if it is not one.

    The pattern designer edits this form; EE1 two-section patterns are not
    single-section and return None.
    """
    try:
        pattern = parse_pattern(value)
    except PatternError:
        return None
    return {
        "kind": pattern.kind,
        "runs": [
            {"colour": colour, "length": length}
            for colour, length in zip(pattern.colours, pattern.lengths, strict=True)
        ],
        "motion": pattern.motion,
        "speed": pattern.speed if pattern.speed is not None else DEFAULT_SPEED,
    }


def validate_pattern(
    value: object, led_count: int | None, *, ee1: bool = False
) -> Pattern | None:
    """Parse a pattern and require it to cover exactly the light's LEDs."""
    pattern = None if ee1 else parse_pattern(value)
    coverage = ee1_pattern_length(value) if pattern is None else pattern.led_count
    if led_count is None:
        raise PatternError(
            "The light has not reported its LED count yet; try again shortly"
        )
    if coverage != led_count:
        raise PatternError(
            f"Pattern covers {coverage} LEDs but the light has {led_count}"
        )
    return pattern


def build_pattern(
    runs: Sequence[tuple[str, int]],
    *,
    kind: str = KIND_RGB,
    motion: str = "steady",
    speed: int = DEFAULT_SPEED,
) -> str:
    """Build a pattern from (colour, LED count) runs in strip order.

    RGB colours are ``RRGGBB``; white colours are ``BBTT`` (brightness byte,
    then the app's temperature byte where ``ff`` is coolest).
    """
    if kind not in _COLOUR_WIDTH:
        raise PatternError("Pattern kind must be rgb or white")
    if motion not in MOTIONS:
        raise PatternError(f"Motion must be one of {', '.join(MOTIONS)}")
    if not MIN_SPEED <= speed <= MAX_SPEED:
        raise PatternError(f"Speed must be between {MIN_SPEED:04X} and {MAX_SPEED:04X}")
    if not runs or len(runs) > 0xFFFF:
        raise PatternError("Pattern needs between 1 and 65535 colour runs")
    width = _COLOUR_WIDTH[kind]
    colours, lengths = [], []
    for colour, length in runs:
        if not re.fullmatch(f"[0-9A-Fa-f]{{{width}}}", str(colour)):
            raise PatternError(f"Colour {colour!r} must be {width} hex digits")
        if isinstance(length, bool) or not isinstance(length, int):
            raise PatternError("Run lengths must be whole numbers")
        if not 1 <= length <= 0xFFFF:
            raise PatternError("Run lengths must be between 1 and 65535")
        colours.append(colour.upper() if kind == KIND_RGB else colour.lower())
        lengths.append(f"{length:04X}")
    code = "1" if kind == KIND_RGB else "4"
    count = f"{len(runs):04X}"
    tail = MOTIONS[motion].replace("{s}", f"{speed:04X}")
    return (
        f"{PATTERN_PREFIX}P{code}{count}{''.join(colours)}"
        f"F21{count}{''.join(lengths)}U3V3{tail};"
    )


_EE1_HEADER = re.compile(
    r"#V:02([0-9A-F]{2})([0-9A-F]{2})00000000([0-9A-F]{2})"
    r"([0-9A-F]{2})00000000"
)
_EE1_DIRECTIONS = {
    "centre_out": ("leftward", "rightward"),
    "side_in": ("rightward", "leftward"),
}


def ee1_pattern_length(value: object) -> int:
    """Validate an EE1 RGB pattern and return its full LED coverage."""
    if not isinstance(value, str):
        raise PatternError("Pattern must be text")
    value = value.strip()
    if not value.startswith("#V:"):
        pattern = parse_pattern(value)
        if pattern.kind != KIND_RGB:
            raise PatternError("EE1 patterns require RGB colours")
        total = pattern.led_count
    else:
        parts = value.split(";")
        header = _EE1_HEADER.fullmatch(parts[0])
        if header is None or len(parts) != 4 or parts[-1]:
            raise PatternError("Invalid EE1 two-section pattern")
        left, right, total, offset = (int(field, 16) for field in header.groups())
        first, second = parts[1:3]
        if not first.startswith("#I00:") or not second.startswith("#I01:"):
            raise PatternError("EE1 patterns require sections #I00 and #I01")
        a = parse_pattern(first.removeprefix("#I00:") + ";")
        b = parse_pattern(second.removeprefix("#I01:") + ";")
        if (
            a.kind != KIND_RGB
            or b.kind != KIND_RGB
            or (a.motion, b.motion) not in _EE1_DIRECTIONS.values()
            or a.speed != b.speed
        ):
            raise PatternError(
                "EE1 sections require opposing RGB motions at the same speed"
            )
        if (a.led_count, b.led_count, left + right, right) != (
            left,
            right,
            total,
            offset,
        ):
            raise PatternError("EE1 section lengths do not match the pattern header")
    if total < 15 or total % 15:
        raise PatternError("EE1 patterns must cover a whole number of 15-LED sections")
    return total


def build_ee1_pattern(
    first_runs: Sequence[tuple[str, int]],
    second_runs: Sequence[tuple[str, int]],
    *,
    motion: str = "centre_out",
    speed: int = DEFAULT_SPEED,
) -> str:
    """Build an EE1 two-section RGB pattern in native section order."""
    directions = _EE1_DIRECTIONS.get(motion)
    if directions is None:
        raise PatternError("EE1 motion must be centre_out or side_in")
    first = build_pattern(first_runs, motion=directions[0], speed=speed)
    second = build_pattern(second_runs, motion=directions[1], speed=speed)
    left = parse_pattern(first).led_count
    right = parse_pattern(second).led_count
    total = left + right
    if total > 255:
        raise PatternError("EE1 two-section patterns cover at most 255 LEDs")
    pattern = f"#V:02{left:02X}{right:02X}00000000{total:02X}{right:02X}00000000;#I00:{first}#I01:{second}"
    ee1_pattern_length(pattern)
    return pattern


# ---- helpers for AI-generated designs ---------------------------------------

_AI_RUN_RE = re.compile(r"#?([0-9A-Fa-f]{6})\s*[xX×*]\s*(\d{1,5})")


def runs_from_text(text: object) -> list[tuple[str, int]]:
    """Read runs written as ``FF0000x5, 00FF00x5`` (strip order).

    Language models are asked for this compact form because it survives every
    provider's structured output; anything that is not a run is ignored.
    """
    if not isinstance(text, str):
        raise PatternError("The design has no colour runs")
    runs = [
        (colour.upper(), int(length))
        for colour, length in _AI_RUN_RE.findall(text)
        if int(length) > 0
    ]
    if not runs:
        raise PatternError("The design has no colour runs")
    return runs


def fit_runs(runs: Sequence[tuple[str, int]], led_count: int) -> list[tuple[str, int]]:
    """Scale run lengths so they cover exactly ``led_count`` LEDs.

    Models often miscount, so lengths keep their proportions; every run keeps
    at least one LED, and runs beyond the strip's length are dropped.
    """
    if led_count < 1:
        raise PatternError("The light has no LEDs to fill")
    runs = list(runs)[:led_count]
    total = sum(length for _, length in runs)
    if total == led_count:
        return runs
    lengths = [max(1, round(length * led_count / total)) for _, length in runs]
    # Settle rounding on the longest runs, never taking one below one LED.
    while (difference := led_count - sum(lengths)) != 0:
        step = 1 if difference > 0 else -1
        candidates = [i for i, n in enumerate(lengths) if step > 0 or n > 1]
        index = max(candidates, key=lambda i: lengths[i])
        lengths[index] += step
    return [(colour, length) for (colour, _), length in zip(runs, lengths, strict=True)]


def speed_from_level(level: object) -> int:
    """Map a 1 (slowest) to 10 (fastest) level onto the app's speed delay."""
    try:
        value = float(level)
    except (TypeError, ValueError):
        return DEFAULT_SPEED
    if math.isnan(value):
        return DEFAULT_SPEED
    value = min(10.0, max(1.0, value))
    return round(MAX_SPEED * (MIN_SPEED / MAX_SPEED) ** ((value - 1) / 9))
