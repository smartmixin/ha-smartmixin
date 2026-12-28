"""What came before the station: Home Assistant's long-term statistics, then the recorder."""

from __future__ import annotations

import json
from itertools import pairwise
from pathlib import Path

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.components.recorder.tasks import SynchronizeTask
from homeassistant.util import dt as dt_util

from custom_components.smartmixin import hours as module
from custom_components.smartmixin.builder import Source
from custom_components.smartmixin.hours import async_read_hours

from .conftest import LOADS_THE_INTEGRATION
from .conftest_uploads import NOW, rain

pytestmark = LOADS_THE_INTEGRATION
SPEC = Path(__file__).parent / "fixtures" / "backend" / "homeassistant-spec"
HOUR, DAY = 3600, 24 * 3600
CLASSES = {
    "°C": "temperature",
    "°F": "temperature",
    "mm": "distance",
    "in": "distance",
    "km/h": "speed",
    "m/s": "speed",
    "hPa": "pressure",
}


@pytest.fixture
def hourly(hass, recorder_mock):
    """Statistics of an entity: ``{start of the hour: {"mean": …} or {"sum": …, "state": …}}``."""

    async def add(entity_id, unit, hours, mean=StatisticMeanType.ARITHMETIC):
        counts = any("sum" in hour for hour in hours.values())
        async_import_statistics(
            hass,
            {
                "source": "recorder",
                "statistic_id": entity_id,
                "name": None,
                "unit_of_measurement": unit,
                "unit_class": CLASSES.get(unit),
                "mean_type": StatisticMeanType.NONE if counts else mean,
                "has_sum": counts,
            },
            [{"start": dt_util.utc_from_timestamp(at), **row} for at, row in hours.items()],
        )
        # async_block_till_done does not wait for what is being done.
        done = hass.loop.create_future()
        get_instance(hass).queue_task(SynchronizeTask(done))
        await done

    return add


@pytest.fixture
async def garden(hourly, sensors):
    """Three hours of a garden, thirty days ago, with one hour without Home Assistant, then the
    last one that the recorder does not have in full."""
    first = NOW - 30 * DAY
    temperature, gauge = (sensors.entities[n].entity_id for n in ("temperature", "rain"))
    await hourly(
        temperature,
        "°C",
        {first + h * HOUR: {"mean": 10 + h, "min": 0, "max": 99} for h in (0, 1, 3)}
        | {NOW - 3 * HOUR: {"mean": 1.5}},
    )
    await hourly(
        gauge,
        "mm",
        {
            first: {"sum": 1.4, "state": 100.4},
            first + HOUR: {"sum": 2.0, "state": 101.0},
            first + 3 * HOUR: {"sum": 2.0, "state": 101.0},
            NOW - 3 * HOUR: {"sum": 4.0, "state": 103.0},
        },
    )
    return first


@pytest.fixture
def with_the_past(hass, station):
    hass.config_entries.async_update_entry(
        station, options={**station.options, "past_readings": True}
    )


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
        {"time": garden + HOUR, "span_s": HOUR, "fields": {"temperature": 10, "rain": 1.4}},
        {"time": garden + 2 * HOUR, "span_s": HOUR, "fields": {"temperature": 11, "rain": 0.6}},
        {"time": garden + 4 * HOUR, "span_s": HOUR, "fields": {"temperature": 13, "rain": 0.0}},
        {"time": NOW - 2 * HOUR, "span_s": HOUR, "fields": {"temperature": 1.5, "rain": 2.0}},
        {"time": NOW - 1.5 * HOUR, "span_s": 1800, "fields": {"temperature": 3, "rain": 0.0}},
        {"time": NOW - HOUR, "span_s": 1800, "fields": {"temperature": 3, "rain": 0.2}},
        {"time": NOW - 600, "span_s": 3000, "fields": {"temperature": 2, "rain": 0.0}},
    ]
    sensors("temperature", 3)
    await advance(90)
    assert server.records[-1]["fields"] == {"temperature": 3, "rain": 0.0}


async def test_only_when_the_user_wants_it(server, station, garden, past, advance):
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
        {NOW - h * HOUR: {"sum": 50.0, "state": 100.0} for h in range(2, 20)},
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
    await hourly("sensor.r", "in", {NOW - DAY: {"sum": 1.0, "state": 3.0}})
    for entity_id, unit in (("sensor.t", "°C"), ("sensor.r", "mm")):
        hass.states.async_set(entity_id, "1", {"unit_of_measurement": unit})
    sources = [Source("sensor.t", "temperature"), Source("sensor.r", "rain")]
    (record,) = await read(hass, sources, NOW - 2 * DAY, NOW)
    assert record["fields"] == {"temperature": 10.0, "rain": 25.4}


async def test_a_correction_of_a_counter_is_not_rain(hass, hourly):
    await hourly(
        "sensor.r",
        "mm",
        {NOW - DAY: {"sum": 5.0, "state": 5.0}, NOW - DAY + HOUR: {"sum": 4.0, "state": 4.0}},
    )
    records = await read(hass, [Source("sensor.r", "rain")], NOW - 2 * DAY, NOW)
    assert [r["fields"]["rain"] for r in records] == [5.0, 0.0]


async def test_what_an_average_does_not_say_is_left_out(hass, hourly):
    """The distance or the time of the last strike, and a unit that does not fit."""
    await hourly("sensor.d", "km", {NOW - DAY: {"mean": 12.0}})
    await hourly("sensor.h", "g/m³", {NOW - DAY: {"mean": 12.0}})
    sources = [Source("sensor.d", "lightning_distance"), Source("sensor.h", "humidity")]
    assert await read(hass, sources, NOW - 2 * DAY, NOW) == []


async def test_reads_in_pieces(hass, hourly, monkeypatch):
    monkeypatch.setattr(module, "PIECE_S", 5 * HOUR)
    await hourly(
        "sensor.r", "mm", {NOW - h * HOUR: {"sum": 24.0 - h, "state": 1} for h in range(1, 25)}
    )
    records = await read(hass, [Source("sensor.r", "rain")], NOW - DAY, NOW)
    assert [r["time"] for r in records] == [NOW - DAY + h * HOUR for h in range(1, 25)]
    # The first hour of each piece goes on from the piece before.
    assert [r["fields"]["rain"] for r in records] == [0.0] + [1.0] * 23
