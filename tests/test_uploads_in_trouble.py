"""Uploads when Home Assistant itself is in trouble: its database, its clock, its restarts."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.db_schema import RecorderRuns
from homeassistant.components.recorder.util import session_scope
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartmixin import history

from .conftest import LOADS_THE_INTEGRATION
from .conftest_uploads import NOW, issues, rain, settle

pytestmark = LOADS_THE_INTEGRATION


@pytest.fixture
def started_at(hass):
    """Home Assistant started at these times (seconds from NOW), says the recorder."""

    async def write(*times):
        def add():
            with session_scope(hass=hass) as session:
                for at in times:
                    start = dt_util.utc_from_timestamp(NOW + at)
                    session.add(RecorderRuns(start=start, created=start))

        await get_instance(hass).async_add_executor_job(add)

    return write


def ours(caplog, level):
    return [
        r
        for r in caplog.records
        if r.name.startswith("custom_components.smartmixin") and r.levelname == level
    ]


# The database


@pytest.fixture
def broken_reads(monkeypatch):
    """The next ``n`` reads of the recorder fail."""

    def break_them(n):
        left, read = [n], history._read

        def failing(*args, **kwargs):
            if left[0]:
                left[0] -= 1
                raise sqlite3.OperationalError("database is locked")
            return read(*args, **kwargs)

        monkeypatch.setattr(history, "_read", failing)

    return break_them


async def test_a_database_error_is_not_the_end(
    hass, server, sensors, station, past, advance, caplog, broken_reads
):
    await past([(-900, "rain", 100.0), (-300, "rain", 100.4)])
    server.state["newest"] = NOW - 600
    broken_reads(1)
    await station.load(wait=False)
    await settle(hass, advance)
    # Not the present alone: the server would never want the gap after it.
    assert server.records == []
    # Nor yet the user's business.
    assert issues(hass) == {}
    await settle(hass, advance, 90)
    assert rain(server) == 0.4
    assert len(ours(caplog, "ERROR")) == 1
    assert issues(hass) == {}


async def test_a_database_that_stays_broken(
    hass, server, sensors, station, past, advance, caplog, broken_reads
):
    await past([(-900, "rain", 100.0), (-300, "rain", 100.4)])
    server.state["newest"] = NOW - 600
    broken_reads(5)
    await station.load(wait=False)
    await settle(hass, advance)
    for _ in range(9):
        await settle(hass, advance, 3)
        await advance(60, step=5)
    assert issues(hass) == {"history": {"name": "Garden", "error": "OperationalError"}}
    for _ in range(60):
        await settle(hass, advance, 3)
        await advance(60, step=5)
    assert rain(server) == 0.4
    assert issues(hass) == {}
    assert len(ours(caplog, "ERROR")) == 1
    assert station.runtime_data._errors == 0


@pytest.fixture
def written(hass, monkeypatch):
    """Replaces the way ``history`` waits for the recorder to have written."""

    def replace(wait):
        recorder = get_instance(hass)
        stand_in = SimpleNamespace(
            async_block_till_done=wait,
            async_add_executor_job=recorder.async_add_executor_job,
            states_manager=recorder.states_manager,
        )
        monkeypatch.setattr(history, "get_instance", lambda hass: stand_in)

    return replace


async def test_a_recorder_that_does_not_answer(
    hass, server, sensors, station, past, advance, written
):
    """When a commit fails, it forgets those who wait for it."""
    await past([(-900, "rain", 100.0), (-300, "rain", 100.4)])
    server.state["newest"] = NOW - 600
    waits = [asyncio.Event().wait, get_instance(hass).async_block_till_done]
    written(lambda: waits.pop(0)())
    await station.load(wait=False)
    await advance(590, step=10)
    assert len(waits) == 1
    await advance(120, step=10)
    await settle(hass, advance, 20)
    assert waits == []
    assert rain(server) == 0.4


@pytest.mark.parametrize("migrating", [True, False])
async def test_a_recorder_that_is_busy(
    hass, server, sensors, station, past, advance, written, migrating
):
    """After an update of Home Assistant, it may convert its database for hours."""
    await past([(-900, "rain", 100.0)])
    written(asyncio.Event().wait)
    history.get_instance(hass).migration_in_progress = migrating
    await station.load(wait=False)
    await advance(3 * 3600, step=20)
    assert (issues(hass) == {}) is migrating


async def test_waits_for_what_is_on_its_way_to_the_database(
    hass, server, sensors, station, past, advance, written
):
    await past([(-900, "rain", 100.0), (-300, "rain", 100.4)])
    server.state["newest"] = NOW - 600
    is_written = asyncio.Event()
    written(is_written.wait)
    await station.load(wait=False)
    await settle(hass, advance)
    assert server.records == []
    is_written.set()
    await settle(hass, advance)
    assert rain(server) == 0.4


# Restarts


async def test_a_restart_of_home_assistant_makes_the_past_old(
    hass, server, sensors, station, past, advance, started_at
):
    """The gauge speaks before the thermometer, whose value is two hours old."""
    await past(
        [
            (-7500, "temperature", 21.0),
            (-7500, "rain", 100.0),
            (-60, "rain", 100.2),
            (-30, "temperature", 9.0),
        ]
    )
    await started_at(-90)
    server.state["newest"] = NOW - 7400
    await station.load(wait=False)
    await settle(hass, advance)
    assert [r["fields"] for r in server.records] == [
        {"rain": 0.2},
        {"temperature": 9.0, "rain": 0.0},
    ]


async def test_a_gauge_that_has_not_spoken_since_a_restart(
    hass, server, sensors, station, past, advance, started_at
):
    """Neither rain nor no rain."""
    await past([(-7500, "rain", 100.0), (-60, "temperature", 9.0), (-30, "rain", 100.2)])
    await started_at(-90)
    server.state["newest"] = NOW - 7400
    await station.load(wait=False)
    await settle(hass, advance)
    assert [r["fields"] for r in server.records] == [
        {"temperature": 9.0},
        {"temperature": 9.0, "rain": 0.2},
    ]


async def test_a_thermometer_that_died(hass, server, sensors, station, past, advance):
    """Its last value is in Home Assistant for ever, but it is not today's weather."""
    await past([(-500_000, "temperature", 21.0), (-9000, "rain", 100.0), (-100, "rain", 100.2)])
    server.state["newest"] = NOW - 200
    await station.load(wait=False)
    await settle(hass, advance)
    assert [r["fields"] for r in server.records] == [{"rain": 0.2}]


