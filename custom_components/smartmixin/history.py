"""The past states of the station's entities, from Home Assistant's recorder."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, NamedTuple

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.db_schema import RecorderRuns, States, StatesMeta
from homeassistant.components.recorder.history import state_changes_during_period
from homeassistant.components.recorder.models import process_timestamp
from homeassistant.components.recorder.util import session_scope
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from .builder import Observation
from .hours import last_total

# Read in pieces: ten days of a station are a million states.
WINDOW_S = 6 * 3600
# How far back to look for the last value of a counter that was away. Beyond, what it rose by
# meanwhile belongs to no known day.
LOOK_BACK_S = 24 * 3600
# How far back to follow a counter, for what it shows next to be judged as if it had been followed
# all along: a dropout, a reset not confirmed yet, a level that wavers.
COUNTERS_BEFORE_S = 6 * 3600
# When one of its commits fails, the recorder forgets those who wait for it. Long enough for
# Home Assistant to finish starting: it writes nothing before.
WRITTEN_TIMEOUT_S: Final = 600


class Current(NamedTuple):
    """An entity as Home Assistant shows it now."""

    # Dated from when the entity last spoke, the same value or not.
    seen: Observation
    # Since when it has this value.
    since: float


class Window(NamedTuple):
    # As the entities were at its start, and what the counters showed before; only for the first
    # one.
    before: list[Observation]
    seen: list[Observation]
    until: float


@dataclass
class _Gap:
    """What is read, window after window."""

    entities: Mapping[str, str]
    counters: Collection[str]
    current: Mapping[str, Current]
    end: float
    max_age_s: float
    # When Home Assistant started meanwhile.
    starts: Sequence[float] = ()
    # When each entity had last spoken, by the end of the former window.
    spoke_at: dict[str, float] = field(default_factory=dict)


def _read(hass: HomeAssistant, gap: _Gap, start: float, end: float, is_first: bool) -> Window:
    """In the recorder's executor. ``start`` excluded, ``end`` included."""
    entities, counters = gap.entities, gap.counters
    if is_first:
        gap.starts = _starts_of_home_assistant(hass, start, gap.end)
    # Its bounds are the other way round.
    after = dt_util.utc_from_timestamp(start + 0.0005)
    until = dt_util.utc_from_timestamp(end + 0.0005)
    before: list[Observation] = []
    # First what is away, for what is seen at the same time to come after it.
    seen = [
        Observation(at, entity, STATE_UNAVAILABLE, None)
        for at in gap.starts
        if start < at <= end
        for entity in entities.values()
    ]
    fell_silent: list[Observation] = []

    def observation(entity_id: str, state: State) -> Observation:
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        return Observation(state.last_updated_timestamp, entities[entity_id], state.state, unit)

    for entity_id in entities:
        states = state_changes_during_period(
            hass, after, until, entity_id, include_start_time_state=is_first
        ).get(entity_id, [])
        at_start = [s for s in states if s.last_updated_timestamp <= after.timestamp()]
        later = [s for s in states if s.last_updated_timestamp > after.timestamp()]
        seen += [observation(entity_id, s) for s in later]
        if entity_id not in counters:  # many gauges only report rain
            if is_first and (spoke_at := _spoke_before(hass, entity_id, after)) is not None:
                gap.spoke_at[entity_id] = spoke_at
            fell_silent += [
                Observation(max(at, start), entities[entity_id], STATE_UNAVAILABLE, None)
                for at in _silences(hass, gap, entity_id, later, until)
                if at <= end and (at > start or is_first)
            ]
        if not is_first:
            continue
        if entity_id in counters:
            at_start = state_changes_during_period(
                hass, dt_util.utc_from_timestamp(start - COUNTERS_BEFORE_S), after, entity_id
            ).get(entity_id, [])
        known = [observation(entity_id, state) for state in at_start]
        if entity_id in counters and not any(_is_number(o.state) for o in known):
            earlier = state_changes_during_period(
                hass,
                dt_util.utc_from_timestamp(start - LOOK_BACK_S),
                after,
                entity_id,
            ).get(entity_id, [])
            known = [
                *[observation(entity_id, s) for s in earlier if _is_number(s.state)][-1:],
                *known,
            ]
            if not known and (now := gap.current.get(entity_id)) and now.since <= start:
                # Purged: it has not changed for longer than the recorder remembers.
                known = [now.seen._replace(at=now.since)]
            if not known and (total := last_total(hass, entity_id, entities[entity_id], start)):
                # Purged too, and it has changed since.
                known = [total]
        before += known
    seen += fell_silent
    seen.sort(key=lambda observation: observation.at)
    return Window(before, seen, end)


