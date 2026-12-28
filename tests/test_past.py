"""What came before the station: Home Assistant's long-term statistics, then the recorder."""

from __future__ import annotations

import json
from itertools import pairwise
from pathlib import Path

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.db_schema import StatisticsMeta
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.tasks import StatisticsTask, SynchronizeTask
from homeassistant.components.recorder.util import session_scope
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.smartmixin import hours as module
from custom_components.smartmixin.api import SmartMixinClient
from custom_components.smartmixin.builder import Source
from custom_components.smartmixin.hours import async_read_hours

from .conftest import LOADS_THE_INTEGRATION
from .conftest_uploads import DAY, HOUR, NOW, rain

pytestmark = LOADS_THE_INTEGRATION
SPEC = Path(__file__).parent / "fixtures" / "backend" / "homeassistant-spec"


async def test_the_hours_then_the_details_then_live(
    hass, server, sensors, station, with_the_past, garden, past, advance
):
    await past(
        [
            (-3 * HOUR, "temperature", 1),
            (-3 * HOUR, "rain", 103.0),
            (-1.5 * HOUR, "temperature", 3),
            (-HOUR, "rain", 103.2),
            (-600, "temperature", 2),
        ]
    )
    await station.load(wait=False)
    await advance(30)
    assert server.records == [
        {"time": garden + HOUR, "span_s": HOUR, "fields": {"temperature": 10}},
        {"time": garden + 2 * HOUR, "span_s": HOUR, "fields": {"temperature": 11, "rain": 0.6}},
        {"time": garden + 4 * HOUR, "span_s": HOUR, "fields": {"temperature": 13, "rain": 0.0}},
        # A month later: when it rained is not known.
        {"time": NOW - 2 * HOUR, "span_s": HOUR, "fields": {"temperature": 1.5, "rain": 0.0}},
        {"time": NOW - 1.5 * HOUR, "span_s": 1800, "fields": {"temperature": 3, "rain": 0.0}},
        {"time": NOW - HOUR, "span_s": 1800, "fields": {"temperature": 3, "rain": 0.2}},
        {"time": NOW - 600, "span_s": 3000, "fields": {"temperature": 2, "rain": 0.0}},
    ]
    sensors("temperature", 3)
    await advance(90)
    assert server.records[-1]["fields"] == {"temperature": 3, "rain": 0.0}


async def test_only_when_the_user_wants_it(server, station, just_added, garden, past, advance):
    await past([(-HOUR, "temperature", 1)])
    await station.load(wait=False)
    await advance(90)
    assert server.records == []


async def test_no_further_back_than_the_server_takes(
    server, station, with_the_past, garden, past, advance
):
    server.state["backfill_max_days"] = 29
    await past([(-3 * HOUR, "temperature", 1)])
    await station.load(wait=False)
    await advance(30)
    # Not the garden of thirty days ago.
    assert [r["time"] - NOW for r in server.records] == [-3 * HOUR]


async def test_goes_on_where_it_stopped(server, station, garden, past, advance):
    """Home Assistant restarted in the middle: whatever the choice was, no hole."""
    server.state["newest"] = garden + HOUR
    await past([(-3 * HOUR, "temperature", 1), (-600, "temperature", 2)])
    await station.load(wait=False)
    await advance(30)
    assert [r["time"] - garden for r in server.records[:2]] == [2 * HOUR, 4 * HOUR]
    assert server.records[-1]["time"] == NOW - 600


async def test_a_month_without_the_server(server, station, garden, past, advance):
    """The recorder has forgotten the start of the outage. The hour that it cut is left out: a
    part of its rain has been sent."""
    server.state["newest"] = garden + HOUR + 1800
    await past([(-600, "temperature", 2)])
    await station.load(wait=False)
    await advance(30)
    assert [r["time"] - garden for r in server.records[:1]] == [4 * HOUR]


async def test_details_only_when_they_go_back_as_far(
    server, sensors, hourly, station, with_the_past, past, advance
):
    """A Home Assistant younger than what its recorder keeps."""
    await hourly(sensors.entities["temperature"].entity_id, "°C", {NOW - 3 * HOUR: {"mean": 5.5}})
    await past([(-3 * HOUR + 60, "temperature", 5), (-2 * HOUR, "temperature", 6)])
    await station.load(wait=False)
    await advance(30)
    assert [(r["time"] - NOW, r["fields"]["temperature"]) for r in server.records] == [
        (-3 * HOUR + 60, 5),
        (-2 * HOUR, 6),
    ]


async def test_no_statistics_at_all(server, station, with_the_past, past, advance):
    await past([(-HOUR, "temperature", 5), (-HOUR, "rain", 7.0), (-600, "rain", 7.2)])
    await station.load(wait=False)
    await advance(30)
    assert [r["time"] - NOW for r in server.records] == [-HOUR, -600]
    assert rain(server) == 0.2