async def test_a_thermometer_that_dies_during_the_gap(
    hass, server, sensors, station, past, advance
):
    await past(
        [
            (-9000, "temperature", 21.0),
            (-9000, "rain", 100.0),
            (-6000, "rain", 100.2),
            (-3000, "rain", 100.4),
        ]
    )
    server.state["newest"] = NOW - 8000
    await station.load(wait=False)
    await settle(hass, advance)
    assert [r["fields"] for r in server.records] == [
        {"temperature": 21.0, "rain": 0.2},
        {"rain": 0.2},
    ]


async def test_a_gauge_that_says_nothing(hass, server, sensors, station, past, advance):
    """Many only speak when it rains: silence is no rain."""
    await past([(-90_000, "rain", 100.0), (-9000, "temperature", 1), (-100, "temperature", 2)])
    server.state["newest"] = NOW - 8000
    await station.load(wait=False)
    await settle(hass, advance)
    assert [r["fields"] for r in server.records] == [{"temperature": 2, "rain": 0.0}]


async def test_the_starts_of_home_assistant_are_in_utc(
    hass, server, station, started_at, monkeypatch
):
    monkeypatch.setenv("TZ", "Pacific/Kiritimati")
    time.tzset()
    try:
        await started_at(-90)
        starts = await get_instance(hass).async_add_executor_job(
            history._starts_of_home_assistant, hass, NOW - 100, NOW
        )
    finally:
        monkeypatch.undo()
        time.tzset()
    assert starts == [NOW - 90]


def test_the_starts_of_home_assistant_in_another_database(monkeypatch):
    """PostgreSQL gives them in the time zone of its server, and says which."""
    at = datetime.fromtimestamp(NOW, timezone(timedelta(hours=1)))
    session = MagicMock()
    session.query().filter().filter().all.return_value = [SimpleNamespace(start=at)]
    monkeypatch.setattr(history, "session_scope", lambda **_: nullcontext(session))
    assert history._starts_of_home_assistant(None, NOW - 100, NOW) == [NOW]


