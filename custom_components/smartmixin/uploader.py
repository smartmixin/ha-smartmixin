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
from collections.abc import AsyncIterator, Iterable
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
from .const import CONF_PAST_READINGS
from .contract import FIELDS
from .history import Current, async_read, async_written, is_converting, oldest_state
from .hours import async_hours, async_read_hours
from .mapping import follow_twins, sources_of
from .past import async_read_before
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
TIMER_MAX_S: Final = 60
# A gateway's new entities come one after the other.
NEW_ENTITIES_S: Final = 10
# Failures of the database in a row before it is the user's business.
ERRORS_BEFORE_ISSUE: Final = 3
# The past is sent in requests that take less than this, for the live ones to leave in time.
BEFORE_REQUEST_S: Final = 10
BEFORE_RECORDS: Final = 100


def spread(entry_id: str, interval: int) -> int:
    """When in the interval this installation uploads: not all of them at once."""
    return int.from_bytes(hashlib.sha256(entry_id.encode()).digest()[:4]) % interval


def _backoff(failures: int) -> int:
    """Less and less often, and not all installations at once."""
    wait = min(BACKOFF_START_S * 2 ** min(failures - 1, 10), BACKOFF_MAX_S)
    return int(wait * random.uniform(1, 1.25))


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
        self._current: dict[str, Current] = {}
        self._queue: deque[Record] = deque()
        # Of the past, the most recent first.
        self._past: AsyncIterator[list[Record]] | None = None
        self._is_past_unread = False
        self._reading: asyncio.Task[list[Record]] | None = None
        self._before: deque[Record] = deque()
        self._before_records = BEFORE_RECORDS
        self._before_failures = 0
        self._before_at = 0.0
        self._is_full = False
        self._max_records = 0
        self._failures = 0
        self._is_post_refused = False
        self._errors = 0
        self._clock_is_wrong = False
        self._noted_units: dict[str, str | None] = {}
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._cancel_new_entities: CALLBACK_TYPE | None = None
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
            self._hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._on_new_entity),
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
        if self._cancel_new_entities is not None:
            self._cancel_new_entities()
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
    def _on_new_entity(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """After a change of Home Assistant's units, an Ecowitt gateway gets new entities when
        it first speaks: long after the setup, which only found the former ones."""
        if event.data["action"] != "create" or self._cancel_new_entities is not None:
            return

        @callback
        def look(_: datetime) -> None:
            self._cancel_new_entities = None
            if follow_twins(self._hass, sources_of(self._entry.options)) != self._sources:
                self._hass.config_entries.async_schedule_reload(self._entry.entry_id)

        self._cancel_new_entities = async_call_later(self._hass, NEW_ENTITIES_S, look)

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
        self._note_units()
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

    @callback
    def _set_timer(self) -> None:
        if self._cancel_timer is not None or self._builder is None or self._builder.due is None:
            return

        @callback
        def fire(_: datetime) -> None:
            self._cancel_timer = None
            self._build(time.time())
            self._set_timer()

        # A little after, for the comparison above. Looked at again soon: the clock may be
        # corrected meanwhile.
        delay = min(max(self._builder.due - time.time(), 0), TIMER_MAX_S) + 0.1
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
        if self._builder.wrong_units == self._noted_units:
            return
        self._noted_units = dict(self._builder.wrong_units)
        ids = {entity: entity_id for entity_id, entity in self._entities.items()}
        wrong = {
            f"{ids[source.entity]} ({self._builder.wrong_units[source.field] or '-'})"
            for source in self._sources
            if source.field in self._builder.wrong_units
        }
        self._note("wrong_unit", bool(wrong), entities=", ".join(sorted(wrong)))

    # Sending, in the task

    async def _async_run(self, first: ServerState) -> None:
        self._start_over()
        state: ServerState | None = first
        while True:
            try:
                if state is None:
                    state = await self._async_first_state()
                if state is None or not await self._async_upload(state):
                    break
            except Exception as error:  # noqa: BLE001
                # The database, most likely. Not on to the live states: the server takes nothing
                # older than its last record, and the gap would stay.
                await asyncio.sleep(self._wait_after_error(error))
            state = None
        self._stop_timer()
        self._forget_the_past()
        self._builder = None
        self._entry.async_start_reauth(self._hass)

    async def _async_upload(self, state: ServerState) -> bool:
        """From where the server stands, for as long as it goes well. Whether to start again
        from ``/state``, or the key is refused."""
        self._note_state(state)
        self._note_success()
        self._max_records = state.max_records
        goes_on = await self._async_catch_up(state)
        if goes_on is None:
            goes_on = await self._async_send(state)
        return goes_on

    @callback
    def _start_over(self) -> None:
        """Before asking the server: what is seen from now on waits for its answer."""
        self._stop_timer()
        self._forget_the_past()
        self._builder = None
        self._queue.clear()
        self._is_full = False
        self._waiting = []
        self._started_at = time.time()
        self._current = self._now()

    @callback
    def _now(self) -> dict[str, Current]:
        return {
            entity_id: Current(
                self._observation(state, state.last_reported_timestamp),
                state.last_updated_timestamp,
            )
            for entity_id in self._entities
            if (state := self._hass.states.get(entity_id))
        }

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
        start = self._start_of_catch_up(state)
        previous = None if state.newest is None else max(state.newest, int(start))
        await async_written(self._hass)
        # More than once: it takes minutes, and the recorder may forget a day of details meanwhile.
        while hours := await async_hours(self._hass, self._entities, start, self._started_at):
            async for records in async_read_hours(
                self._hass, self._entities, self._sources, *hours
            ):
                self._queue.extend(records)
                previous = records[-1].time
                stop = await self._async_send_past(state)
                if stop is not None:
                    return stop
            start = hours.end
        if previous is None:
            # Nothing before, not even how the entities were.
            start = max(start, (oldest_state(self._hass) or self._started_at) - 1)
        builder = RecordBuilder(
            self._sources,
            zone=ZoneInfo(self._hass.config.time_zone),
            previous_time=previous,
            floor_s=state.min_record_interval_s,
        )
        async for window in async_read(
            self._hass,
            self._entities,
            self._counters,
            self._current,
            start,
            self._started_at,
            MAX_AGE_S,
        ):
            if window.before:
                # The first one only: later, the builder holds a record that is not due yet.
                builder.seed(*window.before)
            for record in replay(builder, window.seen, window.until):
                self._queue.append(record)
                if len(self._queue) % 100 == 0:
                    await asyncio.sleep(0)  # let the rest of Home Assistant work
            stop = await self._async_send_past(state)
            if stop is not None:
                return stop
        for entity_id, entity in self._entities.items():
            now = self._current.get(entity_id)
            away = Observation(self._started_at, entity, STATE_UNAVAILABLE, None)
            builder.catch_up_with(now.seen if now else away)
        builder.max_age_s = MAX_AGE_S
        self._keep(replay(builder, self._waiting, time.time()))
        self._waiting, self._current = [], {}
        self._builder = builder
        self._note_units()
        self._set_timer()
        self._note("history", False)
        return None

    def _start_of_catch_up(self, state: ServerState) -> float:
        start = max(state.newest or 0, self._start_of_the_past(state))
        if self._entry.options.get(CONF_PAST_READINGS):
            return start
        # Not what happened before the user added the station, even when it has older readings.
        # The clock may have been ahead then.
        return max(start, min(self._entry.created_at.timestamp(), self._started_at))

    def _start_of_the_past(self, state: ServerState) -> float:
        days = state.backfill_max_days
        return 0 if days is None else self._started_at - days * 24 * 3600

    async def _async_send_past(self, state: ServerState) -> bool | None:
        """A piece of the past, then a pause. As ``_async_drain``."""
        if not self._queue:
            return None
        stop = await self._async_drain(state)
        if stop is None:
            await asyncio.sleep(state.min_post_interval_s)
        return stop

    async def _async_send(self, state: ServerState) -> bool:
        """Sends the live records as they come, until ``_async_drain`` says to stop."""
        assert self._builder is not None
        self._look_before(state)
        # Not the time of the day, which may be corrected meanwhile.
        refreshed_at = time.monotonic()
        refresh_s = STATE_RETRY_S if self._clock_is_wrong else STATE_REFRESH_S
        while True:
            next_at = time.monotonic() + self._until_next_upload(state.post_interval_s)
            if not await self._async_send_before(state, next_at):
                return False
            await asyncio.sleep(max(next_at - time.monotonic(), 0))
            latest = max(time.time(), state.newest or 0) + CLOCK_TOLERANCE_S
            if (self._builder.previous_time or 0) > latest:
                # The clock was ahead, and went back: nothing would be due until then.
                return True
            if time.monotonic() - refreshed_at >= refresh_s:
                outcome = await self._client.async_get_state()
                if outcome.kind is ActionKind.REAUTH:
                    return False
                refreshed_at, refresh_s = time.monotonic(), STATE_RETRY_S
                if outcome.state is not None:
                    state = outcome.state
                    self._note_state(state)
                    if not self._clock_is_wrong:
                        refresh_s = STATE_REFRESH_S
                    self._max_records = state.max_records
                    self._builder.floor_s = state.min_record_interval_s
                    if self._is_past_unread:
                        self._look_before(state)
            stop = await self._async_drain(state)
            if stop is not None:
                return stop

    @callback
    def _forget_the_past(self) -> None:
        self._before.clear()
        self._past = None
        self._is_past_unread = False
        if self._reading is not None:
            self._reading.cancel()
            self._reading = None

    @callback
    def _look_before(self, state: ServerState) -> None:
        """What came before the oldest record that the server has, if the user wants it."""
        self._forget_the_past()
        if state.oldest is None or not self._entry.options.get(CONF_PAST_READINGS):
            return
        self._past = async_read_before(
            self._hass,
            self._entities,
            self._sources,
            self._counters,
            self._now(),
            oldest=state.oldest,
            start=self._start_of_the_past(state),
            now=self._started_at,
            floor_s=state.min_record_interval_s,
            max_age_s=MAX_AGE_S,
        )

    async def _async_send_before(self, state: ServerState, until: float) -> bool:
        """Sends some of the past while there is nothing else to do. False: the key is refused.
        Whatever else happens to it, the live uploads go on: they come first, and say what is
        wrong."""
        while not self._failures and (self._before or await self._async_read_more(until)):
            at = max(self._before_at, time.monotonic() + state.min_post_interval_s)
            if at >= until:
                break
            await asyncio.sleep(at - time.monotonic())
            if not await self._async_send_one_before():
                return False
        return True

    async def _async_read_more(self, until: float) -> bool:
        """Whether there is more to send by then. The database may be slow: what it reads is for
        the next time."""
        if self._past is None:
            return False
        if self._reading is None:

            async def read(past: AsyncIterator[list[Record]]) -> list[Record]:
                return await anext(past, [])

            self._reading = self._entry.async_create_background_task(
                self._hass, read(self._past), "smartmixin past"
            )
        await asyncio.wait({self._reading}, timeout=max(until - time.monotonic(), 0))
        if not self._reading.done():
            return False
        reading, self._reading = self._reading, None
        try:
            self._before.extend(reading.result())
        except Exception:
            # Tried again once the server has said where it stands, or at the next start.
            self._is_past_unread = True
            _LOGGER.exception("%s: the past readings cannot be read", self._entry.title)
        if not self._before:
            self._past = None
        return bool(self._before)

    async def _async_send_one_before(self) -> bool:
        """One request of the past, as large as the connection takes in a few seconds. False:
        the key is refused."""
        size = min(self._before_records, self._max_records)
        body, batch = next(encode_batches(self._before, max_records=size))
        began = time.monotonic()
        outcome = await self._client.async_post(body)
        took = time.monotonic() - began
        kind = outcome.kind
        if kind is ActionKind.REAUTH:
            return False
        is_too_large = kind is ActionKind.SPLIT and len(batch) > 1
        if kind in (ActionKind.OK, ActionKind.SKIP) or (
            kind is ActionKind.SPLIT and outcome.code and not is_too_large
        ):
            for _ in batch:
                self._before.popleft()
            if kind is not ActionKind.OK:
                self._say_refused(batch, outcome)
            self._before_failures = 0
            if took > BEFORE_REQUEST_S:
                self._before_records = max(len(batch) // 2, 1)
            elif took < BEFORE_REQUEST_S / 4 and len(batch) == size:
                self._before_records = 2 * size
            return True
        self._before_records = max(len(batch) // 2, 1)
        if is_too_large and outcome.code:
            return True
        self._before_failures += 1
        wait = max(outcome.wait, _backoff(self._before_failures))
        self._before_at = time.monotonic() + wait
        _LOGGER.debug("%s: the past waits %d s (%s)", self._entry.title, wait, outcome.message)
        return True

    def _say_refused(self, batch: list[Record], outcome: Outcome) -> None:
        _LOGGER.warning(
            "%s: SmartMixin refused %d records from %s (%s); they are not sent again",
            self._entry.title,
            len(batch),
            datetime.fromtimestamp(min(r.time for r in batch)).isoformat(sep=" "),
            outcome.message or f"HTTP {outcome.status}",
        )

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
        if outcome.code == "future_timestamp":
            # This computer's clock is wrong, not the weather. The recorder keeps it.
            return Action(ActionKind.BLOCK, self._wait_after(outcome, is_post=True))
        if kind is ActionKind.SPLIT and outcome.code is None:
            # A proxy on the way: our server says why.
            return Action(ActionKind.BACKOFF, self._wait_after(outcome, is_post=True))
        if kind in (ActionKind.OK, ActionKind.SKIP, ActionKind.SPLIT):
            for _ in batch:
                self._queue.popleft()
            if kind is ActionKind.OK:
                self._note_success(is_post=True)
                self._note_counts(outcome.body or {})
            else:
                self._say_refused(batch, outcome)
            return Action(ActionKind.OK)
        if kind is ActionKind.REAUTH:
            return outcome.action
        return Action(kind, self._wait_after(outcome, is_post=True))

    def _wait_after(self, outcome: Outcome, *, is_post: bool = False) -> int:
        """How long to wait after a failure. Said in the log the first time only."""
        self._failures += 1
        self._is_post_refused |= is_post
        text = explain(outcome).text
        for issue in ("other_software", "update_required"):
            self._note(issue, issue == text)
        if self._failures == 1:
            _LOGGER.warning(
                "%s: uploads to SmartMixin are waiting (%s); what Home Assistant records "
                "meanwhile is sent afterwards",
                self._entry.title,
                outcome.message or f"HTTP {outcome.status}",
            )
        if outcome.kind in (ActionKind.PAUSE, ActionKind.BLOCK):
            return outcome.wait
        return max(outcome.wait, _backoff(self._failures))

    def _wait_after_error(self, error: Exception) -> int:
        self._stop_timer()
        self._builder = None
        self._errors += 1
        if self._errors == 1:
            _LOGGER.error(
                "%s: uploads to SmartMixin stopped; they start again by themselves",
                self._entry.title,
                exc_info=error,
            )
        if self._errors >= ERRORS_BEFORE_ISSUE and not is_converting(self._hass):
            self._note("history", True, error=type(error).__name__)
        return _backoff(self._errors)

    @callback
    def _note_success(self, *, is_post: bool = False) -> None:
        """``/state`` may well answer while the uploads are refused."""
        for issue in ("other_software", "update_required"):
            self._note(issue, False)
        if self._is_post_refused and not is_post:
            return
        if self._failures:
            _LOGGER.info("%s: uploads to SmartMixin work again", self._entry.title)
        self._failures = 0
        self._is_post_refused = False
        if is_post:
            self._errors = 0

    @callback
    def _note_state(self, state: ServerState) -> None:
        self._note("outdated", state.client_status == "outdated", latest=state.client_latest or "?")
        skew = abs(time.time() - state.server_time)
        self._clock_is_wrong = skew > CLOCK_TOLERANCE_S
        self._note("clock", self._clock_is_wrong, minutes=str(round(skew / 60)))

    @callback
    def _note_counts(self, counts: Any) -> None:
        if counts.get("issues"):
            _LOGGER.debug("%s: values refused by SmartMixin: %s", self._entry.title, counts)
