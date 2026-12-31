"""After a restart or an outage: what happened meanwhile, from Home Assistant's recorder."""

from __future__ import annotations

import json
import random
from itertools import pairwise
from pathlib import Path

import pytest
from homeassistant.components.recorder import get_instance

from custom_components.smartmixin import history
from custom_components.smartmixin import uploader as module

from .conftest import LOADS_THE_INTEGRATION
from .conftest_uploads import NOW, issues, rain

pytestmark = LOADS_THE_INTEGRATION
SPEC = Path(__file__).parent / "fixtures" / "backend" / "homeassistant-spec"


async def test_the_gap_of_a_restart(hass, server, station, past, advance):
    await past(
        [
            (-3600, "temperature", 1),
            (-3600, "rain", 100.0),
            (-1800, "rain", 100.4),
            (-1200, "temperature", 2),
            (-600, "rain", 101.0),
        ]
    )
    server.state["newest"] = NOW - 3000
    await station.load(wait=False)
    await advance(30)
    assert server.records == [
        {"time": NOW - 1800, "span_s": 1200, "fields": {"temperature": 1, "rain": 0.4}},
        {"time": NOW - 1200, "span_s": 600, "fields": {"temperature": 2, "rain": 0.0}},
        {"time": NOW - 600, "span_s": 600, "fields": {"temperature": 2, "rain": 0.6}},
    ]
    # At once: nobody waits for the minute to see yesterday.
    assert server.posts[0] < 30


async def test_then_live_without_a_seam(hass, server, sensors, station, past, advance):
    await past([(-900, "rain", 100.0), (-900, "temperature", 1), (-300, "rain", 100.2)])
    server.state["newest"] = NOW - 600
    await station.load(wait=False)
    sensors("rain", 100.4)
    await advance(30)
    sensors("rain", 101.0)
    sensors("temperature", 2)
    await advance(80)
    assert rain(server) == 1.0
    assert server.records[-1]["fields"] == {"temperature": 2, "rain": 0.6}
    times = [r["time"] for r in server.records]
    assert times == sorted(set(times))
    assert min(b - a for a, b in pairwise(times)) >= 15


async def test_a_station_that_never_uploaded_starts_now(
    hass,
    server,
    station,
    just_added,
    past,
    advance,
):
    """Its history is for later: here, only the present."""
    await past([(-900, "temperature", 1), (-300, "temperature", 2)])
    await station.load(wait=False)
    await advance(90)
    assert server.records == []


async def test_a_value_from_before_the_gap_is_still_the_weather(
    hass,
    server,
    sensors,
    station,
    past,
    advance,
):
    """A thermometer that only speaks when it changes, among others."""
    await past([(-2400, "temperature", 5), (-900, "rain", 1), (-100, "rain", 2)])
    server.state["newest"] = NOW - 200
    await station.load(wait=False)
    await advance(30)
    assert server.records[0]["fields"] == {"temperature": 5, "rain": 1.0}
    # Live, it is left out an hour after its last word.
    sensors("rain", 3)
    await advance(70)
    assert "temperature" in server.records[-1]["fields"]
    await advance(1200, step=20)
    sensors("rain", 4)
    await advance(70)
    assert server.records[-1]["fields"] == {"rain": 1.0}


async def test_a_gauge_away_when_it_stopped(hass, server, station, past, advance):
    """Its last value counts, or the rain since would be lost."""
    await past(
        [
            (-6000, "rain", 99.0),
            (-5000, "rain", 100.0),
            (-4000, "rain", "unavailable"),
            (-3500, "temperature", 1),
            (-1000, "rain", 100.6),
        ]
    )
    server.state["newest"] = NOW - 3000
    await station.load(wait=False)
    await advance(30)
    assert rain(server) == 0.6


async def test_many_records_are_sent_at_the_servers_pace(
    hass,
    server,
    station,
    past,
    advance,
    monkeypatch,
):
    monkeypatch.setattr(history, "WINDOW_S", 3600)
    await past([(-7200 + 30 * i, "temperature", i % 50) for i in range(240)])
    server.state |= {"newest": NOW - 7200, "max_records_per_request": 100}
    await station.load(wait=False)
    await advance(30)
    assert len(server.records) == 239
    sizes = [len(b["records"]) for b in server.bodies]
    # Two windows of 119 or 120.
    assert (sizes[0], sizes[2], len(sizes)) == (100, 100, 4)
    assert all(b - a >= 2 for a, b in pairwise(server.posts))
    times = [r["time"] for r in server.records]
    assert times == sorted(set(times))