def _silences(
    hass: HomeAssistant, gap: _Gap, entity_id: str, states: Sequence[State], until: datetime
) -> Iterator[float]:
    """From when an entity had said nothing for too long, each time, until it spoke again."""
    changes = sorted((s.last_updated_timestamp, s.last_reported_timestamp) for s in states)
    spoke_at = gap.spoke_at.get(entity_id)
    if changes:
        gap.spoke_at[entity_id] = changes[-1][1]
    if until.timestamp() < gap.end:
        # The recorder says when a value was last said once there is another one.
        following = state_changes_during_period(
            hass, until, None, entity_id, limit=1, include_start_time_state=False
        ).get(entity_id, [])
        changes += [(s.last_updated_timestamp, s.last_reported_timestamp) for s in following]
    for at, reported_at in changes:
        if (
            spoke_at is not None
            and at - spoke_at > gap.max_age_s
            # Before a stop of Home Assistant, it does not say.
            and not any(spoke_at < stop <= at for stop in gap.starts)
        ):
            yield spoke_at + gap.max_age_s
        spoke_at = reported_at
    if now := gap.current.get(entity_id):
        yield now.seen.at + gap.max_age_s


def _spoke_before(hass: HomeAssistant, entity_id: str, at: datetime) -> float | None:
    """When an entity had last spoken: of the state at a given time, ``history`` says neither
    when it changed nor when it was said again."""
    with session_scope(hass=hass, read_only=True) as session:
        row = (
            session.query(States.last_updated_ts, States.last_reported_ts)
            .join(StatesMeta, States.metadata_id == StatesMeta.metadata_id)
            .filter(StatesMeta.entity_id == entity_id, States.last_updated_ts < at.timestamp())
            .order_by(States.last_updated_ts.desc())
            .first()
        )
    # The latter only once another state has come, and when it differs.
    return None if row is None else row.last_reported_ts or row.last_updated_ts


def _starts_of_home_assistant(hass: HomeAssistant, start: float, end: float) -> list[float]:
    """Nothing is known of an entity from there until it speaks."""
    with session_scope(hass=hass, read_only=True) as session:
        runs = (
            session.query(RecorderRuns.start)
            .filter(RecorderRuns.start > dt_util.utc_from_timestamp(start))
            .filter(RecorderRuns.start <= dt_util.utc_from_timestamp(end))
            .all()
        )
    # In UTC without saying so, or in the time zone of the database's server.
    return [process_timestamp(run.start).timestamp() for run in runs]


def _is_number(state: str) -> bool:
    """Not ``unavailable``, nor the empty state of an entity that was removed."""
    try:
        return math.isfinite(float(state))
    except ValueError:
        return False


def is_converting(hass: HomeAssistant) -> bool:
    """After an update of Home Assistant, its database may keep the recorder busy for hours."""
    return bool(get_instance(hass).migration_in_progress)


def oldest_state(hass: HomeAssistant) -> float | None:
    """From when the recorder has the details."""
    return get_instance(hass).states_manager.oldest_ts


async def async_written(hass: HomeAssistant) -> None:
    """Waits for what happened just now, still on its way to the database. Raises TimeoutError."""
    async with asyncio.timeout(WRITTEN_TIMEOUT_S):
        await get_instance(hass).async_block_till_done()


async def async_read_window(
    hass: HomeAssistant,
    entities: Mapping[str, str],
    counters: Collection[str],
    current: Mapping[str, Current],
    start: float,
    end: float,
    now: float,
    max_age_s: float,
) -> Window:
    """One window of the past, by itself. As ``async_read``, with ``current`` at ``now``."""
    gap = _Gap(entities, counters, current, now, max_age_s)
    return await get_instance(hass).async_add_executor_job(_read, hass, gap, start, end, True)


async def async_read(
    hass: HomeAssistant,
    entities: Mapping[str, str],
    counters: Collection[str],
    current: Mapping[str, Current],
    start: float,
    end: float,
    max_age_s: float,
) -> AsyncIterator[Window]:
    """What was seen after ``start`` and up to ``end``. ``entities``: the registry's id by
    entity_id. ``counters``: the entity_ids of those that count; the others are away once they
    have said nothing for ``max_age_s``. With a clock behind ``start``, still says how the
    entities were then. After ``async_written``. Raises what the database raises."""
    recorder = get_instance(hass)
    gap = _Gap(entities, counters, current, end, max_age_s)
    is_first = True
    while is_first or start < end:
        stop = max(start, min(start + WINDOW_S, end))
        oldest = recorder.states_manager.oldest_ts
        if is_first or oldest is None or stop >= oldest:
            yield await recorder.async_add_executor_job(_read, hass, gap, start, stop, is_first)
        is_first = False
        start = stop
