"""Sensors of any brand, by what Home Assistant says they measure. Never sent without the user:
nothing says where a sensor is, and outdoor measures are public."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Final

from homeassistant.const import Platform

from .. import contract
from ..builder import Source
from ..convert import accepts_unit
from .entities import Entity
from .model import Assigned, Kind, Place, Rain

# A sensor whose kind is not listed at its place is not sent: the light in a room is not the
# light outside.
FIELDS_BY_PLACE: Final[dict[Kind, dict[Place, str]]] = {
    Kind.TEMPERATURE: {
        Place.OUTDOOR: "temperature",
        Place.INDOOR: "indoor_temperature",
        Place.ROOM: "temp_humidity_{n}_temperature",
        Place.SOIL: "soil_{n}_temperature",
        Place.PROBE: "probe_{n}_temperature",
    },
    Kind.HUMIDITY: {
        Place.OUTDOOR: "humidity",
        Place.INDOOR: "indoor_humidity",
        Place.ROOM: "temp_humidity_{n}_humidity",
    },
    Kind.PRESSURE: {
        Place.SEA_LEVEL: "pressure_sea_level",
        Place.STATION: "pressure_station",
    },
    Kind.WIND_SPEED: {Place.OUTDOOR: "wind_speed"},
    Kind.WIND_GUST: {Place.OUTDOOR: "wind_gust"},
    Kind.WIND_DIR: {Place.OUTDOOR: "wind_dir"},
    Kind.SOLAR: {Place.OUTDOOR: "solar_radiation"},
    Kind.ILLUMINANCE: {Place.OUTDOOR: "illuminance"},
    Kind.UV: {Place.OUTDOOR: "uv"},
    Kind.RAIN_RATE: {Place.OUTDOOR: "rain_rate"},
    Kind.PM1: {Place.OUTDOOR: "pm1_0"},
    Kind.PM2_5: {
        Place.OUTDOOR: "pm2_5",
        Place.INDOOR: "pm25_{n}",
        Place.ROOM: "pm25_{n}",
    },
    Kind.PM10: {Place.OUTDOOR: "pm10_0"},
    Kind.CO2: {Place.OUTDOOR: "co2", Place.INDOOR: "indoor_co2"},
    Kind.SOIL_MOISTURE: {Place.SOIL: "soil_{n}_moisture_pct"},
    Kind.LEAK: dict.fromkeys((Place.OUTDOOR, Place.INDOOR, Place.ROOM), "leak_{n}"),
}

_BY_DEVICE_CLASS: Final = {
    "temperature": Kind.TEMPERATURE,
    "humidity": Kind.HUMIDITY,
    "atmospheric_pressure": Kind.PRESSURE,
    "pressure": Kind.PRESSURE,
    "wind_speed": Kind.WIND_SPEED,
    "wind_direction": Kind.WIND_DIR,
    "irradiance": Kind.SOLAR,
    "illuminance": Kind.ILLUMINANCE,
    "precipitation_intensity": Kind.RAIN_RATE,
    "pm1": Kind.PM1,
    "pm25": Kind.PM2_5,
    "pm10": Kind.PM10,
    "carbon_dioxide": Kind.CO2,
    "moisture": Kind.SOIL_MOISTURE,
}
_UV_UNITS: Final = frozenset({"UV index", "Index", "index"})


def _words(*words: str) -> re.Pattern[str]:
    """Whole words, in names such as ``max_daily_gust`` too."""
    return re.compile(rf"(?<![^\W_])(?:{'|'.join(words)})(?![^\W_])")


# Not a current measure of the place: over a period, computed, or not of the air.
_NOT_SENT: Final = _words(
    r"\d+ ?_?(?:h|hours?|d|days?)", "last", "hourly", "avg", "average", r"mean(?![ _]sea)", "max", "maximum",
    "min", "minimum", "highest", "lowest", "yesterday", "forecast", "trend",
    r"dew[ _]?point", "feels", "heat[ _]?index", "wind[ _]?chill", "humidex", "apparent",
    r"wet[ _]?bulb", "vpd", "lull",
)  # fmt: skip
_GUST: Final = _words("gusts?", "windgust")
_WIND: Final = _words("wind", "winddir")
_RAIN: Final = _words("rain", "raining")
_OUTDOOR: Final = _words("outdoors?", "outside", "exterior", "exterieure?", "extérieure?", "garden",
                         "jardin")  # fmt: skip
_INDOOR: Final = _words("indoors?", "inside", "interior", "interieure?", "intérieure?")


def _names(entity: Entity) -> str:
    """Not the name the user gave: Max's bedroom is not a maximum."""
    names = (entity.original_name, entity.unique_id, entity.translation_key)
    return " ".join(name.lower() for name in names if name)