async def test_an_outage_during_the_catch_up(
    hass,
    server,
    sensors,
    station,
    past,
    advance,
):
    await past([(-900, "rain", 100.0), (-600, "rain", 100.2), (-300, "rain", 100.4)])
    server.state["newest"] = NOW - 800
    server.refuse(None, times=2)
    await station.load(wait=False)
    await advance(30)
    sensors("rain", 100.6)
    await advance(400, step=5)
    assert rain(server) == 0.6
    assert issues(hass) == {}


async def test_an_outage_longer_than_the_queue(
    hass,
    server,
    sensors,
    station,
    advance,
    monkeypatch,
):
    """The memory holds the beginning; the recorder has the rest."""
    monkeypatch.setattr(module, "QUEUE_MAX", 5)
    sensors("rain", 100.0)
    await station.load()
    await advance(20)
    server.refuse(None, times=4)
    for i in range(1, 61):
        sensors("rain", round(100 + i / 10, 1))
        await advance(20, step=5)
    await advance(600, step=5)
    await advance(30)
    sensors("rain", 106.5)
    await advance(120, step=5)
    assert rain(server) == 6.5
    times = [r["time"] for r in server.records]
    assert times == sorted(set(times))


async def test_too_much_seen_during_a_catch_up(
    hass,
    server,
    sensors,
    station,
    past,
    advance,
    monkeypatch,
):
    """The server goes away for days in the middle of it: the recorder again, not the memory."""
    monkeypatch.setattr(module, "WAITING_MAX", 3)
    await past([(-900, "rain", 100.0), (-600, "rain", 100.2)])
    server.state["newest"] = NOW - 800
    server.refuse(None, times=3)
    await station.load(wait=False)
    await advance(30)
    for i in range(20):
        sensors("rain", round(100.3 + i / 10, 1))
        await advance(20, step=5)
    await advance(900, step=5)
    await advance(30)
    sensors("rain", 103)
    await advance(120, step=5)
    assert rain(server) == 3.0


async def test_any_cut_gives_the_same_weather(
    hass,
    server,
    sensors,
    station,
    past,
    advance,
):
    """Home Assistant stopped at a random time, for a random time: nothing lost, nothing twice."""
    rng = random.Random(9)
    total, states = 100.0, [(-40_000, "rain", 100.0), (-40_000, "temperature", 0)]
    for _ in range(600):
        at = -rng.uniform(100, 39_000)
        states.append((at, "temperature", rng.randint(0, 30)))
    for at in sorted(-rng.uniform(100, 39_000) for _ in range(150)):
        total = round(total + 0.2, 1)
        states.append((at, "rain", total))
    await past(states)
    newest = NOW - 39_500
    booked = 0.0
    for stop in (NOW - 39_500, NOW - 30_000, NOW - 21_600, NOW - 5_000):
        server.records.clear()
        server.state["newest"] = newest
        await station.load(wait=False)
        await advance(30)
        assert await hass.config_entries.async_unload(station.entry_id)
        kept = [r for r in server.records if r["time"] <= stop + 9_000]
        booked += sum(r["fields"].get("rain", 0) for r in kept)
        newest = kept[-1]["time"]
    server.records.clear()
    server.state["newest"] = newest
    await station.load(wait=False)
    await advance(30)
    booked += rain(server)
    assert round(booked, 3) == round(total - 100, 3)


async def test_an_entity_the_recorder_does_not_keep(
    hass,
    server,
    sensors,
    station,
    advance,
    monkeypatch,
):
    entity_id = sensors.entities["rain"].entity_id
    monkeypatch.setattr(get_instance(hass), "entity_filter", lambda e: e != entity_id)
    sensors("rain", 100.0)
    await station.load()
    assert issues(hass) == {"not_recorded": {"name": "Garden", "entities": entity_id}}
    # It counts from where it is.
    await advance(20)
    sensors("rain", 100.4)
    await advance(60)
    assert rain(server) == 0.4


