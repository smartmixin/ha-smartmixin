"""Sensors of any brand, by what Home Assistant says they measure. Never sent without the user:
nothing says for certain where a sensor is, and outdoor measures are public."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from homeassistant.const import Platform

from ..convert import accepts_unit
from .entities import Entity
from .model import Kind, NotSent, Place, Placeable, Rain, Reason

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
        # Some brands call the moisture of the soil a humidity.
        Place.SOIL: "soil_{n}_moisture_pct",
    },
    Kind.PRESSURE: {
        Place.SEA_LEVEL: "pressure_sea_level",
        Place.STATION: "pressure_station",
    },
    Kind.WIND_SPEED: {Place.OUTDOOR: "wind_speed"},
    Kind.WIND_GUST: {Place.OUTDOOR: "wind_gust"},
    Kind.WIND_DIR: {Place.OUTDOOR: "wind_dir"},
    Kind.WIND_GUST_DIR: {Place.OUTDOOR: "wind_gust_dir"},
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
# What only an outdoor station has. Not the light or the UV: a motion sensor has them too.
_OUTDOOR_KINDS: Final = frozenset(
    {
        Kind.WIND_SPEED,
        Kind.WIND_GUST,
        Kind.WIND_DIR,
        Kind.WIND_GUST_DIR,
        Kind.SOLAR,
        Kind.RAIN_RATE,
    }
)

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
DEVICE_CLASSES: Final = (*_BY_DEVICE_CLASS, "precipitation")
_UV_UNITS: Final = frozenset({"UV index", "Index", "index", "UV", "UVI"})


def _words(text: str) -> re.Pattern[str]:
    """Any of these words, separated by ``|``, in what ``_text_of`` returns."""
    return re.compile(rf"\b(?:{text})\b")


# Integrations name their sensors in English; the user may have named those of MQTT or ESPHome.
_NOT_A_MEASURE: Final = _words(
    # Over a period.
    r"(?:1|3|6|12|24|48|72) ?h(?:rs?|ours?)?|hourly|last|heures?|derniere?s?|stunden?|letzten?"
    r"|avg|average|mean(?! sea)|moyenne?|durchschnitt|max|maximum|min|minimum|highest|lowest"
    r"|high|low|normal|yesterday|hier|gestern|forecast|prevision|vorhersage|trend"
    # Computed, or wished for.
    r"|dew ?point|(?:point de )?rosee|taupunkt|feels|feeling|ressentie?|gefuhlte|real ?feel"
    r"|heat ?index|(?:wind ?)?chill|humidex|apparent|wet ?bulb|vpd|vapou?r|lull|target|setpoint"
)
_GUST: Final = _words(r"gusts?|windgust|windgustdir|rafales?|(?:wind)?boen?|racha")
_WIND: Final = _words(r"wind|winddir|vent")
_RAIN: Final = _words(r"rain|raining|raindrops?|pluie|regen|lluvia|pioggia")
_OUTDOOR: Final = _words(
    r"outdoors?|outside|exterior|exterieure?|garden|jardin|balcony|balcon|terrace|terrasse|draussen"
    r"|aussen|garten"
)
_INDOOR: Final = _words(r"indoors?|inside|interior|interieure?|innen|drinnen")
_SOIL: Final = _words(r"soil|ground|sol|boden|erde|suelo")
_NUMBERED: Final = _words(r"[a-z]*\d+")
# Names of what is measured that hold a digit.
_FORMULAS: Final = _words(r"pm ?(?:1|2 5|25|4|10)|co ?2")
_MEASURED: Final = _words(
    r"(?:air|relative|rel) ?|temperature?|temperatura|temp|humidity|humidite|humedad|hum"
    r"|(?:luft)?feuchtigkeit|(?:boden)?feuchte|moisture|humidite|uv|index|light|illuminance"
    r"|luminosity|brightness|lux|carbon dioxide|sensor|capteur"
)
_TODAY: Final = _words(r"today|daily|day|jour|jours|aujourd|heute|tag")
# Counters by how long they run, the longest first.
_LONG_COUNTERS: Final = tuple(
    _words(text)
    for text in (
        r"total|lifetime|gesamt",
        r"year|yearly|annual|annee|annuel(?:le)?|jahr",
        r"month|monthly|mois|mensuel(?:le)?|monat",
        r"week|weekly|semaine|woche",
    )
)


def _plain(text: str) -> str:
    """Lower case, without accents, words separated by one space."""
    letters = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(c for c in letters if not unicodedata.combining(c)).replace("ß", "ss")
    return " ".join(re.findall(r"[^\W_]+", plain))


def _text_of(entity: Entity) -> str:
    """The integration's words for the sensor. Not the user's: Max's bedroom is not a maximum.
    Nor the addresses in unique ids: in ``00:15:8d``, ``8d`` is not eight days."""
    identifiers = " ".join(
        word for word in _plain(entity.unique_id).split() if not re.fullmatch(r"[0-9a-fx]+", word)
    )
    names = (_plain(entity.original_name or ""), _plain(entity.translation_key or ""))
    return " | ".join((*names, identifiers))


def read(entity: Entity) -> Kind | Reason | None:
    """What the entity measures, or why it cannot be sent; None when it is no such sensor."""
    if entity.diagnostic:
        return None
    text = _text_of(entity)
    if entity.domain == Platform.BINARY_SENSOR:
        is_leak = entity.device_class == "moisture" and not _RAIN.search(text)
        return Kind.LEAK if is_leak else None
    if entity.device_class == "precipitation":
        return None if _is_rain_counter(entity) else Reason.RAIN_NOT_A_COUNTER
    kind = _BY_DEVICE_CLASS.get(entity.device_class or "")
    if entity.device_class is None:
        if entity.unit in _UV_UNITS:
            kind = Kind.UV
        elif entity.unit == "°" and (_WIND.search(text) or _GUST.search(text)):
            kind = Kind.WIND_DIR
    if kind is None:
        return None
    if _NOT_A_MEASURE.search(text):
        return Reason.NOT_A_MEASURE
    if _GUST.search(text):
        kind = {Kind.WIND_SPEED: Kind.WIND_GUST, Kind.WIND_DIR: Kind.WIND_GUST_DIR}.get(kind, kind)
    field = next(iter(FIELDS_BY_PLACE[kind].values())).format(n=1)
    return kind if accepts_unit(field, entity.unit) else Reason.WRONG_UNIT


def _is_rain_counter(entity: Entity) -> bool:
    """Only what Home Assistant knows to grow, then start again."""
    return (
        entity.device_class == "precipitation"
        and entity.state_class == "total_increasing"
        and not entity.diagnostic
        and not _NOT_A_MEASURE.search(_text_of(entity))
        and accepts_unit("rain", entity.unit)
    )


def rain_gauges(entities: Iterable[Entity]) -> list[Rain]:
    """The rain counters: those that run for the longest first, as less is lost after a time
    without Home Assistant. With the rate of their device, when it has just one."""
    entities = list(entities)
    rates = defaultdict(list)
    for entity in entities:
        if read(entity) is Kind.RAIN_RATE:
            rates[entity.device_id].append(entity)
    ranked: list[tuple[int, Rain]] = []
    for entity in entities:
        if not _is_rain_counter(entity):
            continue
        text = _text_of(entity)
        rank = next((i for i, words in enumerate(_LONG_COUNTERS) if words.search(text)), None)
        if _TODAY.search(text) or rank is None:
            # Not surely at midnight: some gateways start their day at 21:00, or at 9:00.
            rank, daily = len(_LONG_COUNTERS), None
        else:
            daily = False
        of_device = rates[entity.device_id] if entity.device_id else []
        rate = of_device[0] if len(of_device) == 1 else None
        ranked.append((rank, Rain(entity, rate, daily=daily, kind="unknown")))
    return [rain for _, rain in sorted(ranked, key=lambda item: item[0])]


def guess_place(
    entity: Entity, kind: Kind, siblings: Iterable[Kind], device_name: str = ""
) -> Place | None:
    """What the form shows first. The rest of the device, and its name, only count for a sensor
    whose own name says nothing: ``Console temperature`` is part of a device that also measures
    the wind, and one click would make it public."""
    if kind is Kind.PRESSURE:
        return None
    if kind is Kind.SOIL_MOISTURE:
        return Place.SOIL
    if kind in _OUTDOOR_KINDS:
        return Place.OUTDOOR
    own = f"{_plain(entity.original_name or '')} {_plain(entity.translation_key or '')}"
    own = _FORMULAS.sub(" ", own)
    siblings = set(siblings)
    place = _place_in(own)
    if _SOIL.search(own):
        place = Place.SOIL
    elif place is None and _NUMBERED.search(own):
        place = Place.ROOM
    elif place is None and not _MEASURED.sub("", own).strip():
        if Kind.SOIL_MOISTURE in siblings:
            place = Place.SOIL
        elif siblings & _OUTDOOR_KINDS:
            place = Place.OUTDOOR
        else:
            place = _place_in(_plain(device_name))
    return place if place in FIELDS_BY_PLACE[kind] else None


def _place_in(text: str) -> Place | None:
    outdoor, indoor = _OUTDOOR.search(text), _INDOOR.search(text)
    if bool(outdoor) == bool(indoor):
        return None
    return Place.OUTDOOR if outdoor else Place.INDOOR


def _stored_place(kind: Kind, field: str | None) -> Place | None:
    for place, template in FIELDS_BY_PLACE[kind].items():
        if field is not None and (field == template or channel_in(template, field) is not None):
            return place
    return None


def to_place(
    entities: Sequence[Entity], device_names: Mapping[str, str], stored: Mapping[str, str]
) -> tuple[list[Placeable], list[NotSent]]:
    """``stored``: the fields of a former choice, by entity id."""
    kinds = {entity.id: read(entity) for entity in entities}
    placeable: list[Placeable] = []
    not_sent: list[NotSent] = []
    for entity in entities:
        kind = kinds[entity.id]
        if isinstance(kind, Reason):
            not_sent.append(NotSent(entity, kind))
        elif kind is not None:
            siblings = [
                other_kind
                for other in entities
                if entity.device_id is not None
                and other.device_id == entity.device_id
                and isinstance(other_kind := kinds[other.id], Kind)
            ]
            name = device_names.get(entity.device_id or "", "")
            guess = guess_place(entity, kind, siblings, name)
            former = _stored_place(kind, stored.get(entity.id))
            placeable.append(Placeable(entity, kind, stored=former, guess=guess))
    return placeable, not_sent


def channel_in(template: str, field: str | None) -> int | None:
    """The channel of a field, when it is one of the template's."""
    match = re.fullmatch(re.escape(template).replace(r"\{n\}", r"(\d+)"), field or "")
    return int(match.group(1)) if match and match.groups() else None


def name_without_measure(entity: Entity) -> str:
    """``Cellar`` for ``Cellar temperature`` and for ``Cellar humidity``."""
    return " ".join(_MEASURED.sub("", _plain(entity.original_name or "")).split())
