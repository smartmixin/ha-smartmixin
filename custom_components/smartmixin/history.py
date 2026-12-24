"""The past states of the station's entities, from Home Assistant's recorder."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Collection, Mapping
from typing import Final, NamedTuple

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.db_schema import RecorderRuns
from homeassistant.components.recorder.history import state_changes_during_period
from homeassistant.components.recorder.util import session_scope
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from .builder import Observation

# Read in pieces: ten days of a station are a million states.
WINDOW_S = 6 * 3600
# How far back to look for the last value of a counter that was away. Beyond, what it rose by
# meanwhile belongs to no known day.
LOOK_BACK_S = 24 * 3600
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
    # As the entities were at its start; only for the first one.
    before: list[Observation]
    seen: list[Observation]
    until: float


def _read(
    hass: HomeAssistant,
    entities: Mapping[str, str],
    counters: Collection[str],
    current: Mapping[str, Current],
    start: float,
    end: float,
    max_age_s: float,
    is_first: bool,
) -> Window:
    """In the recorder's executor. ``start`` excluded, ``end`` included."""
    # Its bounds are the other way round.
    after = dt_util.utc_from_timestamp(start + 0.0005)
    until = dt_util.utc_from_timestamp(end + 0.0005)
    before: list[Observation] = []
    # First what is away, for what is seen at the same time to come after it.
    seen = [
        Observation(at, entity, STATE_UNAVAILABLE, None)
        for at in _starts_of_home_assistant(hass, start, end)
        for entity in entities.values()
    ]
    fell_silent: list[Observation] = []
    for entity_id, now in current.items():
        # The recorder does not say when a value was said again. Many gauges only report rain.
        at = max(now.seen.at + max_age_s, start)
        if entity_id not in counters and at <= end and (at > start or is_first):
            fell_silent.append(Observation(at, now.seen.entity, STATE_UNAVAILABLE, None))

    def observation(entity_id: str, state: State) -> Observation:
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        return Observation(state.last_updated_timestamp, entities[entity_id], state.state, unit)

    for entity_id in entities:
        states = state_changes_during_period(
            hass, after, until, entity_id, include_start_time_state=is_first
        ).get(entity_id, [])
        at_start = [s for s in states if s.last_updated_timestamp <= after.timestamp()]
        seen += [
            observation(entity_id, s)
            for s in states
            if s.last_updated_timestamp > after.timestamp()
        ]
        if not is_first:
            continue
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
            if not known and (now := current.get(entity_id)) and now.since <= start:
                # Purged: it has not changed for longer than the recorder remembers.
                known = [now.seen._replace(at=now.since)]
        before += known
    seen += fell_silent
    seen.sort(key=lambda observation: observation.at)
    return Window(before, seen, end)


def _starts_of_home_assistant(hass: HomeAssistant, start: float, end: float) -> list[float]:
    """Nothing is known of an entity from there until it speaks."""
    with session_scope(hass=hass, read_only=True) as session:
        runs = (
            session.query(RecorderRuns.start)
            .filter(RecorderRuns.start > dt_util.utc_from_timestamp(start))
            .filter(RecorderRuns.start <= dt_util.utc_from_timestamp(end))
            .all()
        )
    # Kept in UTC, without saying so.
    return [run.start.replace(tzinfo=dt_util.UTC).timestamp() for run in runs]


def _is_number(state: str) -> bool:
    """Not ``unavailable``, nor the empty state of an entity that was removed."""
    try:
        return math.isfinite(float(state))
    except ValueError:
        return False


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
    entities were then. Raises what the database raises, and TimeoutError."""
    recorder = get_instance(hass)
    # What happened just now is still on its way to the database.
    async with asyncio.timeout(WRITTEN_TIMEOUT_S):
        await recorder.async_block_till_done()
    is_first = True
    while is_first or start < end:
        stop = max(start, min(start + WINDOW_S, end))
        oldest = recorder.states_manager.oldest_ts
        if is_first or oldest is None or stop >= oldest:
            yield await recorder.async_add_executor_job(
                _read, hass, entities, counters, current, start, stop, max_age_s, is_first
            )
        is_first = False
        start = stop