async def test_the_golden_backfill(hass, server, sensors, station, past, advance):
    """The backend's golden request, from states kept by the recorder."""
    golden = json.loads((SPEC / "raw_backfill.body.json").read_text("utf-8"))["records"]
    shift = NOW - 100 - golden[-1]["time"]
    start = golden[0]["time"] - golden[0]["span_s"] + shift
    total, states = 50.0, [(start - 5 - NOW, "rain", 50.0), (start - 5 - NOW, "temperature", 9)]
    for record in golden:
        at = record["time"] + shift - NOW
        total = round(total + record["fields"]["rain"], 1)
        states += [(at, "temperature", record["fields"]["temperature"]), (at, "rain", total)]
    await past(states)
    server.state["newest"] = start
    await station.load(wait=False)
    await advance(30)
    # The recorder keeps no record of a report that changed nothing.
    expected, before = [], (9, None)
    for record in golden:
        now = (record["fields"]["temperature"], record["fields"]["rain"])
        if now[0] != before[0] or now[1]:
            expected.append((record["time"] + shift, *now))
        before = now
    got = [(r["time"], r["fields"]["temperature"], r["fields"]["rain"]) for r in server.records]
    assert got == expected


async def test_what_is_seen_beyond_the_memory_during_a_catch_up(
    hass, server, sensors, station, past, advance, monkeypatch
):
    """Not only the rain, that its counter makes up for."""
    monkeypatch.setattr(module, "WAITING_MAX", 3)
    await past([(-900, "temperature", 1), (-600, "temperature", 2)])
    server.state["newest"] = NOW - 800
    server.refuse(None, times=2)
    await station.load(wait=False)
    await advance(30)
    for i in range(10):
        sensors("temperature", 10 + i)
        await advance(20)
    await advance(400, step=5)
    await advance(60)
    assert server.values("temperature") == [2, *range(10, 20)]


@pytest.mark.parametrize(("away", "expected"), [(20 * 3600, 0.4), (30 * 3600, 0)])
async def test_how_far_back_a_counter_is_looked_for(
    hass, server, station, past, advance, away, expected
):
    """A counter that starts again every day may be compared with yesterday's value."""
    sources = [s | {"daily": s["field"] == "rain"} for s in station.options["sources"]]
    hass.config_entries.async_update_entry(station, options=station.options | {"sources": sources})
    await hass.config.async_set_time_zone("Etc/GMT-14")
    await past(
        [
            (-3000 - away, "rain", 0.0),
            (-3000 - away + 60, "rain", "unavailable"),
            (-2000, "rain", 0.4),
            (-1000, "temperature", 1),
        ]
    )
    server.state["newest"] = NOW - 3000
    await station.load(wait=False)
    await advance(30)
    assert rain(server) == expected


async def test_states_that_the_database_gives_in_any_order(
    hass, server, station, past, advance, monkeypatch
):
    """Nothing in the query says that the state at the start comes first."""
    read = history.state_changes_during_period

    def reversed_(*args, **kwargs):
        return {entity: states[::-1] for entity, states in read(*args, **kwargs).items()}

    monkeypatch.setattr(history, "state_changes_during_period", reversed_)
    await past([(-900, "rain", 100.0), (-600, "rain", 100.2), (-300, "rain", 100.6)])
    server.state["newest"] = NOW - 800
    await station.load(wait=False)
    await advance(30)
    assert [r["fields"]["rain"] for r in server.records] == [0.2, 0.4]


async def test_rain_just_before_the_end_of_a_window(
    hass, server, station, past, advance, monkeypatch
):
    """The recorder is read in pieces: a tip in the last second of one is in a record that the
    next piece finishes."""
    monkeypatch.setattr(history, "WINDOW_S", 3600)
    await past(
        [
            (-7300, "rain", 100.0),
            (-5000, "temperature", 1),
            (-3601, "rain", 100.6),
            (-1800, "temperature", 2),
        ]
    )
    server.state["newest"] = NOW - 7200
    await station.load(wait=False)
    await advance(30)
    assert [(r["time"] - NOW, r["fields"]["rain"]) for r in server.records] == [
        (-5000, 0.0),
        (-3601, 0.6),
        (-1800, 0.0),
    ]


async def test_a_gauge_at_zero_when_the_uploads_stopped(server, station, past, advance):
    server.state["newest"] = NOW - 1000
    await past(
        [
            (-2 * 3600, "rain", 40.0),
            (-1030, "rain", 0.0),
            (-970, "rain", 40.0),
            (-600, "rain", 40.2),
        ]
    )
    await station.load(wait=False)
    await advance(60)
    assert rain(server) == 0.2
