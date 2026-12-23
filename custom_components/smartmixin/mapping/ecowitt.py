"""Ecowitt gateways, through Home Assistant's ``ecowitt`` integration.

Its entities carry the names of the Ecowitt protocol, which the SmartMixin backend reads too
(apps/providers/push/adapters/ecowitt.py): the same names go to the same fields, so a station
keeps its series whichever way it uploads. Nothing to ask, except which gauge when there are two.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Final

from ..convert import UnusableStateError, convert
from .entities import Entity
from .model import Rain

PLATFORM: Final = "ecowitt"

# On a metric Home Assistant, the integration computes metric twins of the protocol's names.
_METRIC_NAMES: Final = tuple(
    (re.compile(pattern), name)
    for pattern, name in (
        (r"(temp(?:in|\d+)?)c", r"\1f"),
        (r"(tf_(?:ch\d+|co2))c", r"\1"),
        (r"(barom(?:abs|rel))hpa", r"\1in"),
        (r"(wind(?:speed|gust))kmh", r"\1mph"),
        (r"(\w+rain)mm", r"\1in"),
        (r"rainratemm", "rainratein"),
        (r"(\w+_piezo)mm", r"\1"),
        (r"lightning_mi", "lightning"),
    )
)
# The names whose entity exists in one unit system only.
_METRIC_ONLY: Final = re.compile(
    r"temp(?:in|\d+)?c|tf_(?:ch\d+|co2)c|barom(?:abs|rel)hpa|wind(?:speed|gust)kmh"
    r"|\w+rainmm|rainratemm|\w+_piezomm|lightning"
)
_US_ONLY: Final = re.compile(
    r"temp(?:in|\d+)?f|tf_(?:ch\d+|co2)|barom(?:abs|rel)in|wind(?:speed|gust)mph"
    r"|\w+rainin|rainratein|[^s\W]\w*_piezo|lightning_mi"
)

_FIELDS: Final[dict[str, str]] = {
    "tempf": "temperature",
    "humidity": "humidity",
    "baromrelin": "pressure_sea_level",
    "baromabsin": "pressure_station",
    "windspeedmph": "wind_speed",
    "windgustmph": "wind_gust",
    "winddir": "wind_dir",
    "solarradiation": "solar_radiation",
    "uv": "uv",
    "tempinf": "indoor_temperature",
    "humidityin": "indoor_humidity",
    "co2in": "indoor_co2",
    # The WH45 / WH46 air quality sensor.
    "co2": "aqi_combo_co2",
    "pm1_co2": "aqi_combo_pm1_0",
    "pm25_co2": "aqi_combo_pm2_5",
    "pm4_co2": "aqi_combo_pm4_0",
    "pm10_co2": "aqi_combo_pm10_0",
    "tf_co2": "aqi_combo_temperature",
    "humi_co2": "aqi_combo_humidity",
    # The WH57: its strikes since midnight, its last strike.
    "lightning_num": "lightning_strike_count",
    "lightning": "lightning_last_distance",
    "lightning_time": "lightning_last_time",
    **{f"temp{n}f": f"temp_humidity_{n}_temperature" for n in range(1, 9)},
    **{f"humidity{n}": f"temp_humidity_{n}_humidity" for n in range(1, 9)},
    # The WN34 probes: in soil, or in water.
    **{f"tf_ch{n}": f"probe_{n}_temperature" for n in range(1, 9)},
    **{f"soilmoisture{n}": f"soil_{n}_moisture_pct" for n in range(1, 17)},
    **{f"leafwetness_ch{n}": f"leaf_{n}_wetness_pct" for n in range(1, 9)},
    **{f"pm25_ch{n}": f"pm25_{n}" for n in range(1, 5)},
    **{f"leak_ch{n}": f"leak_{n}" for n in range(1, 5)},
}
DAILY_FIELDS: Final = frozenset({"lightning_strike_count"})

# By gauge: its rate, and its counters from the one that starts again least often (after a time
# without Home Assistant, less is lost). The event total last: it holds, then starts again.
_GAUGES: Final[dict[str, tuple[str, dict[str, str]]]] = {
    "bucket": (
        "rainratein",
        {
            "totalrainin": "total",
            "yearlyrainin": "year",
            "monthlyrainin": "month",
            "weeklyrainin": "week",
            "dailyrainin": "daily",
            "eventrainin": "event",
        },
    ),
    "piezo": (
        "rrain_piezo",
        {
            "yrain_piezo": "year",
            "mrain_piezo": "month",
            "wrain_piezo": "week",
            "drain_piezo": "daily",
            "erain_piezo": "event",
        },
    ),
}


def key_of(entity: Entity) -> str:
    """The integration's name for the sensor: its unique id is ``<gateway>-<name>``."""
    return entity.unique_id.rpartition("-")[2]


