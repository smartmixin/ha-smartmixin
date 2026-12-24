"""Rain and strike counters into the amount of each record.

A port of the SmartMixin backend's rules (apps/providers/push/ingestion/counters.py), so that a
station gives the same rain whether its gateway uploads by itself or through Home Assistant.
``tests/fixtures/counter_vectors.json`` holds what the backend books on generated counters;
change a rule there first.

One addition: ``hold``, for a counter that was there but not read again since the last record.
The backend only sees readings.

Left to the server, which has the history for it: rain that is plausible record by record but
not over hours. The rules, for a counter read once per record:

1. The first value is a start, and books nothing.
2. Up: the rise, if one interval can hold it. If not, the level is a suspect (6).
3. Down to near 0: a reset, held for one record. Back at the level, it was a dropout and books
   nothing; still down, it books what the counter shows. Coming back to the old level in one
   step within two hours is a longer dropout. Down to anything else: a correction (6).
4. A small dip is noise: the highest value is kept, so that the recovery is not rain.
5. A day counter read on a later day was reset, whatever it shows; except in the hour after
   midnight, when it may not have been yet, and unless it was seen resetting at another time.
6. A suspect level is adopted once it stayed flat for three records over five minutes, booking
   nothing. Coming back from it books only what exceeds the level before.
7. A rise over more than three hours without a value, on a later day, belongs to no known day:
   nothing is booked, unless the counter is a day counter.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final, NamedTuple
from zoneinfo import ZoneInfo

ACCEPT_AFTER: Final = 3
ADOPT_AFTER_S: Final = 300
ADOPTED_RETURN_S: Final = 24 * 3600
DROPOUT_WINDOW_S: Final = 2 * 3600
LATE_RESET_GRACE_S: Final = 3600
LONG_GAP_S: Final = 3 * 3600
LANDING_S: Final = 10 * 60

MIDNIGHT: Final = "midnight"
OFFSET: Final = "offset"


@dataclass(frozen=True)
class CounterSpec:
    decimals: int
    # A suspect is flat while it rose by at most this much, plus this much per hour.
    flat: float
    flat_per_hour: float
    # A dropout is only recognised from a level at least this high.
    dropout_min_level: float

    def allows(self, amount: float, seconds: int) -> bool:
        """Whether ``seconds`` can hold ``amount``."""
        raise NotImplementedError

    def is_reset_shaped(self, level: float, value: float) -> bool:
        raise NotImplementedError

    def lands_near_zero(self, level: float, value: float, elapsed: int) -> bool:
        raise NotImplementedError

    def is_deep(self, drop: float) -> bool:
        """A dip too deep for noise."""
        raise NotImplementedError

    def round(self, amount: float) -> float:
        return float(round(amount, self.decimals))


class _RainSpec(CounterSpec):
    def allows(self, amount: float, seconds: int) -> bool:
        # Half the world's records: 50 mm within a quarter of an hour, 150 in one hour, 1630 in
        # a day (the backend's rain_guards.plausible_rise).
        return amount <= max(150.0 * (max(seconds, 0) / 3600) ** 0.75, 50.0)

    def is_reset_shaped(self, level: float, value: float) -> bool:
        return value <= level * 0.5 or level - value > 10.0

    def lands_near_zero(self, level: float, value: float, elapsed: int) -> bool:
        fell_since = 30.0 * min(max(elapsed, 0), LANDING_S) / 3600
        return value <= max(1.0, level * 0.1, fell_since)

    def is_deep(self, drop: float) -> bool:
        return drop > 2.0


class _StrikeSpec(CounterSpec):
    def allows(self, amount: float, seconds: int) -> bool:
        return amount <= 60.0 * max(seconds / 60, 1.0)

    def is_reset_shaped(self, level: float, value: float) -> bool:
        return value < level

    def lands_near_zero(self, level: float, value: float, elapsed: int) -> bool:
        return True

    def is_deep(self, drop: float) -> bool:
        return False


# Three decimals, not the backend's two: a tip of 0.01 in is 0.254 mm.
RAIN: Final[CounterSpec] = _RainSpec(3, flat=1.0, flat_per_hour=10.0, dropout_min_level=1.0)
STRIKES: Final[CounterSpec] = _StrikeSpec(0, flat=2.0, flat_per_hour=60.0, dropout_min_level=10.0)


class _Suspect(NamedTuple):
    level: float
    since: int
    seen: int


class _Before(NamedTuple):
    """A level left behind, that the counter may come back to."""

    level: float
    since: int
    booked: float


@dataclass(frozen=True)
class _State:
    value: float  # the last value accepted
    at: int
    suspect: _Suspect | None = None
    reset_pending: bool = False
    before_reset: _Before | None = None
    before_adopting: _Before | None = None
    # When a day counter resets: MIDNIGHT, OFFSET, or not known yet.
    resets_at: str | None = None
    # A reset away from midnight, that may still prove to be a dropout.
    learning_offset: bool = False


class _When(NamedTuple):
    """The record's time against the last accepted value's."""

    at: int
    elapsed: int
    new_day: bool
    after_midnight: bool
    # The time an amount covers: for a day counter reset meanwhile, since midnight.
    span: int
    is_long_gap: bool


type _Step = tuple[float, _State]


class Counter:
    """One counter, read once per record in time order."""

    def __init__(self, spec: CounterSpec, *, daily: bool, zone: ZoneInfo) -> None:
        self._spec = spec
        self._daily = daily
        self._zone = zone
        self._state: _State | None = None
        self._held_until: int | None = None

    @property
    def has_started(self) -> bool:
        return self._state is not None

    def hold(self, at: int) -> float | None:
        """The counter was there until ``at`` and said nothing new: no rain, and no reading to
        judge either. What to book, as ``advance``."""
        self._held_until = at
        return None if self._state is None else 0.0

    def advance(self, value: float, at: int) -> float | None:
        """What to book for ``value`` read at ``at``; None for the first one."""
        if self._state is None:
            self._state = _State(value, at)
            return None
        amount, self._state = self._step(self._state, value, self._when(self._state, at))
        return amount

    def _when(self, state: _State, at: int) -> _When:
        local = datetime.fromtimestamp(at, self._zone)
        since_midnight = local.hour * 3600 + local.minute * 60 + local.second
        new_day = local.date() != datetime.fromtimestamp(state.at, self._zone).date()
        elapsed = at - state.at
        # A counter known to have held its value was not away (rule 7).
        there = max(state.at, self._held_until or 0)
        is_long_gap = (
            not self._daily
            and at - there > LONG_GAP_S
            and local.date() != datetime.fromtimestamp(there, self._zone).date()
        )
        covers_today = new_day and (self._daily or is_long_gap)
        return _When(
            at=at,
            elapsed=elapsed,
            new_day=new_day,
            after_midnight=since_midnight < LATE_RESET_GRACE_S,
            span=min(elapsed, since_midnight) if covers_today else elapsed,
            is_long_gap=is_long_gap,
        )

    def _step(self, state: _State, value: float, when: _When) -> _Step:
        spec = self._spec
        if when.new_day and self._daily:
            step = self._new_day(state, value, when)
            if step is not None:
                return step
        if spec.round(value - state.value) >= 0:
            return self._rise(state, value, when)
        back = self._fall_from_adopted(state, value, when)
        if back is not None:
            if spec.allows(back, when.elapsed):
                return back, _State(value, when.at, resets_at=state.resets_at)
            return self._suspect(state, value, when)
        if not spec.is_reset_shaped(state.value, value):
            if spec.is_deep(state.value - value):
                return self._suspect(state, value, when)
            return 0.0, replace(state, reset_pending=False)
        if not spec.lands_near_zero(state.value, value, when.elapsed):
            return self._suspect(state, value, when)
        if state.reset_pending:
            return self._reset(state, value, when)
        if not spec.allows(spec.round(value), when.elapsed):
            return self._suspect(state, value, when)
        return 0.0, replace(state, reset_pending=True)

    def _new_day(self, state: _State, value: float, when: _When) -> _Step | None:
        """Rule 5. None: not a matter of days."""
        if state.resets_at == OFFSET:
            return None
        if when.after_midnight:
            if value > state.value:
                return None
            if self._spec.is_reset_shaped(state.value, value):
                return self._reset(state, value, when)
            if value == state.value and state.resets_at is None:
                return None
            return 0.0, replace(state, reset_pending=False)
        if value <= state.value or state.resets_at == MIDNIGHT:
            return self._reset(state, value, when)
        return None

    def _rise(self, state: _State, value: float, when: _When) -> _Step:
        spec = self._spec
        for before, amount in (
            (state.before_reset, self._return_from_dropout(state, value, when)),
            (state.before_adopting, self._climb_to_before_adopting(state, value, when)),
        ):
            if before is None or amount is None:
                continue
            if spec.allows(amount, when.span):
                level = max(value, before.level)
                return amount, _State(level, when.at, resets_at=state.resets_at)
            return self._suspect(state, value, when)
        amount = 0.0 if when.is_long_gap else spec.round(value - state.value)
        if not (_is_toward_the_level(state, value) and spec.allows(amount, when.span)):
            return self._suspect(state, value, when)
        before = state.before_reset
        if before is not None:
            before = self._worth_keeping(before.level, value, before.since, before.booked + amount)
            if before is not None and when.at - before.since > DROPOUT_WINDOW_S:
                before = None
        return amount, _State(
            value if when.is_long_gap else _without_the_rest(state.value, value, amount),
            when.at,
            before_reset=before,
            before_adopting=self._still_before_adopting(state, amount, when),
            resets_at=_settled(state.resets_at, state.learning_offset, before),
            learning_offset=state.learning_offset and before is not None,
        )

    def _reset(self, state: _State, value: float, when: _When) -> _Step:
        amount = 0.0 if when.is_long_gap else self._spec.round(value)
        if not self._spec.allows(amount, when.span):
            return self._suspect(state, value, when)
        before = self._worth_keeping(state.value, value, when.at, amount)
        resets_at, learning = state.resets_at, False
        if self._daily and when.after_midnight:
            resets_at = MIDNIGHT
        elif self._daily and not when.new_day:
            learning = True
        return amount, _State(
            value,
            when.at,
            before_reset=before,
            resets_at=_settled(resets_at, learning, before),
            learning_offset=learning and before is not None,
        )

    def _suspect(self, state: _State, value: float, when: _When) -> _Step:
        """Rule 6. Nothing is booked while a level is suspect."""
        suspect = state.suspect
        if suspect is not None:
            drift = value - suspect.level
            hours = max(when.at - suspect.since, 0) / 3600
            if -self._spec.flat <= drift <= self._spec.flat + self._spec.flat_per_hour * hours:
                seen = suspect.seen + 1
                if seen >= ACCEPT_AFTER and when.at - suspect.since >= ADOPT_AFTER_S:
                    return 0.0, _State(
                        value,
                        when.at,
                        before_adopting=_Before(state.value, when.at, 0.0),
                        resets_at=state.resets_at,
                    )
                return 0.0, replace(state, suspect=suspect._replace(seen=seen))
        return 0.0, replace(state, suspect=_Suspect(value, when.at, 1), reset_pending=False)

    def _worth_keeping(
        self, level: float, value: float, since: int, booked: float
    ) -> _Before | None:
        """The level before a reset, while the counter still sits near 0."""
        if level < self._spec.dropout_min_level or value > level * 0.1:
            return None
        return _Before(level, since, booked)

    def _beyond(self, before: _Before, value: float) -> float:
        return self._spec.round(max(value - before.level - before.booked, 0.0))

    def _return_from_dropout(self, state: _State, value: float, when: _When) -> float | None:
        before = state.before_reset
        if (
            before is None
            or when.at - before.since > DROPOUT_WINDOW_S
            or state.value > before.level * 0.1
            or self._spec.is_reset_shaped(before.level, value)
        ):
            return None
        return self._beyond(before, value)

    def _climb_to_before_adopting(self, state: _State, value: float, when: _When) -> float | None:
        before = state.before_adopting
        if (
            before is None
            or before.level <= state.value
            or when.at - before.since > ADOPTED_RETURN_S
            or self._spec.is_reset_shaped(before.level, value)
            or value - state.value < (before.level - state.value) / 2
        ):
            return None
        return self._beyond(before, value)

    def _fall_from_adopted(self, state: _State, value: float, when: _When) -> float | None:
        before = state.before_adopting
        if (
            before is None
            or before.level >= state.value
            or when.at - before.since > ADOPTED_RETURN_S
        ):
            return None
        if value <= before.level:
            return 0.0
        if self._spec.is_reset_shaped(before.level, value):
            return None
        return self._beyond(before, value)

    def _still_before_adopting(self, state: _State, amount: float, when: _When) -> _Before | None:
        before = state.before_adopting
        if before is None or when.at - before.since > ADOPTED_RETURN_S:
            return None
        booked = before.booked + amount
        if before.level > state.value and booked > self._spec.flat:
            return None  # real rain on the lower level: that one was a correction
        return before._replace(booked=booked)


def _without_the_rest(level: float, value: float, amount: float) -> float:
    """``value``, less what rounding left out of ``amount``: it counts with the next rise."""
    return value if abs(level + amount - value) < 1e-6 else level + amount


def _is_toward_the_level(state: _State, value: float) -> bool:
    """A suspect is only cleared by coming back; a runaway moves away."""
    if state.suspect is None:
        return True
    return abs(value - state.value) < abs(state.suspect.level - state.value)


def _settled(resets_at: str | None, learning: bool, before: _Before | None) -> str | None:
    return OFFSET if learning and before is None else resets_at
