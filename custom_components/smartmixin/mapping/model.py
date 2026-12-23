"""The vocabulary of the mapping."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..builder import Source
from .entities import Entity


class Kind(StrEnum):
    """What a sensor measures."""

    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    PRESSURE = "pressure"
    WIND_SPEED = "wind_speed"
    WIND_GUST = "wind_gust"
    WIND_DIR = "wind_dir"
    SOLAR = "solar"
    ILLUMINANCE = "illuminance"
    UV = "uv"
    RAIN_RATE = "rain_rate"
    PM1 = "pm1"
    PM2_5 = "pm2_5"
    PM10 = "pm10"
    CO2 = "co2"
    SOIL_MOISTURE = "soil_moisture"
    LEAK = "leak"


class Place(StrEnum):
    """Where it is, which only the user knows. A pressure has no place, but a kind."""

    OUTDOOR = "outdoor"
    INDOOR = "indoor"  # beside the console: the station's own indoor sensor
    ROOM = "room"  # anywhere else: a numbered channel
    SOIL = "soil"
    PROBE = "probe"  # a pool, a freezer
    SEA_LEVEL = "sea_level"
    STATION = "station"


@dataclass(frozen=True)
class Rain:
    """A gauge. ``daily``: whether its counter starts again at midnight; None, ask."""

    counter: Entity
    rate: Entity | None
    daily: bool | None
    kind: str


@dataclass(frozen=True)
class Placeable:
    """A sensor to send once its place is known."""

    entity: Entity
    kind: Kind


@dataclass(frozen=True)
class Proposal:
    # Certain: from a brand whose sensors have known names.
    known: tuple[Source, ...]
    # The gauges found, the likeliest first. A station sends one.
    rain: tuple[Rain, ...]
    to_place: tuple[Placeable, ...]
    # Their field is taken, by another gateway.
    left_out: tuple[Entity, ...]


@dataclass(frozen=True)
class Assigned:
    sources: tuple[Source, ...]
    # Nothing to send there, or no channel left.
    left_out: tuple[Entity, ...]
