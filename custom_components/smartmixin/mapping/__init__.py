"""Which entity feeds which SmartMixin field.

``propose`` sorts the sensors of the chosen devices: known for certain, to be placed by the user,
rain gauges to choose from, and what is not sent, with the reason. ``decide`` turns the user's
answers into the sources to store. Both take the sources stored before, so that going through
the setup again moves nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from ..builder import Source
from . import ecowitt, generic
from .entities import Entity, entities_of_devices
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

__all__ = [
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
    "decide",
    "entities_of_devices",
    "propose",
]


def propose(
    entities: Iterable[Entity],
    *,
    metric: bool,
    device_names: Mapping[str, str] | None = None,
    stored: Iterable[Source] = (),
) -> Proposal:
    """``metric``: whether Home Assistant's unit system is."""
    entities = list(entities)
    ids = {entity.id for entity in entities}
    holders = {source.field: source.entity for source in stored if source.entity in ids}
    gateways: dict[str | None, list[Entity]] = {}
    others: list[Entity] = []
    for entity in entities:
        if entity.platform != ecowitt.PLATFORM:
            others.append(entity)
        elif ecowitt.is_fed(ecowitt.key_of(entity), metric=metric):
            gateways.setdefault(entity.device_id, []).append(entity)
    known: dict[str, Source] = {}
    rain: list[Rain] = []
    is_sure = True
    not_sent: list[NotSent] = []
    claims: dict[str, list[Entity]] = {}
    for gateway in gateways.values():
        gauges, first_is_sure = ecowitt.rain_gauges(gateway)
        rain += gauges
        is_sure = is_sure and first_is_sure
        rates = {gauge.rate for gauge in gauges}
        for entity in gateway:
            key = ecowitt.key_of(entity)
            if field := ecowitt.field_of(key):
                claims.setdefault(field, []).append(entity)
            elif not (entity.diagnostic or ecowitt.rain_counter_of(key) or entity in rates):
                not_sent.append(NotSent(entity, Reason.NO_FIELD))
    for field, claimants in claims.items():
        holder = holders.get(field)
        chosen = next((e for e in claimants if e.id == holder), None)
        if chosen is None and holder is None:
            chosen = claimants[0]
        if chosen is not None:
            known[field] = Source(chosen.id, field, daily=field in ecowitt.DAILY_FIELDS)
        not_sent += [NotSent(e, Reason.ALREADY_GIVEN) for e in claimants if e is not chosen]
    generic_gauges = generic.rain_gauges(others)
    is_sure = is_sure and len(gateways) < 2 and not generic_gauges
    rain += generic_gauges
    rates = {gauge.rate for gauge in generic_gauges}
    to_place, unusable = generic.to_place(others, device_names or {})
    return Proposal(
        known=tuple(known.values()),
        rain=tuple(rain),
        rain_is_sure=is_sure,
        to_place=tuple(item for item in to_place if item.entity not in rates),
        not_sent=(*not_sent, *unusable),
    )


def decide(
    proposal: Proposal,
    places: Mapping[str, Place],
    rain: Rain | None = None,
    *,
    daily: bool | None = None,
    stored: Iterable[Source] = (),
) -> Decision:
    """``places``: by entity id; a sensor without one is not sent. ``daily``: the user's answer
    for a gauge that does not say whether its counter starts again at midnight."""
    given = list(proposal.known)
    if rain is not None:
        is_daily = rain.daily if rain.daily is not None else daily
        if is_daily is None:
            raise ValueError("daily is not known for this gauge")
        given.append(Source(rain.counter.id, "rain", daily=is_daily))
        if rain.rate is not None:
            given.append(Source(rain.rate.id, "rain_rate"))
    placed = [
        (item, places[item.entity.id]) for item in proposal.to_place if item.entity.id in places
    ]
    decision = generic.assign(
        placed,
        held={source.field: source.entity for source in given},
        stored={source.field: source.entity for source in stored},
    )
    return Decision((*given, *decision.sources), decision.conflicts, decision.left_out)
