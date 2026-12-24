"""One Home Assistant state into the unit its SmartMixin field is sent in.

A state is in the unit the user chose for the entity, which can change at any time: its unit is
read with every value. A unit that does not fit the field is an error, never a guess.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Final

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import (
    BaseUnitConverter,
    DistanceConverter,
    MassVolumeConcentrationConverter,
    PressureConverter,
    SpeedConverter,
    TemperatureConverter,
)

from . import contract

DECIMALS: Final = 4
_ON_OFF: Final = {"on": 1.0, "off": 0.0}
_MICRO_SIGN, _GREEK_MU = "\u00b5", "\u03bc"

# By the unit of the contract: the converter, its name for that unit, and the units accepted when
# not all of the converter's: for Home Assistant, mm/h is a speed like km/h.
_CONVERTERS: Final[dict[str, tuple[type[BaseUnitConverter], str, frozenset[str] | None]]] = {
    "°C": (TemperatureConverter, "°C", None),
    "hPa": (PressureConverter, "hPa", None),
    "cb": (PressureConverter, "cbar", None),
    "m/s": (
        SpeedConverter,
        "m/s",
        frozenset({"m/s", "km/h", "mph", "kn", "ft/s", "m/min", "Beaufort"}),
    ),
    "mm/h": (
        SpeedConverter,
        "mm/h",
        frozenset({"mm/h", "in/h", "mm/d", "in/d", "mm/s", "in/s"}),
    ),
    "mm": (DistanceConverter, "mm", frozenset({"mm", "cm", "in"})),
    "km": (DistanceConverter, "km", frozenset({"km", "mi", "m", "ft", "yd", "nmi"})),
    "µg/m³": (MassVolumeConcentrationConverter, f"{_GREEK_MU}g/m³", None),
}
# The server turns wind back into km/h and rounds it: 3.5 must not come back as 3.4999.
_NOT_ROUNDED: Final = frozenset({"m/s"})
# The others: a factor by accepted unit. None is an entity without a unit.
_FACTORS: Final[dict[str, dict[str | None, float]]] = {
    "%": {"%": 1},
    "°": {"°": 1},
    "W/m²": {"W/m²": 1, "BTU/(h⋅ft²)": 3.154591},
    "lux": {"lx": 1},
    "index": dict.fromkeys((None, "UV index", "index", "Index", "UV", "UVI"), 1),
    "count": {None: 1, "strikes": 1},
    "ppm": {"ppm": 1, "ppb": 0.001},
    "0/1": {None: 1},
    "epoch_s": {None: 1},
}


class UnusableStateError(ValueError):
    """This state cannot be sent. ``wrong_unit``: the user has something to correct."""

    def __init__(self, message: str, *, wrong_unit: bool = False) -> None:
        super().__init__(message)
        self.wrong_unit = wrong_unit


def _to_field(field: str, unit: str | None) -> Callable[[float], float] | None:
    """From ``unit`` to the field's own, or None when the unit does not fit."""
    wanted = contract.FIELDS[field].unit
    unit = unit.replace(_MICRO_SIGN, _GREEK_MU) if unit else None
    if wanted in _CONVERTERS:
        converter, target, accepted = _CONVERTERS[wanted]
        if unit is None or unit not in (accepted or converter.VALID_UNITS):
            return None
        return lambda value: converter.convert(value, unit, target)
    factor = _FACTORS[wanted].get(unit)
    return None if factor is None else lambda value: value * factor


def accepts_unit(field: str, unit: str | None) -> bool:
    return _to_field(field, unit) is not None


def _number(field: str, state: str) -> float:
    wanted = contract.FIELDS[field].unit
    if wanted == "0/1" and state in _ON_OFF:
        return _ON_OFF[state]
    try:
        value = float(state)
    except ValueError:
        when = dt_util.parse_datetime(state) if wanted == "epoch_s" else None
        if when is None or when.tzinfo is None:
            raise UnusableStateError(f"{state!r} is not a value") from None
        value = when.timestamp()
    if not math.isfinite(value):
        raise UnusableStateError(f"{state!r} is not a value")
    return value


def convert(field: str, state: str, unit: str | None) -> float | int:
    """The value to send. Raises UnusableStateError."""
    value = _number(field, state)
    to_field = _to_field(field, unit)
    if to_field is None:
        raise UnusableStateError(f"{field} cannot be read in {unit}", wrong_unit=True)
    try:
        value = to_field(value)
    except HomeAssistantError as error:
        raise UnusableStateError(f"{field}: {error}", wrong_unit=True) from error
    if not math.isfinite(value):
        raise UnusableStateError(f"{field}: {state} {unit} is too large")
    if contract.FIELDS[field].integer:
        return round(value)
    if contract.FIELDS[field].unit in _NOT_ROUNDED:
        return value
    return round(value, DECIMALS) + 0.0  # no negative zero
