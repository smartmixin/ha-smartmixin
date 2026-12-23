"""The vocabulary of the mapping."""

from __future__ import annotations

from collections.abc import Mapping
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
    WIND_GUST_DIR = "wind_gust_dir"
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

    OUTDOOR = "outdoor"  # public on SmartMixin; the others are not
    INDOOR = "indoor"  # beside the console: the station's own indoor sensor
    ROOM = "room"  # anywhere else: a numbered channel
    SOIL = "soil"
    PROBE = "probe"  # a pool, a freezer
    SEA_LEVEL = "sea_level"
    STATION = "station"


class Reason(StrEnum):
    """Why a sensor of the weather is not sent."""

    # A rolling total (the last hour) or an amount per report: counted wrong, or twice.
    RAIN_NOT_A_COUNTER = "rain_not_a_counter"
    # An average, an extreme, a computed temperature.
    NOT_A_MEASURE = "not_a_measure"
    WRONG_UNIT = "wrong_unit"
    # SmartMixin has nowhere to put it.
    NO_FIELD = "no_field"
    # Another sensor already gives it.
    ALREADY_GIVEN = "already_given"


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
    # What a form shows first: the former answer, else a guess, else nothing.
    stored: Place | None
    guess: Place | None


@dataclass(frozen=True)
class NotSent:
    entity: Entity
    reason: Reason


@dataclass(frozen=True)
class Proposal:
    # Certain: from a brand whose sensors have known names.
    known: tuple[Source, ...]
    # The gauges found. A station sends one: the first when ``rain_is_sure``, else ask.
    rain: tuple[Rain, ...]
    rain_is_sure: bool
    # The former choice, with the answer given then.
    stored_rain: Rain | None
    to_place: tuple[Placeable, ...]
    not_sent: tuple[NotSent, ...]
    # All those the proposal is about, by id.
    entities: Mapping[str, Entity]


@dataclass(frozen=True)
class Conflict:
    """Several sensors for one field: the user has to choose."""

    field: str
    entities: tuple[Entity, ...]


@dataclass(frozen=True)
class Decision:
    """What to store, once there is no conflict."""

    sources: tuple[Source, ...]
    conflicts: tuple[Conflict, ...]
    # Nothing to send at the place given, no channel left, or another sensor chosen.
    left_out: tuple[Entity, ...]
