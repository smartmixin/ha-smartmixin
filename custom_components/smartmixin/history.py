"""The past states of the station's entities, from Home Assistant's recorder."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Mapping
from typing import NamedTuple

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.history import state_changes_during_period
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from .builder import Observation

# Read in pieces: ten days of a station are a million states.
WINDOW_S = 6 * 3600
# How far back to look for the last value of a counter that was away. Beyond, what it rose by
# meanwhile belongs to no known day.
LOOK_BACK_S = 24 * 3600


class Window(NamedTuple):
    # As the entities were at its start; only for the first one.
    before: list[Observation]
    seen: list[Observation]
    until: float


def _read(
    hass: HomeAssistant,
    entities: Mapping[str, str],
    counters: Collection[str],
    start: float,
    end: float,
    is_first: bool,
) -> Window:
    """In the recorder's executor. ``start`` excluded, ``end`` included."""
    # Its bounds are the other way round.
    after = dt_util.utc_from_timestamp(start + 0.0005)
    until = dt_util.utc_from_timestamp(end + 0.0005)
    before: list[Observation] = []
    seen: list[Observation] = []

    def observation(entity_id: str, state: State) -> Observation:
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        return Observation(state.last_updated_timestamp, entities[entity_id], state.state, unit)

    for entity_id in entities:
        states = state_changes_during_period(
            hass, after, until, entity_id, include_start_time_state=is_first
        ).get(entity_id, [])
        at_start = [s for s in states if s.last_updated_timestamp <= after.timestamp()]
        seen += [observation(entity_id, s) for s in states[len(at_start) :]]
        if entity_id in counters and is_first and not any(_is_usable(s) for s in at_start):
            earlier = state_changes_during_period(
                hass,
                dt_util.utc_from_timestamp(start - LOOK_BACK_S),
                after,
                entity_id,
            ).get(entity_id, [])
            at_start = [*[s for s in earlier if _is_usable(s)][-1:], *at_start]
        before += [observation(entity_id, state) for state in at_start]
    seen.sort(key=lambda observation: observation.at)
    return Window(before, seen, end)


def _is_usable(state: State) -> bool:
    return state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)


async def async_read(
    hass: HomeAssistant,
    entities: Mapping[str, str],
    counters: Collection[str],
    start: float,
    end: float,
) -> AsyncIterator[Window]:
    """What was seen after ``start`` and up to ``end``. ``entities``: the registry's id by
    entity_id. ``counters``: the entity_ids of those that count."""
    recorder = get_instance(hass)
    # What happened just now is still on its way to the database.
    await recorder.async_block_till_done()
    is_first = True
    while start < end:
        stop = min(start + WINDOW_S, end)
        oldest = recorder.states_manager.oldest_ts
        if is_first or oldest is None or stop >= oldest:
            yield await recorder.async_add_executor_job(
                _read, hass, entities, counters, start, stop, is_first
            )
        is_first = False
        start = stop