@pytest.mark.parametrize("window", [6 * 3600, 3600])
@pytest.mark.parametrize("since", [-40_000, -38_900])
async def test_a_thermometer_that_was_dead_for_a_while(
    hass, server, sensors, station, past, advance, monkeypatch, window, since
):
    """In the middle of the gap: it speaks again since."""
    monkeypatch.setattr(history, "WINDOW_S", window)
    await past(
        [
            (since, "temperature", 21.0),
            (-40_000, "rain", 100.0),
            (-34_000, "temperature", 21.0),  # says it again, then no more
            (-32_000, "rain", 100.2),
            (-28_000, "rain", 100.4),
            (-10_000, "temperature", 9.0),
            (-9_000, "rain", 100.6),
            (-10, "temperature", 9.5),
        ]
    )
    server.state["newest"] = NOW - 39_000
    await station.load(wait=False)
    await settle(hass, advance, 90)
    # Its first state is a record when it comes after the start.
    records = [r["fields"] for r in server.records if r["time"] > NOW - 38_000]
    assert records == [
        {"temperature": 21.0, "rain": 0.2},
        {"rain": 0.2},
        {"temperature": 9.0, "rain": 0.0},
        {"temperature": 9.0, "rain": 0.2},
        {"rain": 0.0, "temperature": 9.5},
    ]


@pytest.mark.parametrize("window", [6 * 3600, 1800])
async def test_silence_before_a_stop_of_home_assistant_is_not_known(
    hass, server, sensors, station, past, advance, started_at, monkeypatch, window
):
    """The recorder has no time to write that a value was said again."""
    monkeypatch.setattr(history, "WINDOW_S", window)
    await past(
        [
            (-9000, "temperature", 21.0),
            (-9000, "rain", 100.0),
            (-3000, "rain", 100.2),
            (-1000, "rain", 100.4),
            (-500, "temperature", 9.0),
        ]
    )
    await started_at(-1500)
    server.state["newest"] = NOW - 8900
    await station.load(wait=False)
    await settle(hass, advance, 60)
    assert [r["fields"] for r in server.records] == [
        {"temperature": 21.0, "rain": 0.2},
        {"rain": 0.2},
        {"temperature": 9.0, "rain": 0.0},
    ]


async def test_a_change_the_recorder_missed(hass, server, sensors, station, past, advance, freezer):
    """Its disk was full: what Home Assistant shows now is the weather."""
    await past([(-900, "temperature", 21.0), (-900, "rain", 100.0)])
    get_instance(hass).set_enable(False)
    freezer.move_to(dt_util.utc_from_timestamp(NOW - 300))
    sensors("temperature", 5.0)
    sensors("rain", 100.4)
    await get_instance(hass).async_block_till_done()
    freezer.move_to(dt_util.utc_from_timestamp(NOW))
    get_instance(hass).set_enable(True)
    server.state["newest"] = NOW - 600
    await station.load(wait=False)
    await settle(hass, advance)
    sensors("rain", 100.6)
    await advance(70)
    assert server.records[-1]["fields"] == {"temperature": 5.0, "rain": 0.6}


async def test_a_state_that_is_gone_at_the_end(
    hass, server, sensors, station, past, advance, freezer
):
    await past([(-900, "temperature", 21.0), (-900, "rain", 100.0)])
    get_instance(hass).set_enable(False)
    hass.states.async_remove(sensors.entities["temperature"].entity_id)
    await get_instance(hass).async_block_till_done()
    get_instance(hass).set_enable(True)
    server.state["newest"] = NOW - 600
    await station.load(wait=False)
    await settle(hass, advance)
    sensors("rain", 100.6)
    await advance(70)
    assert server.records[-1]["fields"] == {"rain": 0.6}


async def test_a_thermometer_that_repeats_itself_is_alive(
    hass, server, sensors, station, past, advance
):
    """The recorder has nothing of it for hours, but Home Assistant heard it."""
    same = [(-9000 + 600 * i, "temperature", 21.0) for i in range(15)]
    await past([*same, (-9000, "rain", 100.0), (-100, "rain", 100.2)])
    server.state["newest"] = NOW - 200
    await station.load(wait=False)
    await settle(hass, advance)
    assert [r["fields"] for r in server.records] == [{"temperature": 21.0, "rain": 0.2}]


async def test_before_the_first_upload(hass, server, sensors, station, advance):
    """The server was away, and Home Assistant started again: nothing was sent yet."""
    server.refuse(None)
    await station.load()
    sensors("rain", 100.0)
    await advance(30)
    sensors("rain", 101.0)
    await advance(60)
    assert server.records == []
    assert await hass.config_entries.async_unload(station.entry_id)
    await station.load(wait=False)
    await settle(hass, advance)
    assert rain(server) == 1.0


# Counters at the start of a catch-up