async def test_the_first_rain_after_a_long_dry_spell(
    hass, server, sensors, hourly, station, past, advance
):
    """The gauge has not changed for longer than the recorder keeps, which knows nothing of it
    any more: the statistics do."""
    await hourly(
        sensors.entities["rain"].entity_id,
        "mm",
        {NOW - h * HOUR: {"sum": 50.0, "state": 100.0} for h in range(3, 20)}
        # The hour under way: what it ends with came after.
        | {NOW - 2 * HOUR: {"sum": 50.3, "state": 100.3}},
    )
    server.state["newest"] = NOW - 5400
    await past([(-3 * DAY, "temperature", 1), (-HOUR, "rain", 100.6)])
    await station.load(wait=False)
    await advance(30)
    assert rain(server) == 0.6


async def test_a_long_past_goes_in_pieces(
    server, sensors, hourly, station, with_the_past, past, advance
):
    first = NOW - 90 * DAY
    await hourly(
        sensors.entities["temperature"].entity_id,
        "°C",
        {first + h * HOUR: {"mean": h % 24} for h in range(80 * 24)},
    )
    await past([(-HOUR, "temperature", 5)])
    await station.load(wait=False)
    await advance(60)
    times = [r["time"] for r in server.records]
    assert len(times) == 80 * 24 + 1
    assert times == sorted(set(times))
    assert max(len(body["records"]) for body in server.bodies) <= 500
    assert min(b - a for a, b in pairwise(server.posts)) >= 2


async def read(hass, sources, start, end):
    entities = {source.entity: source.entity for source in sources}
    return [
        record.to_json()
        async for records in async_read_hours(hass, entities, sources, start, end)
        for record in records
    ]


async def test_the_reference_body(hass, hourly):
    """The hours that the server was tested with."""
    body = json.loads((SPEC / "hourly_backfill.body.json").read_text("utf-8"))["records"]
    units = {
        "temperature": "°C",
        "humidity": "%",
        "pressure_sea_level": "hPa",
        "wind_speed": "m/s",
        "wind_dir": "°",
        "wind_gust": "m/s",
        "rain": "mm",
        "lightning_strike_count": None,
    }
    total = dict.fromkeys(units, 0.0)
    for field, unit in units.items():
        hours = {}
        for record in body:
            value = record["fields"].get(field)
            if value is None:
                continue
            start = record["time"] - HOUR
            if field in ("rain", "lightning_strike_count"):
                total[field] += value
                hours.setdefault(start - HOUR, {"sum": 0.0, "state": 0.0})
                hours[start] = {"sum": total[field], "state": total[field]}
            elif field == "wind_gust":
                hours[start] = {"mean": value / 2, "max": value}
            else:
                hours[start] = {"mean": value}
        mean = StatisticMeanType.CIRCULAR if unit == "°" else StatisticMeanType.ARITHMETIC
        await hourly(f"sensor.{field}", unit, hours, mean)
    sources = [Source(f"sensor.{field}", field) for field in units]
    records = await read(hass, sources, body[0]["time"] - HOUR, body[-1]["time"])
    assert [r["time"] for r in records] == [r["time"] for r in body]
    for record, expected in zip(records, body, strict=True):
        assert record["span_s"] == expected["span_s"]
        assert record["fields"] == pytest.approx(expected["fields"])


async def test_an_ordinary_average_of_a_direction_is_not_one(hass, hourly):
    """350° and 10° would give a southerly wind."""
    await hourly("sensor.wind_dir", "°", {NOW - DAY: {"mean": 180.0}})
    assert await read(hass, [Source("sensor.wind_dir", "wind_dir")], NOW - 2 * DAY, NOW) == []


async def test_the_unit_is_that_of_the_statistics(hass, hourly):
    """Whatever the entity shows today."""
    await hourly("sensor.t", "°F", {NOW - DAY: {"mean": 50.0}})
    await hourly(
        "sensor.r",
        "in",
        {NOW - DAY - HOUR: {"sum": 0.0, "state": 2.0}, NOW - DAY: {"sum": 1.0, "state": 3.0}},
    )
    for entity_id, unit in (("sensor.t", "°C"), ("sensor.r", "mm")):
        hass.states.async_set(entity_id, "1", {"unit_of_measurement": unit})
    sources = [Source("sensor.t", "temperature"), Source("sensor.r", "rain")]
    (record,) = await read(hass, sources, NOW - DAY, NOW)
    assert record["fields"] == {"temperature": 10.0, "rain": 25.4}


