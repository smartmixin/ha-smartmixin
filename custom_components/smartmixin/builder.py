"""Entity states into records: the same code for live states and for the recorder's.

A record is everything the station shows at one time. One is built when something changed or
was reported again: at once for a burst (a gateway updates all its entities together), and at
least ``floor_s`` after the previous one. It holds every state seen up to its time, and nothing
later: so it is possible to resume after any record, from the states as they were at its time.

Pure: no clock, no Home Assistant object. The caller feeds observations in time order and
builds when ``due``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Final, NamedTuple
from zoneinfo import ZoneInfo

from . import contract
from .convert import UnusableStateError, convert
from .counters import RAIN, STRIKES, Counter

# The changes of one update of a station arrive within this long.
BURST_S: Final = 2.0
# Within a record, the strongest gust counts, not the last.
_KEEP_THE_HIGHEST: Final = frozenset({"wind_gust"})


@dataclass(frozen=True)
class Source:
    """The entity (by its registry id) that feeds a field. ``daily``: a counter that starts
    again at local midnight. Not one that does so at another time of the day, whose total would
    be booked again after a night without Home Assistant."""

    entity: str
    field: str
    daily: bool = False


class Observation(NamedTuple):
    """An entity's state at a time (epoch seconds), as Home Assistant shows it."""

    at: float
    entity: str
    state: str
    unit: str | None


@dataclass(frozen=True)
class Record:
    time: int
    span_s: int
    fields: dict[str, float | int]

    def to_json(self) -> dict[str, Any]:
        return {"time": self.time, "span_s": self.span_s, "fields": self.fields}


class _Value(NamedTuple):
    value: float | int
    seen: float


