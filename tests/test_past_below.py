"""A station that already has readings: its past, from the most recent, between the uploads."""

from __future__ import annotations

import asyncio
import json
import random
import time
from itertools import pairwise
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.recorder.tasks import PurgeTask
from homeassistant.util import dt as dt_util

from custom_components.smartmixin import past as module
from custom_components.smartmixin import uploader
from custom_components.smartmixin.api import Action, ActionKind, Outcome, SmartMixinClient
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
        {"time": NOW - 2 * HOUR, "span_s": HOUR, "fields": {"temperature": 1.5, "rain": 0.0}},
        {"time": garden + 4 * HOUR, "span_s": HOUR, "fields": {"temperature": 13, "rain": 0.0}},
        {"time": garden + 2 * HOUR, "span_s": HOUR, "fields": {"temperature": 11, "rain": 0.6}},
        {"time": garden + HOUR, "span_s": HOUR, "fields": {"temperature": 10}},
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


async def live_every_minute(server, sensors, advance, minutes):
    """The longest wait between two uploads of live readings."""
    began = time.time() - NOW
    for minute in range(minutes * 3):
        sensors("temperature", minute % 30)
        await advance(20)
    at = [began]
    posts = [t for method, t in server.requests if method == "POST"]
    for posted, body in zip(posts[-len(server.bodies) :], server.bodies, strict=True):
        if max(r["time"] for r in body["records"]) >= NOW:
            at.append(posted)
    return max(b - a for a, b in pairwise(at))


@pytest.fixture
async def months(hourly, sensors):
    """More than a hundred days of hours."""
    await hourly(
        sensors.entities["temperature"].entity_id,
        "°C",
        {NOW - 110 * DAY + h * HOUR: {"mean": 5} for h in range(100 * 24)},
    )


async def test_a_slow_database_does_not_hold_up_the_live_readings(
    used, sensors, station, with_the_past, past, advance, monkeypatch
):
    async def slow(*_, **__):
        await asyncio.sleep(1200)
        yield [Record(NOW - DAY, 3600, {"temperature": 5.0})]

    monkeypatch.setattr("custom_components.smartmixin.uploader.async_read_before", slow)
    await past([(-60, "temperature", 5)])
    await station.load(wait=False)
    assert await live_every_minute(used, sensors, advance, 25) <= 80
    assert below(used) == [NOW - DAY]


async def test_a_slow_connection_does_not_hold_up_the_live_readings(
    used, sensors, months, station, with_the_past, past, advance, monkeypatch, caplog
):
    """What it cannot take in time goes in smaller pieces, and without a word."""
    post, sizes = SmartMixinClient.async_post, []

    async def slow(client, body):
        records = json.loads(body)["records"]
        if records[0]["time"] < NOW - HOUR:
            sizes.append(len(records))
            await asyncio.sleep(min(len(records), 45))
            if len(records) > 45:
                return Outcome(Action(ActionKind.BACKOFF), message="TimeoutError")
        return await post(client, body)

    monkeypatch.setattr(SmartMixinClient, "async_post", slow)
    await past([(-60, "temperature", 5)])
    await station.load(wait=False)
    caplog.clear()
    assert await live_every_minute(used, sensors, advance, 30) <= 130
    assert len(sizes) > 20
    # A few seconds each, not just what goes through.
    assert max(sizes[5:]) <= 12
    assert below(used) == sorted(below(used), reverse=True)
    assert [r for r in caplog.records if "smartmixin" in r.name and r.levelname != "DEBUG"] == []


async def test_a_past_that_is_refused_waits_longer_and_longer(
    used, sensors, months, station, with_the_past, past, advance, monkeypatch
):
    post, tries = SmartMixinClient.async_post, []

    async def refuse(client, body):
        if json.loads(body)["records"][0]["time"] < NOW - HOUR:
            tries.append(time.time() - NOW)
            return Outcome(Action(ActionKind.BACKOFF), status=500, message="HTTP 500")
        return await post(client, body)

    monkeypatch.setattr(SmartMixinClient, "async_post", refuse)
    await past([(-60, "temperature", 5)])
    await station.load(wait=False)
    assert await live_every_minute(used, sensors, advance, 60) <= 80
    assert len(tries) <= 8


async def test_a_key_revoked_meanwhile(
    hass, used, sensors, months, station, with_the_past, past, advance
):
    await past([(-60, "temperature", 5)])
    await station.load(wait=False)
    await advance(10)
    sent = len(below(used))
    assert sent
    used.refuse(401, "unknown_key", times=9, state=True)
    used.refuse(401, "unknown_key", times=9)
    await advance(120)
    assert len(below(used)) == sent
    assert [flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()] == [
        "reauth"
    ]


async def test_starts_again_from_what_the_server_has(
    used, sensors, months, station, with_the_past, past, advance
):
    """The live uploads had to: a piece of the past was half sent."""
    await past([(-60, "temperature", 5)])
    await station.load(wait=False)
    await advance(10)
    used.state["oldest"] = min(below(used))
    used.refuse(403, "protocol_mismatch")
    sensors("temperature", 6)
    await advance(2 * HOUR, step=20)
    assert below(used) == sorted(set(below(used)), reverse=True)
    assert len(below(used)) > 1000


