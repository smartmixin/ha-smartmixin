"""Entity states into records: the same code for live states and for the recorder's.

A record is everything the station shows at one time. One is built when something changed or
was reported again: at once for a burst (a gateway updates all its entities together), and at
least ``floor_s`` after the previous one. Counters are read at each record, not at each change:
the recorder only keeps changes, and a rain counter that did not move for three days was not
away for three days.

Pure: no clock, no Home Assistant object. The caller feeds observations in time order and
builds when ``due``.
"""

from __future__ import annotations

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
    again every day, as opposed to later or never."""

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
        values not reported for longer; not for the recorder, which does not keep reports."""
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
        self._previous_time = previous_time
        self._floor_s = floor_s
        self._max_age_s = max_age_s
        self._values: dict[str, _Value] = {}
        self._highest: dict[str, float | int] = {}
        self._first_change: float | None = None
        self._last_change = 0.0
        # By entity: the unit that does not fit its field, for the user to correct.
        self.wrong_units: dict[str, str | None] = {}

    @property
    def due(self) -> float | None:
        """When to build the next record; None while nothing changed."""
        if self._first_change is None:
            return None
        due = self._first_change + BURST_S
        if self._previous_time is not None:
            due = max(due, self._previous_time + self._floor_s)
        return due

    def _take(self, seen: Observation) -> bool:
        """Whether the observation brought a usable value."""
        usable = False
        for source in self._sources.get(seen.entity, ()):
            try:
                value = convert(source.field, seen.state, seen.unit)
            except UnusableStateError as error:
                self._values.pop(source.field, None)
                if error.wrong_unit:
                    self.wrong_units[seen.entity] = seen.unit
                continue
            self.wrong_units.pop(seen.entity, None)
            self._values[source.field] = _Value(value, seen.at)
            if source.field in _KEEP_THE_HIGHEST:
                self._highest[source.field] = max(value, self._highest.get(source.field, value))
            usable = True
        return usable

    def seed(self, seen: Observation) -> None:
        """A value as it was at ``previous_time``: where counters start from."""
        if not self._take(seen):
            return
        self._highest.clear()
        for source in self._sources[seen.entity]:
            if source.field in self._counters:
                self._counters[source.field].advance(self._values[source.field].value, int(seen.at))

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
        time = int(self._last_change)
        if previous is None:
            span = self._floor_s
        else:
            time = max(time, previous + self._floor_s)
            span = min(time - previous, contract.SPAN_S_MAX)
        fields: dict[str, float | int] = {}
        for field in contract.FIELDS:
            current = self._values.get(field)
            if current is None or (
                self._max_age_s is not None and time - current.seen > self._max_age_s
            ):
                continue
            value: float | int | None = self._highest.get(field, current.value)
            if field in self._counters:
                value = self._counters[field].advance(current.value, time)
                if value is not None and contract.FIELDS[field].integer:
                    value = int(value)
            if value is not None:
                fields[field] = value
        self._first_change = None
        self._highest.clear()
        if not fields:
            return None
        self._previous_time = time
        return Record(time, span, fields)


def replay(
    builder: RecordBuilder, observations: Iterable[Observation], until: float
) -> Iterator[Record]:
    """The records of past observations, in time order. What is not due by ``until`` stays in
    the builder, for the live observations that follow."""

    def build(now: float) -> Iterator[Record]:
        if (due := builder.due) is not None and due <= now:
            record = builder.build(due)
            if record is not None:
                yield record

    for seen in observations:
        yield from build(seen.at)
        builder.observe(seen)
    yield from build(until)