class RecordBuilder:
    def __init__(
        self,
        sources: Iterable[Source],
        *,
        zone: ZoneInfo,
        previous_time: int | None = None,
        floor_s: int = contract.MIN_RECORD_INTERVAL_S,
        max_age_s: int | None = None,
    ) -> None:
        """``previous_time``: the station's last record, already sent. ``max_age_s``: leave out
        values not reported for longer, counters aside: many gauges only report when it rains.
        None for the recorder's states, whose ages the reader knows better. ``floor_s`` and
        ``max_age_s`` can be changed at any time."""
        self._sources: dict[str, list[Source]] = {}
        self._counters: dict[str, Counter] = {}
        fields: set[str] = set()
        for source in sources:
            if source.field not in contract.FIELDS or source.field in fields:
                raise ValueError(f"field {source.field} is unknown or has two sources")
            fields.add(source.field)
            self._sources.setdefault(source.entity, []).append(source)
            spec = contract.FIELDS[source.field]
            if spec.shape == "increment":
                self._counters[source.field] = Counter(
                    STRIKES if spec.integer else RAIN, daily=source.daily, zone=zone
                )
        self.floor_s = floor_s
        self.max_age_s = max_age_s
        self._previous_time = previous_time
        self._values: dict[str, _Value] = {}
        self._highest: dict[str, float | int] = {}
        # The counters read since the last record, and those that were away before.
        self._read: set[str] = set()
        self._away: set[str] = set()
        self._first_change: float | None = None
        self._last_change = 0.0
        # By field: a unit that does not fit it, for the user to correct.
        self.wrong_units: dict[str, str | None] = {}

    @property
    def previous_time(self) -> int | None:
        return self._previous_time

    @property
    def due(self) -> int | None:
        """When to build the next record; None while nothing changed."""
        if self._first_change is None:
            return None
        due = math.ceil(self._first_change + BURST_S)
        if self._previous_time is not None:
            due = max(due, self._previous_time + self.floor_s)
        return due

    def _take(self, seen: Observation) -> bool:
        """Whether the observation brought a usable value."""
        usable = False
        for source in self._sources.get(seen.entity, ()):
            field = source.field
            try:
                value = convert(field, seen.state, seen.unit)
            except UnusableStateError as error:
                self._leave(field)
                if error.wrong_unit:
                    self.wrong_units[field] = seen.unit
                continue
            self.wrong_units.pop(field, None)
            self._values[field] = _Value(value, seen.at)
            if field in _KEEP_THE_HIGHEST:
                self._highest[field] = max(value, self._highest.get(field, value))
            if field in self._counters:
                self._read.add(field)
            usable = True
        return usable

    def _leave(self, field: str) -> None:
        self._values.pop(field, None)
        if field in self._counters:
            self._away.add(field)

    def seed(self, *states: Observation) -> None:
        """The states as they were at ``previous_time``, however old: where counters start from.
        For a counter that was away then, first the last value it had."""
        for seen in states:
            if not self._take(seen):
                continue
            for source in self._sources[seen.entity]:
                if source.field in self._counters and source.field in self._values:
                    value = self._values[source.field].value
                    self._counters[source.field].advance(value, int(seen.at))
        self._highest.clear()
        self._read.clear()
        if self._previous_time is not None:
            for field in self._counters.keys() & self._values.keys():
                self._counters[field].hold(self._previous_time)

    def catch_up_with(self, now: Observation) -> None:
        """A state as it is, once the recorder's have been replayed. They are dated from their
        last change; this one says when the entity last spoke. It also counts when the recorder
        missed it, and one that the recorder does not keep starts here."""
        for source in self._sources.get(now.entity, ()):
            field = source.field
            try:
                value = convert(field, now.state, now.unit)
            except UnusableStateError:
                self._leave(field)
                continue
            former = self._values.get(field)
            self._values[field] = _Value(value, now.at)
            counter = self._counters.get(field)
            if counter is None:
                continue
            if not counter.has_started:
                counter.advance(value, int(now.at))
                self._away.discard(field)
            elif former is None or former.value != value:
                self._read.add(field)  # to book with the next record

    def observe(self, seen: Observation) -> None:
        if self._take(seen):
            if self._first_change is None:
                self._first_change = seen.at
            self._last_change = seen.at

    def build(self, now: float) -> Record | None:
        """The record that is due, or None."""
        due = self.due
        if due is None or now < due:
            return None
        previous = self._previous_time
        time = math.ceil(self._last_change)
        if previous is None:
            span = self.floor_s
        else:
            time = max(time, previous + self.floor_s)
            span = min(time - previous, contract.SPAN_S_MAX)
        fields: dict[str, float | int] = {}
        for field in contract.FIELDS:
            take = self._amount if field in self._counters else self._reading
            value = take(field, time)
            if value is not None:
                fields[field] = value
        self._first_change = None
        self._highest.clear()
        self._read.clear()
        if fields or previous is None:
            # Even without a field: the first reading of a counter, where its next amount starts.
            self._previous_time = time
        return Record(time, span, fields) if fields else None

    def _reading(self, field: str, time: int) -> float | int | None:
        if field in self._highest:
            return self._highest[field]
        current = self._values.get(field)
        if current is None:
            return None
        if self.max_age_s is not None and time - current.seen > self.max_age_s:
            return None
        return current.value

    def _amount(self, field: str, time: int) -> float | int | None:
        current = self._values.get(field)
        if current is None:
            return None  # away: neither rain nor no rain
        counter = self._counters[field]
        # Judged when it is read, not when another sensor makes a record: an old reading would
        # confirm a reset, or start a new day, all by itself.
        if field not in self._read:
            amount = counter.hold(time)
        else:
            if field not in self._away:
                # There all along, if silent: what it rose by is new.
                counter.hold(time)
            self._away.discard(field)
            amount = counter.advance(current.value, time)
        if amount is not None and contract.FIELDS[field].integer:
            return int(amount)
        return amount


def replay(
    builder: RecordBuilder, observations: Iterable[Observation], until: float
) -> Iterator[Record]:
    """The records of past observations, in time order. What is not due by ``until`` stays in
    the builder, for the live observations that follow."""
    for seen in observations:
        # Strictly before: a state seen just when a record is due belongs to it.
        if builder.due is not None and builder.due < seen.at:
            record = builder.build(seen.at)
            if record is not None:
                yield record
        builder.observe(seen)
    record = builder.build(until)
    if record is not None:
        yield record