def is_fed(key: str, *, metric: bool) -> bool:
    """Whether the integration makes this entity in this unit system."""
    return not (_US_ONLY if metric else _METRIC_ONLY).fullmatch(key)


def live(entities: Iterable[Entity], *, metric: bool) -> list[Entity]:
    """One entity for each sensor of a gateway. After a change of Home Assistant's units, the
    integration makes new ones when it starts again; the former stay, and never change again."""
    by_name: dict[str, list[Entity]] = {}
    for entity in entities:
        by_name.setdefault(protocol_name(key_of(entity)), []).append(entity)
    return [
        max(twins, key=lambda e: (e.value is not None, is_fed(key_of(e), metric=metric)))
        for twins in by_name.values()
    ]


def protocol_name(key: str) -> str:
    for pattern, name in _METRIC_NAMES:
        if match := pattern.fullmatch(key):
            return match.expand(name)
    return key


def field_of(key: str) -> str | None:
    return _FIELDS.get(protocol_name(key))


def rain_counter_of(key: str) -> tuple[str, str] | None:
    """``(gauge, period)`` of a rain counter."""
    name = protocol_name(key)
    for gauge, (_, counters) in _GAUGES.items():
        if name in counters:
            return gauge, counters[name]
    return None


def _millimetres(entity: Entity | None) -> float | None:
    if entity is None or entity.value is None:
        return None
    try:
        return convert("rain", entity.value, entity.unit)
    except UnusableStateError:
        return None


def _piezo_first(by_name: dict[str, Entity]) -> bool | None:
    """Whether the piezo gauge is the real one of the two; None when nothing says so yet.

    The rule of the backend's Ecowitt uploads (``_gauge_hint``): a console without a bucket
    still sends one, at 0 or drifting by a few millimetres a year."""
    bucket_year = _millimetres(by_name.get("yearlyrainin"))
    piezo_year = _millimetres(by_name.get("yrain_piezo"))
    if bucket_year is None or piezo_year is None:
        return None
    event = _millimetres(by_name.get("erain_piezo"))
    if piezo_year == 0 or (event is not None and event > piezo_year):
        return False  # nothing in it, or broken
    return bucket_year < 5 or (bucket_year < 20 and bucket_year < 0.1 * piezo_year)


def rain_gauges(entities: Iterable[Entity], stored: str | None) -> tuple[list[Rain], bool]:
    """The gauges of one gateway, and whether the first is the one to send. ``stored``: the
    counter chosen before, which stays as long as it says something."""
    by_name = {protocol_name(key_of(entity)): entity for entity in entities}
    gauges = []
    is_sure = True
    for kind, (rate, counters) in _GAUGES.items():
        names = [name for name in counters if name in by_name]
        if not names:
            continue
        # One without a value may be a leftover of an older firmware.
        heard = [name for name in names if by_name[name].value is not None]
        former = [name for name in heard or names if by_name[name].id == stored]
        name = (former or heard or names)[0]
        is_sure = is_sure and bool(former or heard or len(names) == 1)
        daily = counters[name] == "daily"
        gauges.append(Rain(by_name[name], by_name.get(rate), daily=daily, kind=kind))
    if len(gauges) < 2:
        return gauges, is_sure
    piezo_first = _piezo_first(by_name)
    if piezo_first:
        gauges.reverse()
    return gauges, is_sure and piezo_first is not None