def kind_of(entity: Entity) -> Kind | None:
    """What the entity measures; None when it is nothing to send."""
    names = _names(entity)
    if entity.diagnostic or _NOT_SENT.search(names):
        return None
    if entity.domain == Platform.BINARY_SENSOR:
        is_leak = entity.device_class == "moisture" and not _RAIN.search(names)
        return Kind.LEAK if is_leak else None
    kind = _BY_DEVICE_CLASS.get(entity.device_class or "")
    if kind is Kind.WIND_SPEED and _GUST.search(names):
        kind = Kind.WIND_GUST
    if entity.device_class is None:
        if entity.unit in _UV_UNITS:
            kind = Kind.UV
        elif entity.unit == "°" and _WIND.search(names.replace("_", " ")):
            kind = Kind.WIND_DIR
    if kind is None:
        return None
    field = next(iter(FIELDS_BY_PLACE[kind].values())).format(n=1)
    return kind if accepts_unit(field, entity.unit) else None


def _is_rain_counter(entity: Entity) -> bool:
    """Only what Home Assistant knows to grow, then start again. A rolling total (the last hour)
    or an amount per report would be counted several times, or not at all."""
    return (
        entity.device_class == "precipitation"
        and entity.state_class == "total_increasing"
        and not entity.diagnostic
        and not _NOT_SENT.search(_names(entity))
        and accepts_unit("rain", entity.unit)
    )


def rain_gauges(entities: Iterable[Entity]) -> list[Rain]:
    """Each rain counter, with the rate of its device."""
    entities = list(entities)
    rates = {e.device_id: e for e in reversed(entities) if kind_of(e) is Kind.RAIN_RATE}
    return [
        Rain(entity, rates.get(entity.device_id), daily=None, kind="unknown")
        for entity in entities
        if _is_rain_counter(entity)
    ]


def suggest_place(entities: Iterable[Entity], names: str) -> Place | None:
    """A first guess for a device, from what it measures and its names; the user decides."""
    kinds = {kind_of(entity) for entity in entities}
    if kinds & {Kind.WIND_SPEED, Kind.WIND_DIR, Kind.SOLAR, Kind.UV, Kind.RAIN_RATE}:
        return Place.OUTDOOR
    if Kind.SOIL_MOISTURE in kinds:
        return Place.SOIL
    outdoor, indoor = (words.search(names.lower()) for words in (_OUTDOOR, _INDOOR))
    if bool(outdoor) == bool(indoor):
        return None
    return Place.OUTDOOR if outdoor else Place.INDOOR


def assign(placed: Iterable[tuple[Entity, Place]], taken: Mapping[str, str | None]) -> Assigned:
    """A field for each sensor. ``taken``: the fields in use, with the device of each; they are
    never moved, since a chart follows a channel."""
    used = dict(taken)
    sources: list[Source] = []
    left_out: list[Entity] = []
    for entity, place in placed:
        kind = kind_of(entity)
        template = FIELDS_BY_PLACE[kind].get(place) if kind else None
        field = _free_field(template, entity.device_id, used) if template else None
        if field is None:
            left_out.append(entity)
            continue
        used[field] = entity.device_id
        sources.append(Source(entity.id, field))
    return Assigned(tuple(sources), tuple(left_out))


def _free_field(template: str, device_id: str | None, used: Mapping[str, str | None]) -> str | None:
    """The channel where the device already is, else the first one nobody uses."""
    if "{n}" not in template:
        return None if template in used else template
    prefix = template.partition("{n}")[0]
    first_empty = None
    n = 1
    while (field := template.format(n=n)) in contract.FIELDS:
        on_channel = [
            device
            for other, device in used.items()
            if other == f"{prefix}{n}" or other.startswith(f"{prefix}{n}_")
        ]
        if on_channel and field not in used and set(on_channel) == {device_id}:
            return field
        if not on_channel and first_empty is None:
            first_empty = field
        n += 1
    return first_empty
