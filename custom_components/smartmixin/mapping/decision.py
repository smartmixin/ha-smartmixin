"""The user's answers into a field for each sensor."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Hashable, Iterable, Mapping
from typing import Final

from .. import contract
from ..builder import Source
from .entities import Entity
from .generic import FIELDS_BY_PLACE, channel_in, name_without_measure
from .model import Conflict, Decision, Kind, Place, Placeable, Proposal, Rain

_ORDER: Final = {field: index for index, field in enumerate(contract.FIELDS)}


def _family(template: str) -> str:
    """``temp_humidity_{n}_temperature`` and ``temp_humidity_{n}_humidity`` share channels."""
    return template.partition("{n}")[0]


_KINDS_IN_FAMILY: Final[dict[str, frozenset[Kind]]] = {
    _family(template): frozenset(
        kind
        for kind, places in FIELDS_BY_PLACE.items()
        if any(_family(other) == _family(template) for other in places.values())
    )
    for places in FIELDS_BY_PLACE.values()
    for template in places.values()
    if "{n}" in template
}


def decide(
    proposal: Proposal,
    places: Mapping[str, Place],
    rain: Rain | None = None,
    *,
    daily: bool | None = None,
    chosen: Mapping[str, str] | None = None,
    stored: Iterable[Source] = (),
) -> Decision:
    """``places``: by entity id; a sensor without one is not sent. ``daily``: the user's answer
    for a gauge that does not say whether its counter starts again at midnight. ``chosen``: the
    answers to the conflicts of a former call, an entity id by field.

    A sensor keeps the channel it has in ``stored`` while it stays at such a place, since a
    chart follows a channel. The channels of the others are free again."""
    chosen = chosen or {}
    given = [*proposal.known, *_rain_sources(rain, daily)]
    is_daily = {source.field: source.daily for source in given}
    stored_fields = {source.entity: source.field for source in stored}
    placed = [
        (item, FIELDS_BY_PLACE[item.kind].get(places[item.entity.id]))
        for item in proposal.to_place
        if item.entity.id in places
    ]
    fields: dict[str, Entity] = {}
    left_out: list[Entity] = [item.entity for item, template in placed if template is None]

    # The channels already chosen come first, before those of a gateway.
    channels: dict[Hashable, int] = {}
    to_number: list[tuple[Placeable, str]] = []
    for item, template in placed:
        if template is None or "{n}" not in template:
            continue
        n = channel_in(template, stored_fields.get(item.entity.id))
        if n is None or template.format(n=n) in fields:
            to_number.append((item, template))
            continue
        fields[template.format(n=n)] = item.entity
        channels.setdefault(_group(item, template, proposal), n)

    claims: dict[str, list[Entity]] = {}
    for source in given:
        entity = proposal.entities[source.entity]
        if source.field in fields:
            left_out.append(entity)
        else:
            claims.setdefault(source.field, []).append(entity)
    for item, template in placed:
        if template is not None and "{n}" not in template:
            claims.setdefault(template, []).append(item.entity)

    for item, template in to_number:
        used = fields.keys() | claims.keys()
        group = _group(item, template, proposal)
        n = channels.get(group)
        if n is None or template.format(n=n) in used:
            n = _empty_channel(template, used)
        if n is None or template.format(n=n) not in contract.FIELDS:
            left_out.append(item.entity)
            continue
        channels.setdefault(group, n)
        fields[template.format(n=n)] = item.entity

    conflicts = []
    for field, entities in sorted(claims.items(), key=lambda claim: _ORDER[claim[0]]):
        answer = [entity for entity in entities if entity.id == chosen.get(field)]
        winners = answer or entities
        if len(winners) > 1:
            conflicts.append(Conflict(field, tuple(entities)))
            continue
        fields[field] = winners[0]
        left_out += [entity for entity in entities if entity is not winners[0]]
    return Decision(
        tuple(
            Source(fields[field].id, field, daily=is_daily.get(field, False))
            for field in contract.FIELDS
            if field in fields
        ),
        tuple(conflicts),
        tuple(left_out),
    )


def _rain_sources(rain: Rain | None, daily: bool | None) -> list[Source]:
    if rain is None:
        return []
    is_daily = rain.daily if rain.daily is not None else daily
    if is_daily is None:
        raise ValueError("daily is not known for this gauge")
    sources = [Source(rain.counter.id, "rain", daily=is_daily)]
    if rain.rate is not None:
        sources.append(Source(rain.rate.id, "rain_rate"))
    return sources


def _group(item: Placeable, template: str, proposal: Proposal) -> Hashable:
    """Sensors that share a channel: the temperature and the humidity of one device. When it
    has several of a kind, placed or not, those with the same name but for what they measure."""
    family, entity = _family(template), item.entity
    if entity.device_id is None:
        return family, entity.id
    count = Counter(
        other.kind for other in proposal.to_place if other.entity.device_id == entity.device_id
    )
    if all(count[kind] < 2 for kind in _KINDS_IN_FAMILY[family]):
        return family, entity.device_id
    return family, entity.device_id, name_without_measure(entity) or entity.id


def _empty_channel(template: str, used: Iterable[str]) -> int | None:
    """The first channel nobody uses, for any of its fields."""
    channel = re.compile(rf"{re.escape(_family(template))}(\d+)(?:_|$)")
    busy = {int(match.group(1)) for field in used if (match := channel.match(field))}
    n = 1
    while template.format(n=n) in contract.FIELDS:
        if n not in busy:
            return n
        n += 1
    return None