async def test_statistics_that_do_not_name_their_kind_of_unit(hass, hourly):
    await hourly("sensor.t", "°F", {NOW - DAY: {"mean": 50.0}})

    def forget():
        with session_scope(hass=hass) as session:
            session.query(StatisticsMeta).update({StatisticsMeta.unit_class: None})

    await get_instance(hass).async_add_executor_job(forget)
    hass.states.async_set("sensor.t", "1", {"unit_of_measurement": "°C"})
    (record,) = await read(hass, [Source("sensor.t", "temperature")], NOW - 2 * DAY, NOW)
    assert record["fields"] == {"temperature": 10.0}


async def test_a_no_for_a_station_that_was_used_long_ago(
    server, sensors, hourly, station, just_added, past, advance
):
    """Its last reading is two years old: what happened since is not for SmartMixin."""
    await hourly(
        sensors.entities["temperature"].entity_id,
        "°C",
        {NOW - 700 * DAY + h * HOUR: {"mean": 5} for h in range(1000)},
    )
    server.state |= {"newest": NOW - 700 * DAY, "oldest": NOW - 800 * DAY}
    await past([(-HOUR, "temperature", 5)])
    await station.load(wait=False)
    sensors("temperature", 6)
    await advance(90)
    assert [r["fields"] for r in server.records] == [{"temperature": 6}]
    assert server.records[0]["time"] >= NOW


async def test_the_recorder_forgets_a_day_meanwhile(
    hass, server, sensors, hourly, station, with_the_past, past, advance, monkeypatch
):
    """The hours take minutes to send, and the purge comes: what it takes is sent as hours."""
    await hourly(
        sensors.entities["temperature"].entity_id,
        "°C",
        {NOW - h * HOUR: {"mean": h} for h in range(1, 60)},
    )
    await past([(-h * HOUR / 2, "temperature", h) for h in range(1, 80)])
    post = SmartMixinClient.async_post

    async def purge(client, body):
        get_instance(hass).states_manager._oldest_ts = NOW - 20 * HOUR
        return await post(client, body)

    monkeypatch.setattr(SmartMixinClient, "async_post", purge)
    await station.load(wait=False)
    await advance(60)
    times = [r["time"] for r in server.records]
    assert times == sorted(times)
    assert max(b - a for a, b in pairwise(times)) <= HOUR


GAUGE = {
    "unit_of_measurement": "mm",
    "state_class": "total_increasing",
    "device_class": "precipitation",
}