async def test_an_hour_is_not_said_again_in_detail(
    used, sensors, hourly, station, with_the_past, past, advance
):
    """The oldest record of the server is one of the hours, that the recorder has in detail."""
    await past([(-3 * HOUR + 600, "rain", 10.0), (-1.5 * HOUR, "rain", 14.0)])
    await hourly(
        sensors.entities["rain"].entity_id,
        "mm",
        {
            NOW - 100 * DAY: {"sum": 0.0, "state": 1.0},
            NOW - 3 * HOUR: {"sum": 0.0, "state": 10.0},
            NOW - 2 * HOUR: {"sum": 4.0, "state": 14.0},
        },
    )
    await station.load(wait=False)
    await advance(90)
    assert [r["time"] - NOW for r in used.records if r["time"] < NOW - HOUR] == [-2 * HOUR]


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


async def test_the_first_state_of_all_is_a_start(used, station, with_the_past, past, advance):
    """What the gauge rose by a few seconds later is rain."""
    await past([(-3 * HOUR, "rain", 100.0), (-3 * HOUR + 8, "rain", 100.4)])
    await station.load(wait=False)
    await advance(90)
    assert rain(used) == 0.4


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


def test_the_end_of_a_piece_keeps_the_strongest_gust():
    sources = [Source("g", "wind_gust")]
    builder = RecordBuilder(sources, zone=ZoneInfo("UTC"), previous_time=1000)
    seen = [Observation(1020, "g", "9", "m/s"), Observation(1025, "g", "4", "m/s")]
    assert rebuild(builder, Window([], seen, 1028)) == [Record(1028, 28, {"wind_gust": 9.0})]


EDGE = -HOUR - 15 - module.WINDOW_S  # where the first window of the past starts


@pytest.mark.parametrize("away", [0, 1000, -1000])
async def test_a_dropout_at_the_edge_of_a_window(used, station, with_the_past, past, advance, away):
    """What the counter showed before the window is remembered, not only its last value."""
    at = EDGE + away
    await past(
        [
            (at - 2 * HOUR, "rain", 40.0),
            (at - 30, "rain", 0.0),
            (at + 30, "rain", 40.0),
            (-1.5 * HOUR, "rain", 40.2),
        ]
    )
    await station.load(wait=False)
    await advance(180)
    assert rain(used) == 0.2


async def test_a_reset_at_the_edge_of_a_window(used, station, with_the_past, past, advance):
    await past(
        [
            (EDGE - 2 * HOUR, "rain", 40.0),
            (EDGE - HOUR, "rain", 41.0),
            (EDGE - 30, "rain", 0.0),
            (EDGE + 600, "rain", 0.4),
            (EDGE + HOUR, "rain", 1.0),
        ]
    )
    await station.load(wait=False)
    await advance(180)
    assert rain(used) == 2.0


async def test_a_gauge_that_wavers_for_days(used, station, with_the_past, past, advance):
    states = [
        (at, "rain", 98.5 if i // 5 % 2 else 100.0)
        for i, at in enumerate(range(-4 * DAY, -2 * HOUR, 600))
    ]
    await past(states)
    await station.load(wait=False)
    await advance(300)
    assert len(below(used)) > 100
    assert rain(used) == 0


async def test_the_recorder_purges_while_the_past_is_sent(
    hass, recorder_mock, used, sensors, hourly, station, with_the_past, past, advance, monkeypatch
):
    """The hours take over from where the details stopped."""
    await hourly(
        sensors.entities["temperature"].entity_id,
        "°C",
        {NOW - h * HOUR: {"mean": h} for h in range(1, 100)},
    )
    await past([(-h * HOUR / 2, "temperature", h) for h in range(3, 120)])
    post, purged = SmartMixinClient.async_post, []

    async def purge(client, body):
        if not purged:
            purged.append(True)
            before = dt_util.utc_from_timestamp(NOW - 36 * HOUR)
            recorder_mock.queue_task(PurgeTask(before, False, False))
            await recorder_mock.async_block_till_done()
        return await post(client, body)

    monkeypatch.setattr(SmartMixinClient, "async_post", purge)
    await station.load(wait=False)
    await advance(300)
    assert min(below(used)) == NOW - 98 * HOUR
    assert below(used) == sorted(set(below(used)), reverse=True)
    assert max(a - b for a, b in pairwise(below(used))) <= HOUR


async def test_a_past_that_could_not_be_read_is_read_later(
    used, sensors, station, with_the_past, past, advance, monkeypatch
):
    read, failed = module.async_read_window, []

    async def fail_once(*args):
        if not failed:
            failed.append(True)
            raise OSError("the database is locked")
        return await read(*args)

    monkeypatch.setattr(module, "async_read_window", fail_once)
    monkeypatch.setattr(uploader, "STATE_REFRESH_S", 300)
    await past([(-2 * HOUR, "temperature", 1)])
    await station.load(wait=False)
    await advance(120)
    assert failed
    assert below(used) == []
    await advance(400)
    assert below(used) == [NOW - 2 * HOUR]
