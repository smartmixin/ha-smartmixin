"""Live uploads: the states of a station's entities into records, sent every minute or so.

One task does all the requests, one at a time. It first asks the server where the station
stands (``/state``), then sends what is built meanwhile. Whatever the server or the network
does, a record leaves the queue only once the server has it, or will never take it.

The recorder is the memory. After a restart of Home Assistant, or when the server could not be
reached for so long that the queue is full, the task starts again from what the server has: it
sends what the recorder kept since, then goes on with the live states.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from collections import deque
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Final
from zoneinfo import ZoneInfo

from homeassistant.components.recorder import is_entity_recorded
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    EventStateReportedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_entity_registry_updated_event,
    async_track_state_change_event,
    async_track_state_report_event,
)

from .api import Action, ActionKind, Outcome, ServerState, SmartMixinClient
from .builder import Observation, Record, RecordBuilder, Source, replay
from .contract import FIELDS
from .history import async_read
from .refusals import explain
from .repairs import clear_issues, set_issue
from .wire import encode_batches

_LOGGER = logging.getLogger(__name__)

# About eight hours of a station that reports every 15 seconds.
QUEUE_MAX = 2000
# States seen during a catch-up: beyond, the recorder again.
WAITING_MAX = 20_000
# A value not reported for longer is not the weather any more.
MAX_AGE_S: Final = 3600
BACKOFF_START_S: Final = 60
BACKOFF_MAX_S: Final = 1800
STATE_REFRESH_S: Final = 24 * 3600
STATE_RETRY_S: Final = 3600
CLOCK_TOLERANCE_S: Final = 300


def spread(entry_id: str, interval: int) -> int:
    """When in the interval this installation uploads: not all of them at once."""
    return int.from_bytes(hashlib.sha256(entry_id.encode()).digest()[:4]) % interval


class Uploader:
    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: SmartMixinClient,
        sources: Iterable[Source],
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._sources = list(sources)
        registry = er.async_get(hass)
        ids = {source.entity for source in self._sources}
        # By entity_id, the registry's id, which the sources use.
        self._entities = {
            entry.entity_id: entity for entity in ids if (entry := registry.async_get(entity))
        }
        self._missing = len(ids) - len(self._entities)
        counting = {s.entity for s in self._sources if FIELDS[s.field].shape == "increment"}
        self._counters = {i for i, entity in self._entities.items() if entity in counting}
        self._started_at = 0.0
        self._builder: RecordBuilder | None = None
        # What is seen while there is no builder yet.
        self._waiting: list[Observation] = []
        self._already_there: list[Observation] = []
        self._queue: deque[Record] = deque()
        self._is_full = False
        self._max_records = 0
        self._failures = 0
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._unsubscribe: list[CALLBACK_TYPE] = []

    # Listening, in the event loop

    @callback
    def start(self, state: ServerState) -> None:
        """Until the entry is unloaded. ``state``: what the server just said."""
        entity_ids = list(self._entities)
        self._unsubscribe = [
            async_track_state_change_event(self._hass, entity_ids, self._on_change),
            async_track_state_report_event(self._hass, entity_ids, self._on_report),
            async_track_entity_registry_updated_event(
                self._hass, entity_ids, self._on_registry_update
            ),
        ]
        self._entry.async_on_unload(self._stop)
        self._note("missing_entities", self._missing > 0, count=str(self._missing))
        not_kept = [i for i in entity_ids if not is_entity_recorded(self._hass, i)]
        self._note("not_recorded", bool(not_kept), entities=", ".join(sorted(not_kept)))
        self._entry.async_create_background_task(self._hass, self._async_run(state), "smartmixin")

    @callback
    def _stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._stop_timer()
        clear_issues(self._hass, self._entry)

    @callback
    def _note(self, issue: str, there: bool, **placeholders: str) -> None:
        set_issue(self._hass, self._entry, issue, there, **placeholders)

    def _observation(self, state: State, at: float) -> Observation:
        entity = self._entities[state.entity_id]
        return Observation(at, entity, state.state, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))

    @callback
    def _on_change(self, event: Event[EventStateChangedData]) -> None:
        state = event.data["new_state"]
        if state is None:
            entity = self._entities[event.data["entity_id"]]
            self._see(Observation(event.time_fired_timestamp, entity, STATE_UNAVAILABLE, None))
        else:
            self._see(self._observation(state, state.last_updated_timestamp))

    @callback
    def _on_report(self, event: Event[EventStateReportedData]) -> None:
        self._see(
            self._observation(event.data["new_state"], event.data["last_reported"].timestamp())
        )

    @callback
    def _on_registry_update(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """Renamed, or removed: start again with the entities as they are."""
        if event.data["action"] == "remove" or "entity_id" in event.data.get("changes", {}):
            self._hass.config_entries.async_schedule_reload(self._entry.entry_id)

    @callback
    def _see(self, seen: Observation) -> None:
        if self._builder is None:
            if len(self._waiting) < WAITING_MAX:
                self._waiting.append(seen)
            else:
                self._is_full = True
            return
        self._build(seen.at)
        self._builder.observe(seen)
        self._set_timer()

    @callback
    def _build(self, now: float) -> None:
        assert self._builder is not None
        # Strictly before, as in replay: what is seen when a record is due belongs to it.
        if self._builder.due is None or self._builder.due >= now:
            return
        record = self._builder.build(now)
        if record is not None:
            self._keep([record])
        self._note_units()

    @callback
    def _set_timer(self) -> None:
        if self._cancel_timer is not None or self._builder is None or self._builder.due is None:
            return

        @callback
        def fire(_: datetime) -> None:
            self._cancel_timer = None
            self._build(time.time())
            self._set_timer()

        # A little after, for the comparison above.
        delay = max(self._builder.due - time.time(), 0) + 0.1
        self._cancel_timer = async_call_later(self._hass, delay, fire)

    @callback
    def _stop_timer(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _keep(self, records: Iterable[Record]) -> None:
        for record in records:
            if len(self._queue) >= QUEUE_MAX:
                self._is_full = True
                return
            self._queue.append(record)

    @callback
    def _note_units(self) -> None:
        assert self._builder is not None
        ids = {entity: entity_id for entity_id, entity in self._entities.items()}
        wrong = {
            f"{ids[source.entity]} ({self._builder.wrong_units[source.field] or '-'})"
            for source in self._sources
            if source.field in self._builder.wrong_units
        }
        self._note("wrong_unit", bool(wrong), entities=", ".join(sorted(wrong)))

    # Sending, in the task

    async def _async_run(self, state: ServerState | None) -> None:
        self._start_over()
        while state is not None:
            self._note_state(state)
            self._note_success()
            self._max_records = state.max_records
            goes_on = await self._async_catch_up(state)
            if goes_on is None:
                goes_on = await self._async_send(state)
            state = await self._async_first_state() if goes_on else None
        self._stop_timer()
        self._builder = None
        self._entry.async_start_reauth(self._hass)

    @callback
    def _start_over(self) -> None:
        """Before asking the server: what is seen from now on waits for its answer."""
        self._stop_timer()
        self._builder = None
        self._queue.clear()
        self._is_full = False
        self._waiting = []
        self._started_at = time.time()
        self._already_there = [
            self._observation(state, state.last_reported_timestamp)
            for entity_id in self._entities
            if (state := self._hass.states.get(entity_id))
        ]

    async def _async_first_state(self) -> ServerState | None:
        """Where the station stands; None when its key is refused."""
        while True:
            self._start_over()
            outcome = await self._client.async_get_state()
            if outcome.state is not None or outcome.kind is ActionKind.REAUTH:
                return outcome.state
            await asyncio.sleep(self._wait_after(outcome))

    async def _async_catch_up(self, state: ServerState) -> bool | None:
        """Sends what the recorder kept since the last record the server has, then makes the
        builder of the live states, from where it stands. None: go on. Else as ``_async_drain``."""
        builder = RecordBuilder(
            self._sources,
            zone=ZoneInfo(self._hass.config.time_zone),
            previous_time=state.newest,
            floor_s=state.min_record_interval_s,
        )
        # A station that never uploaded has no gap: its history is another matter.
        if state.newest is not None and state.newest < self._started_at:
            async for window in async_read(
                self._hass, self._entities, self._counters, state.newest, self._started_at
            ):
                for seen in window.before:
                    builder.seed(seen)
                self._queue.extend(replay(builder, window.seen, window.until))
                if not self._queue:
                    continue
                stop = await self._async_drain(state)
                if stop is not None:
                    return stop
                await asyncio.sleep(state.min_post_interval_s)
        for seen in self._already_there:
            builder.catch_up_with(seen)
        builder.max_age_s = MAX_AGE_S
        self._keep(replay(builder, self._waiting, time.time()))
        self._waiting, self._already_there = [], []
        self._builder = builder
        self._set_timer()
        return None

    async def _async_send(self, state: ServerState) -> bool:
        """Sends the live records as they come, until ``_async_drain`` says to stop."""
        refresh_at = time.time() + STATE_REFRESH_S
        while True:
            await asyncio.sleep(self._until_next_upload(state.post_interval_s))
            if time.time() >= refresh_at:
                outcome = await self._client.async_get_state()
                if outcome.kind is ActionKind.REAUTH:
                    return False
                if outcome.state is None:
                    refresh_at = time.time() + STATE_RETRY_S
                else:
                    state = outcome.state
                    refresh_at = time.time() + STATE_REFRESH_S
                    self._note_state(state)
                    if self._builder is not None:
                        self._builder.floor_s = state.min_record_interval_s
            stop = await self._async_drain(state)
            if stop is not None:
                return stop

    async def _async_drain(self, state: ServerState) -> bool | None:
        """Sends the queue. None: done. True: start again from ``/state``. False: the key is
        refused."""
        while self._queue:
            action = await self._async_send_one()
            if action.kind is ActionKind.REAUTH:
                return False
            if action.kind is ActionKind.OK:
                if self._is_full:
                    return True
                await asyncio.sleep(state.min_post_interval_s if self._queue else 0)
                continue
            await asyncio.sleep(action.wait)
            if action.kind is ActionKind.BLOCK:
                return True
        return None

    def _until_next_upload(self, interval: int) -> float:
        return interval - (time.time() - spread(self._entry.entry_id, interval)) % interval

    async def _async_send_one(self) -> Action:
        """One request, with the oldest records. What to do next: OK to go on, REAUTH, or a
        wait."""
        body, batch = next(encode_batches(self._queue, max_records=self._max_records))
        outcome = await self._client.async_post(body)
        kind = outcome.kind
        if kind is ActionKind.SPLIT and len(batch) > 1:
            self._max_records = len(batch) // 2
            return Action(ActionKind.OK)
        if kind in (ActionKind.OK, ActionKind.SKIP, ActionKind.SPLIT):
            for _ in batch:
                self._queue.popleft()
            if kind is ActionKind.OK:
                self._note_success()
                self._note_counts(outcome.body or {})
            else:
                _LOGGER.warning(
                    "%s: SmartMixin refused %d records from %s (%s); they are not sent again",
                    self._entry.title,
                    len(batch),
                    datetime.fromtimestamp(batch[0].time).isoformat(sep=" "),
                    outcome.message or f"HTTP {outcome.status}",
                )
            return Action(ActionKind.OK)
        if kind is ActionKind.REAUTH:
            return outcome.action
        return Action(kind, self._wait_after(outcome))

    def _wait_after(self, outcome: Outcome) -> int:
        """How long to wait after a failure. Said in the log the first time only."""
        self._failures += 1
        text = explain(outcome).text
        for issue in ("other_software", "update_required"):
            self._note(issue, issue == text)
        if self._failures == 1:
            _LOGGER.warning(
                "%s: uploads to SmartMixin are waiting (%s); nothing is lost",
                self._entry.title,
                outcome.message or f"HTTP {outcome.status}",
            )
        if outcome.kind in (ActionKind.PAUSE, ActionKind.BLOCK):
            return outcome.wait
        backoff = min(BACKOFF_START_S * 2 ** min(self._failures - 1, 10), BACKOFF_MAX_S)
        return max(outcome.wait, int(backoff * random.uniform(1, 1.25)))

    @callback
    def _note_success(self) -> None:
        if self._failures:
            _LOGGER.info("%s: uploads to SmartMixin work again", self._entry.title)
        self._failures = 0
        for issue in ("other_software", "update_required"):
            self._note(issue, False)

    @callback
    def _note_state(self, state: ServerState) -> None:
        self._note("outdated", state.client_status == "outdated", latest=state.client_latest or "?")
        skew = abs(time.time() - state.server_time)
        self._note("clock", skew > CLOCK_TOLERANCE_S, minutes=str(round(skew / 60)))

    @callback
    def _note_counts(self, counts: Any) -> None:
        if counts.get("issues"):
            _LOGGER.debug("%s: values refused by SmartMixin: %s", self._entry.title, counts)
