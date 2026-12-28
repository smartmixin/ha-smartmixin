"""A station that already has readings: its past, from the most recent, between the uploads."""

from __future__ import annotations

import random
from itertools import pairwise
from zoneinfo import ZoneInfo

import pytest

from custom_components.smartmixin import past as module
from custom_components.smartmixin.builder import Observation, Record, RecordBuilder, Source
from custom_components.smartmixin.history import Window
from custom_components.smartmixin.past import rebuild

from .conftest import LOADS_THE_INTEGRATION
from .conftest_uploads import DAY, HOUR, NOW, issues, rain

pytestmark = LOADS_THE_INTEGRATION


@pytest.fixture
def used(server):
    """Its owner has uploaded otherwise for the last hour."""
    server.state |= {"oldest": NOW - HOUR, "newest": NOW - 30}
    return server


def below(server):
    return [r["time"] for r in server.records if r["time"] < NOW - HOUR]


async def test_the_details_then_the_hours(used, station, with_the_past, garden, past, advance):
    await past(
        [
            (-3 * HOUR, "rain", 103.0),
            (-1.8 * HOUR, "temperature", 3),
            (-1.7 * HOUR, "rain", 103.2),
            (-1.5 * HOUR, "temperature", 4),
            (-600, "temperature", 9),
        ]
    )
    await station.load(wait=False)
    await advance(90)
    assert [r for r in used.records if r["time"] < NOW - HOUR] == [
        {"time": NOW - 1.5 * HOUR, "span_s": 720, "fields": {"temperature": 4, "rain": 0.0}},
        {"time": NOW - 1.7 * HOUR, "span_s": 360, "fields": {"temperature": 3, "rain": 0.2}},
        {"time": NOW - 1.8 * HOUR, "span_s": 720, "fields": {"temperature": 3, "rain": 0.0}},
        {"time": NOW - 2 * HOUR, "span_s": HOUR, "fields": {"temperature": 1.5, "rain": 2.0}},
        {"time": garden + 4 * HOUR, "span_s": HOUR, "fields": {"temperature": 13, "rain": 0.0}},
        {"time": garden + 2 * HOUR, "span_s": HOUR, "fields": {"temperature": 11, "rain": 0.6}},
        {"time": garden + HOUR, "span_s": HOUR, "fields": {"temperature": 10, "rain": 1.4}},
    ]


async def test_only_when_the_user_wants_it(used, station, garden, past, advance):
    await past([(-2 * HOUR, "temperature", 1)])
    await station.load(wait=False)
    await advance(180)
    assert below(used) == []


async def test_the_live_readings_first(
    used, sensors, station, with_the_past, hourly, past, advance
):
    """Months of hours, and still a record every minute."""
    first = NOW - 400 * DAY
    await hourly(
        sensors.entities["temperature"].entity_id,
        "°C",
        {first + h * HOUR: {"mean": h % 24} for h in range(399 * 24)},
    )
    await past([(-60, "temperature", 5)])
    await station.load(wait=False)
    for minute in range(6):
        sensors("temperature", minute)
        await advance(60)
        assert max(r["time"] for r in used.records) >= NOW + minute * 60
    assert len(below(used)) == 399 * 24
    assert below(used) == sorted(below(used), reverse=True)
    assert min(b - a for a, b in pairwise(used.posts)) >= 2


async def test_goes_on_after_a_restart(used, station, with_the_past, garden, past, advance):
    """From the oldest record that the server has."""
    used.state["oldest"] = garden + 2 * HOUR
    await past([(-2 * HOUR, "temperature", 1)])
    await station.load(wait=False)
    await advance(90)
    assert below(used) == [garden + HOUR]


async def test_nothing_older(used, station, with_the_past, garden, past, advance):
    used.state["oldest"] = garden + HOUR
    await past([(-2 * HOUR, "temperature", 1)])
    await station.load(wait=False)
    await advance(180)
    assert below(used) == []


async def test_no_further_back_than_the_server_takes(
    used, station, with_the_past, garden, past, advance
):
    used.state["backfill_max_days"] = 29
    await past([(-2 * HOUR, "temperature", 1)])
    await station.load(wait=False)
    await advance(90)
    assert below(used)
    assert min(below(used)) > NOW - 29 * DAY


@pytest.mark.parametrize("status", [503, 413])
async def test_a_refusal_keeps_the_order(
    used, station, with_the_past, garden, past, advance, status
):
    code = "too_many_records" if status == 413 else None
    await past([(-2 * HOUR, "temperature", 1)])
    await station.load(wait=False)
    used.refuse(status, code)
    await advance(300)
    assert len(below(used)) == 4
    assert below(used) == sorted(below(used), reverse=True)


async def test_a_past_that_cannot_be_read_stops_nothing(
    hass, used, sensors, station, with_the_past, past, advance, monkeypatch, caplog
):
    async def broken(*_, **__):
        raise RuntimeError("the statistics are broken")
        yield

    monkeypatch.setattr("custom_components.smartmixin.uploader.async_read_before", broken)
    await past([(-600, "temperature", 1)])
    await station.load(wait=False)
    for minute in range(3):
        sensors("temperature", minute)
        await advance(60)
    assert max(r["time"] for r in used.records) >= NOW + 120
    assert "history" not in issues(hass)
    said = [r for r in caplog.records if "past readings cannot be read" in r.getMessage()]
    assert len(said) == 1


async def test_pieces_say_the_same_as_the_whole(
    used, sensors, station, with_the_past, past, advance, monkeypatch
):
    """The rain of an evening, read by pieces that cut it anywhere: a tip is neither lost nor
    counted twice."""
    monkeypatch.setattr(module, "WINDOW_S", 97)
    dice = random.Random(7)
    states, level, at = [(-3 * HOUR, "rain", 100.0)], 100.0, -3 * HOUR
    while at < -1.2 * HOUR:
        at += dice.choice([3, 8, 14, 15, 16, 40, 200])
        if dice.random() < 0.5:
            level = round(level + 0.2, 1)
            states.append((at, "rain", level))
        else:
            states.append((at, "temperature", round(dice.uniform(1, 9), 1)))
    await past(states)
    used.state["max_records_per_request"] = 500
    await station.load(wait=False)
    await advance(600)
    times = below(used)
    assert times == sorted(set(times), reverse=True)
    assert min(a - b for a, b in pairwise(times)) >= 15
    assert rain(used) == round(level - 100.0, 1)


def test_the_end_of_a_piece_joins_the_last_record():
    """Seen ten seconds after a record: too soon for one of its own, and the next piece has been
    sent already."""
    sources = [Source("t", "temperature"), Source("r", "rain")]
    builder = RecordBuilder(sources, zone=ZoneInfo("UTC"), previous_time=1000)
    before = [Observation(990, "r", "5", "mm")]
    seen = [
        Observation(1020, "t", "1", "°C"),
        Observation(1020, "r", "5.2", "mm"),
        Observation(1030, "r", "5.6", "mm"),
    ]
    assert rebuild(builder, Window(before, seen, 1032)) == [
        Record(1032, 32, {"temperature": 1.0, "rain": 0.6})
    ]
