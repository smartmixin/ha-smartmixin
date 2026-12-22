"""Counters into amounts, with the backend's own rules (its ingestion/counters.py)."""

from __future__ import annotations

import json
from itertools import accumulate
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from custom_components.smartmixin.counters import RAIN, STRIKES, Counter

VECTORS = json.loads(
    (Path(__file__).parent / "fixtures" / "counter_vectors.json").read_text("utf-8")
)
UTC = ZoneInfo("UTC")
NOON = 1797940800  # 2026-12-22 12:00 UTC


@pytest.mark.parametrize("index", range(len(VECTORS["cases"])))
def test_same_amounts_as_the_backend(index):
    case = VECTORS["cases"][index]
    spec = STRIKES if case["kind"] == "strikes" else RAIN
    counter = Counter(spec, daily=case["day"], zone=ZoneInfo(case["zone"]))
    booked = [
        counter.advance(value, at)
        for at, value in zip(accumulate(case["at"]), case["value"], strict=True)
    ]
    assert booked == case["booked"]


def test_the_vectors_reach_every_kind_of_case():
    cases = VECTORS["cases"]
    assert {(c["kind"], c["day"]) for c in cases} == {
        ("rain", True),
        ("rain", False),
        ("strikes", True),
        ("strikes", False),
    }
    falls = sum(b < a for c in cases for a, b in zip(c["value"], c["value"][1:], strict=False))
    held = sum(
        not booked and b > a
        for c in cases
        for a, b, booked in zip(c["value"], c["value"][1:], c["booked"][1:], strict=False)
    )
    assert falls > 500
    assert held > 200


def feed(values, step=15, **kwargs):
    counter = Counter(RAIN, zone=UTC, daily=kwargs.pop("daily", False))
    return [counter.advance(v, NOON + i * step) for i, v in enumerate(values)]


def test_the_first_value_is_only_a_start():
    assert feed([512.4, 512.4, 512.6]) == [None, 0.0, 0.2]


def test_a_tip_of_a_hundredth_of_an_inch_is_kept_whole():
    assert feed([25.4, 25.654, 25.908]) == [None, 0.254, 0.254]


def test_a_counter_that_reads_zero_for_a_moment():
    """Taken as a reset, it would book 3000 mm of rain on its return."""
    assert sum(feed([3000.0, 0.0, 0.0, 0.0, 3000.0, 3000.2])[1:]) == pytest.approx(0.2)


def test_a_reset_then_rain():
    assert sum(feed([12.0, 0.0, 0.2, 0.6])[1:]) == pytest.approx(0.6)


def test_steps_too_small_to_book_add_up():
    assert sum(feed([10 + i * 0.0004 for i in range(5001)])[1:]) == pytest.approx(2.0, abs=0.001)


def test_a_counter_known_to_hold_its_value_was_not_away():
    held, away = (Counter(RAIN, daily=False, zone=UTC) for _ in range(2))
    for counter in (held, away):
        assert counter.hold(NOON) is None
        counter.advance(100.0, NOON)
    assert held.hold(NOON + 3 * 86400) == 0.0
    assert held.advance(100.2, NOON + 3 * 86400 + 60) == 0.2
    assert away.advance(100.2, NOON + 3 * 86400 + 60) == 0.0