async def test_a_gauge_away_for_a_night(hass, server, sensors, station, past, advance):
    """What it rose by belongs to no known day: as live."""
    await past(
        [
            (-60_000, "rain", 100.0),
            (-50_000, "rain", "unavailable"),
            (-3500, "temperature", 1),
            (-1000, "rain", 130.0),
            (-500, "rain", 130.2),
        ]
    )
    server.state["newest"] = NOW - 3000
    await station.load(wait=False)
    await settle(hass, advance)
    assert rain(server) == 0.2


async def test_a_gauge_removed_for_a_while(hass, server, sensors, station, past, advance, freezer):
    await past([(-5000, "rain", 100.0)])
    freezer.move_to(dt_util.utc_from_timestamp(NOW - 4000))
    hass.states.async_remove(sensors.entities["rain"].entity_id)
    await get_instance(hass).async_block_till_done()
    await past([(-1000, "rain", 100.6)])
    server.state["newest"] = NOW - 3000
    await station.load(wait=False)
    await settle(hass, advance)
    assert rain(server) == 0.6


async def test_a_dry_spell_longer_than_the_recorder(hass, server, sensors, station, past, advance):
    """Its only state was purged, but Home Assistant still shows it."""
    await past([(-2_000_000, "rain", 100.0), (-900, "temperature", 5)])

    await hass.services.async_call("recorder", "purge", {"keep_days": 1}, blocking=True)
    await get_instance(hass).async_block_till_done()
    server.state["newest"] = NOW - 600
    await station.load(wait=False)
    sensors("rain", 100.6)
    await settle(hass, advance, 70)
    assert rain(server) == 0.6


async def test_a_quiet_night_then_rain(hass, server, sensors, station, past, advance):
    """The gauge was there all night: this is this morning's rain, not an unknown day's."""
    # Midnight in the tests' zone is at 8:00 UTC, four hours before NOW.
    quiet = [(-60_000 + 600 * i, "rain", 100.0) for i in range(97)]
    await past([*quiet, (-1000, "rain", 102.0)])
    server.state["newest"] = NOW - 50_000
    await station.load(wait=False)
    await settle(hass, advance)
    assert rain(server) == 2.0


# The clock


async def test_a_clock_that_was_ahead(hass, server, sensors, station, advance, jump):
    jump(86_400)
    server.clock_lag = 86_400
    await station.load()
    assert "clock" in issues(hass)
    server.refuse(400, "future_timestamp")
    sensors("temperature", 1)
    await advance(70)
    jump(-86_400)
    server.clock_lag = 0
    for i in range(8):
        await advance(1000, step=20)
        sensors("temperature", 2 + i)
        await settle(hass, advance, 3)
    await advance(120, step=5)
    assert issues(hass) == {}
    assert server.values("temperature")[-1] == 9
    assert all(r["time"] < NOW + 20_000 for r in server.records)


async def test_a_clock_that_goes_back(hass, server, sensors, station, advance, jump):
    """Before anything was sent: only the times of the records tell."""
    jump(86_400)
    server.clock_lag = 86_400
    await station.load()
    sensors("temperature", 1)
    await advance(20)
    jump(-86_400)
    server.clock_lag = 0
    await advance(60)
    sensors("temperature", 2)
    await settle(hass, advance)
    sensors("temperature", 3)
    await advance(90)
    assert server.values("temperature")[-1] == 3
    assert all(r["time"] <= NOW + 300 for r in server.records)
    assert issues(hass) == {}


async def test_a_clock_that_was_behind(hass, server, sensors, station, past, advance, jump):
    """What is due does not wait for a time that the old clock said."""
    await past([(-900, "temperature", 5)])
    server.state["newest"] = NOW - 700
    jump(-50_000)
    server.clock_lag = -50_000
    await station.load(wait=False)
    await settle(hass, advance, 5)
    sensors("temperature", 6)
    await advance(20)
    jump(50_000)
    server.clock_lag = 0
    await advance(120)
    sensors("temperature", 7)
    await advance(150)
    assert server.values("temperature")[-1] == 7


async def test_the_daily_look_is_not_the_time_of_the_day(
    hass, server, sensors, station, advance, jump
):
    await station.load()
    jump(2 * 86_400)
    await advance(180)
    assert server.gets == []