@pytest.fixture
def lived(hass, freezer, recorder_mock):
    """Lives the states of a gauge, ``(seconds from the start, state)``, with the statistics that
    Home Assistant itself makes of them. Gives the rain of each hour."""

    async def live(states, hours, *, daily=False, start=NOW - 5 * DAY):
        assert await async_setup_component(hass, "sensor", {})
        freezer.move_to(dt_util.utc_from_timestamp(start))
        states = sorted(states, key=lambda state: state[0])
        for at in range(0, hours * HOUR, 300):
            while states and states[0][0] < at + 300:
                seconds, state = states.pop(0)
                freezer.move_to(dt_util.utc_from_timestamp(start + seconds))
                hass.states.async_set("sensor.r", str(state), GAUGE)
            freezer.move_to(dt_util.utc_from_timestamp(start + at + 300))
            await get_instance(hass).async_block_till_done()
            done = hass.loop.create_future()
            begun = dt_util.utc_from_timestamp(start + at)
            get_instance(hass).queue_task(StatisticsTask(begun, False))
            get_instance(hass).queue_task(SynchronizeTask(done))
            await done
        sources = [Source("sensor.r", "rain", daily=daily)]
        records = await read(hass, sources, start, start + hours * HOUR)
        return {(r["time"] - start) // HOUR: r["fields"]["rain"] for r in records}

    return live


async def test_a_gauge_that_shows_nothing_for_a_moment(lived):
    """For Home Assistant, it was reset, and what it shows afterwards is rain."""
    rain_of = await lived([(10, 118.0), (HOUR + 1800, 0), (HOUR + 1860, 118.4)], 3)
    assert rain_of == {2: 0.4, 3: 0.0}


async def test_a_gauge_that_shows_nothing_at_the_end_of_an_hour(lived):
    rain_of = await lived([(10, 118.0), (2 * HOUR - 60, 0), (2 * HOUR + 60, 118.0)], 4)
    assert sum(rain_of.values()) == 0


async def test_a_gauge_that_wavers(lived):
    states = [(10 + h * HOUR, 100.0 - 5 * (h % 2)) for h in range(6)]
    assert sum((await lived(states, 6)).values()) == 0


async def test_a_gauge_that_was_away(lived):
    """Two days: which one it rained is not known. As for the live readings."""
    states = [(10, 100.0), (HOUR, "unavailable"), (50 * HOUR + 60, 160.0), (51 * HOUR, 160.6)]
    rain_of = await lived(states, 52)
    assert {h: r for h, r in rain_of.items() if r} == {52: 0.6}


async def test_a_gauge_that_starts_again(lived):
    states = [(10, 50.0), (HOUR + 10, 51.0), (2 * HOUR + 10, 0.4), (3 * HOUR + 10, 1.0)]
    assert sum((await lived([*states, (4 * HOUR + 10, 1.2)], 5)).values()) == 2.2


async def test_a_daily_gauge(lived):
    """The time zone of the tests is behind UTC: midnight there is at 8:00."""
    start = NOW - 5 * DAY - 6 * HOUR  # 6:00 UTC
    states = [(10, 5.0), (HOUR + 10, 6.0), (2 * HOUR + 10, 0.0), (2 * HOUR + 600, 0.8)]
    rain_of = await lived([*states, (3 * HOUR + 10, 1.0)], 4, daily=True, start=start)
    assert rain_of == {2: 1.0, 3: 0.8, 4: 0.2}


async def test_what_an_average_does_not_say_is_left_out(hass, hourly):
    """The distance or the time of the last strike, and a unit that does not fit."""
    await hourly("sensor.d", "km", {NOW - DAY: {"mean": 12.0}})
    await hourly("sensor.h", "g/m³", {NOW - DAY: {"mean": 12.0}})
    sources = [Source("sensor.d", "lightning_distance"), Source("sensor.h", "humidity")]
    assert await read(hass, sources, NOW - 2 * DAY, NOW) == []


async def test_reads_in_pieces(hass, hourly, monkeypatch):
    monkeypatch.setattr(module, "PIECE_S", 5 * HOUR)
    await hourly(
        "sensor.r",
        "mm",
        {NOW - h * HOUR: {"sum": 30.0 - h, "state": 30.0 - h} for h in range(1, 28)},
    )
    records = await read(hass, [Source("sensor.r", "rain")], NOW - DAY, NOW)
    assert [r["time"] for r in records] == [NOW - DAY + h * HOUR for h in range(1, 25)]
    # The first hour of each piece goes on from the piece before.
    assert [r["fields"]["rain"] for r in records] == [1.0] * 24


async def test_a_dropout_where_the_details_start(
    server, sensors, hourly, station, with_the_past, past, advance
):
    """Two minutes at zero, around the end of the last hour."""
    await hourly(
        sensors.entities["rain"].entity_id,
        "mm",
        {NOW - h * HOUR: {"sum": 0.0, "state": 40.0} for h in range(4, 50)}
        | {NOW - 3 * HOUR: {"sum": 0.0, "state": 0.0}},
    )
    await past(
        [
            (-3 * HOUR + 60, "temperature", 1),
            (-3 * HOUR + 61, "rain", 40.0),
            (-2 * HOUR - 60, "rain", 0.0),
            (-2 * HOUR + 60, "rain", 40.0),
            (-600, "rain", 40.2),
        ]
    )
    await station.load(wait=False)
    await advance(90)
    assert rain(server) == 0.2


async def test_a_dropout_of_hours_at_the_edge_of_a_piece(hass, hourly, monkeypatch):
    levels = [40, 40, 40, 0, 0, 0, 40, 40.2]
    first = NOW - DAY
    await hourly(
        "sensor.gauge",
        "mm",
        {first + h * HOUR: {"sum": 0.0, "state": float(v)} for h, v in enumerate(levels)},
    )
    for piece in range(1, 10):
        monkeypatch.setattr(module, "PIECE_S", piece * HOUR)
        records = [
            record
            async for some in async_read_hours(
                hass, {"sensor.gauge": "gauge"}, [Source("gauge", "rain")], first, NOW
            )
            for record in some
        ]
        assert round(sum(r.fields.get("rain", 0) for r in records), 3) == 0.2, piece


@pytest.mark.parametrize("ahead", [HOUR, 300 * DAY])
async def test_a_station_added_while_the_clock_was_ahead(
    server, sensors, station, past, advance, ahead
):
    object.__setattr__(station, "created_at", dt_util.utc_from_timestamp(NOW + ahead))
    server.state |= {"newest": NOW - 600, "oldest": NOW - 900 * DAY}
    await past([(-HOUR, "temperature", 5)])
    await station.load(wait=False)
    for minute in range(5):
        sensors("temperature", minute)
        await advance(60)
    assert len(server.records) >= 4


async def test_a_used_station_no_further_back_than_the_server_takes(
    server, station, with_the_past, garden, past, advance
):
    server.state |= {"newest": garden, "oldest": garden - DAY, "backfill_max_days": 10}
    await past([(-2 * HOUR, "temperature", 5)])
    await station.load(wait=False)
    await advance(60)
    assert server.records
    assert min(r["time"] for r in server.records) > NOW - 10 * DAY
