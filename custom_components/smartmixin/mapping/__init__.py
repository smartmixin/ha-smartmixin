"""Which entity feeds which SmartMixin field.

``propose`` sorts the sensors of the chosen devices: known for certain, to be placed by the user,
rain gauges to choose from, and what is not sent, with the reason. ``decide`` turns the user's
answers into the sources to store. Both take the sources stored before, so that going through
the setup again with the same answers changes nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace

from ..builder import Source
from . import ecowitt, generic
from .decision import decide
from .entities import Entity, current_devices, entities_of_devices
from .model import (
    Conflict,
    Decision,
    Kind,
    NotSent,
    Place,
    Placeable,
    Proposal,
    Rain,
    Reason,
)
from .stored import CONF_SOURCES, follow_twins, sources_of

__all__ = [
    "CONF_SOURCES",
    "Conflict",
    "Decision",
    "Entity",
    "Kind",
    "NotSent",
    "Place",
    "Placeable",
    "Proposal",
    "Rain",
    "Reason",
    "current_devices",
    "decide",
    "entities_of_devices",
    "follow_twins",
    "propose",
    "sources_of",
]


def propose(
    entities: Iterable[Entity],
    *,
    metric: bool,
    device_names: Mapping[str, str] | None = None,
    stored: Iterable[Source] = (),
) -> Proposal:
    """``metric``: whether Home Assistant's unit system is."""
    entities, stored = list(entities), list(stored)
    holders = {source.field: source.entity for source in stored}
    gateways: dict[str | None, list[Entity]] = {}
    others: list[Entity] = []
    for entity in entities:
        if entity.platform == ecowitt.PLATFORM:
            gateways.setdefault(entity.device_id, []).append(entity)
        else:
            others.append(entity)
    rain: list[Rain] = []
    is_sure = True
    not_sent: list[NotSent] = []
    claims: dict[str, list[Entity]] = {}
    for with_twins in gateways.values():
        gateway = ecowitt.live(with_twins, metric=metric)
        gauges, is_sure = ecowitt.rain_gauges(gateway, holders.get("rain"))
        rain += gauges
        rates = {gauge.rate for gauge in gauges}
        for entity in gateway:
            key = ecowitt.key_of(entity)
            if field := ecowitt.field_of(key):
                claims.setdefault(field, []).append(entity)
            elif not (entity.diagnostic or ecowitt.rain_counter_of(key) or entity in rates):
                not_sent.append(NotSent(entity, Reason.NO_FIELD))
    known: list[Source] = []
    for field, claimants in claims.items():
        # Of two gateways, the one that gave it before.
        chosen = next((e for e in claimants if e.id == holders.get(field)), claimants[0])
        known.append(Source(chosen.id, field, daily=field in ecowitt.DAILY_FIELDS))
        not_sent += [NotSent(e, Reason.ALREADY_GIVEN) for e in claimants if e is not chosen]
    generic_gauges = generic.rain_gauges(others)
    rain += generic_gauges
    rates = {gauge.rate for gauge in generic_gauges}
    to_place, unusable = generic.to_place(
        others, device_names or {}, {source.entity: source.field for source in stored}
    )
    return Proposal(
        known=tuple(known),
        rain=tuple(rain),
        rain_is_sure=is_sure and len(gateways) < 2 and not generic_gauges,
        stored_rain=_stored_rain(rain, stored),
        to_place=tuple(item for item in to_place if item.entity not in rates),
        not_sent=(*not_sent, *unusable),
        entities={entity.id: entity for entity in entities},
    )


def _stored_rain(rain: Iterable[Rain], stored: Iterable[Source]) -> Rain | None:
    for source in stored:
        if source.field == "rain":
            for gauge in rain:
                if gauge.counter.id == source.entity:
                    daily = gauge.daily if gauge.daily is not None else source.daily
                    return replace(gauge, daily=daily)
    return None
