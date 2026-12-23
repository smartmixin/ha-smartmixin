"""Which entity feeds which SmartMixin field.

``propose`` sorts the sensors of the chosen devices: known for certain, to be placed by the user
(``assign`` then gives each its field), rain gauges to choose from. No entity is sent unless it
is in what the user confirmed.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..builder import Source
from . import ecowitt, generic
from .entities import Entity, entities_of_devices
from .generic import assign, suggest_place
from .model import Assigned, Kind, Place, Placeable, Proposal, Rain

__all__ = [
    "Assigned",
    "Entity",
    "Kind",
    "Place",
    "Placeable",
    "Proposal",
    "Rain",
    "assign",
    "entities_of_devices",
    "propose",
    "rain_sources",
    "suggest_place",
]


def propose(entities: Iterable[Entity]) -> Proposal:
    entities = list(entities)
    known: dict[str, Source] = {}
    left_out: list[Entity] = []
    gateways: dict[str | None, list[Entity]] = {}
    for entity in entities:
        if entity.platform != ecowitt.PLATFORM:
            continue
        gateways.setdefault(entity.device_id, []).append(entity)
        field = ecowitt.field_of(ecowitt.key_of(entity))
        if field is None:
            continue
        if field in known:
            left_out.append(entity)
        else:
            known[field] = Source(entity.id, field, daily=field in ecowitt.DAILY_FIELDS)
    others = [e for e in entities if e.platform != ecowitt.PLATFORM]
    rain = [gauge for gateway in gateways.values() for gauge in ecowitt.rain_gauges(gateway)]
    rain += generic.rain_gauges(others)
    with_a_gauge = {gauge.rate for gauge in rain}
    to_place = [
        Placeable(entity, kind)
        for entity in others
        if entity not in with_a_gauge and (kind := generic.kind_of(entity)) is not None
    ]
    return Proposal(tuple(known.values()), tuple(rain), tuple(to_place), tuple(left_out))


def rain_sources(rain: Rain, daily: bool | None = None) -> list[Source]:
    """The chosen gauge. ``daily``: the user's answer, when the gauge does not say."""
    daily = rain.daily if rain.daily is not None else daily
    if daily is None:
        raise ValueError("daily is not known for this gauge")
    sources = [Source(rain.counter.id, "rain", daily=daily)]
    if rain.rate is not None:
        sources.append(Source(rain.rate.id, "rain_rate"))
    return sources
