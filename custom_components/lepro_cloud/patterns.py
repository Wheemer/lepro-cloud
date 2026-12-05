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
    """Only E1 eaves lights have a verified native pattern grammar."""
    return product_series(device).startswith("E1-") and (
        resolved_picker(device, PRODUCT_CONFIGS) == "diyEaves"
    )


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


def validate_pattern(value: object, led_count: int | None) -> Pattern:
    """Parse a pattern and require it to cover exactly the light's LEDs."""
    pattern = parse_pattern(value)
    if led_count is None:
        raise PatternError(
            "The light has not reported its LED count yet; try again shortly"
        )
    if pattern.led_count != led_count:
        raise PatternError(
            f"Pattern covers {pattern.led_count} LEDs but the light has {led_count}"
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