async def test_a_clock_that_goes_wrong(hass, server, sensors, station, advance, jump, caplog):
    """The server refuses the records of tomorrow: nobody drops them, the user is told."""
    await station.load()
    sensors("temperature", 1)
    await advance(70)
    jump(86_400)
    server.clock_lag = 86_400
    server.refuse(400, "future_timestamp", times=50)
    for i in range(30):
        sensors("temperature", 2 + i)
        await settle(hass, advance, 3)
        await advance(60, step=5)
    assert issues(hass) == {"clock": {"name": "Garden", "minutes": "1440"}}
    assert len(ours(caplog, "WARNING")) == 1
    assert len(server.requests) < 30


async def test_a_clock_behind_the_last_record(hass, server, sensors, station, past, advance, jump):
    """A Raspberry Pi before it knows the time. What the counters said still counts."""
    await past([(-900, "rain", 100.0), (-800, "temperature", 5)])
    server.state["newest"] = NOW - 700
    jump(-50_000)
    server.clock_lag = -50_000
    sensors("rain", 101.0)
    await station.load(wait=False)
    await settle(hass, advance, 5)
    await advance(300, step=5)
    jump(50_000)
    server.clock_lag = 0
    sensors("rain", 101.2)
    await advance(130)
    assert rain(server) == 1.2
    # Not a new start every minute until the clock is right.
    assert len(server.gets) <= 1


# The server


async def test_the_size_of_requests_is_read_again_every_day(
    hass, server, sensors, station, advance
):
    await station.load()
    server.refuse(413, "too_many_records", times=2)
    for i in range(4):
        sensors("temperature", i)
        await advance(16)
    await advance(60)
    assert len(server.records) == 4
    assert station.runtime_data._max_records == 1
    await advance(24 * 3600, step=60)
    assert station.runtime_data._max_records == 500


async def test_a_proxy_that_finds_everything_too_large(
    hass, server, sensors, station, advance, caplog
):
    """Not our server's word: nothing is dropped."""
    await station.load()
    server.refuse(413, times=6)
    for i in range(4):
        sensors("temperature", i)
        await advance(16)
    await advance(3600, step=10)
    assert server.values("temperature") == [0, 1, 2, 3]
    assert len(ours(caplog, "WARNING")) == 1


async def test_a_refusal_of_the_uploads_only(hass, server, sensors, station, advance, caplog):
    """``/state`` answers, but not the uploads: not "work again" every hour."""
    await station.load(wait=False)
    server.refuse(404, times=20)
    for i in range(6):
        sensors("temperature", i)
        await settle(hass, advance, 5)
        await advance(3700, step=20)
    assert len(ours(caplog, "WARNING")) == 1
    assert ours(caplog, "INFO") == []
    server.answers.clear()
    await advance(3800, step=20)
    sensors("temperature", 99)
    await advance(70)
    assert server.values("temperature")[-1] == 99
    assert len(ours(caplog, "INFO")) == 1
    # Then a failure of /state alone is over as soon as it answers.
    assert not station.runtime_data._is_post_refused


# The entities


async def test_a_unit_that_does_not_fit_from_the_only_sensor(
    hass, server, sensors, station, advance
):
    await station.load()
    sensors("temperature", 50, unit="%")
    await advance(5)
    assert list(issues(hass)) == ["wrong_unit"]


async def test_twins_made_after_a_restart(hass, server, station, advance):
    """After a change of units, the ecowitt integration makes the new entities when the gateway
    first speaks, a minute after everything has started."""
    owner = MockConfigEntry(domain="ecowitt")
    owner.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("ecowitt", "gw")}
    )

    def make(key):
        return er.async_get(hass).async_get_or_create(
            "sensor", "ecowitt", f"GW-{key}", config_entry=owner, device_id=device.id
        )

    source = {"entity": make("tempf").id, "field": "temperature", "daily": False}
    hass.config_entries.async_update_entry(station, options=station.options | {"sources": [source]})
    await station.load()
    await settle(hass, advance)
    celsius = make("tempc")
    make("humidity")
    hass.states.async_set(celsius.entity_id, "10", {"unit_of_measurement": "°C"})
    await settle(hass, advance)
    hass.states.async_set(celsius.entity_id, "11", {"unit_of_measurement": "°C"})
    await advance(90)
    assert server.values("temperature")[-1] == 11


async def test_another_new_entity_changes_nothing(hass, server, station, advance):
    await station.load()
    er.async_get(hass).async_get_or_create("sensor", "mqtt", "another")
    before = station.runtime_data
    await advance(30)
    await hass.async_block_till_done()
    assert station.runtime_data is before
