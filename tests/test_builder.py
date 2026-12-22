"""Entity states into records."""

from __future__ import annotations

import json
from itertools import pairwise
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from custom_components.smartmixin.builder import Observation, RecordBuilder, Source, replay

SPEC = Path(__file__).parent / "fixtures" / "backend" / "homeassistant-spec"
UTC = ZoneInfo("UTC")
T0 = 1797940800  # 2026-12-22 12:00 UTC

TEMP = Source("temp", "temperature")
HUM = Source("hum", "humidity")
GUST = Source("gust", "wind_gust")
RAIN = Source("rain", "rain")
UNITS = {"temp": "°C", "hum": "%", "gust": "m/s", "rain": "mm"}


def see(entity, state, at):
    return Observation(T0 + at, entity, str(state), UNITS[entity])


def build(*observations, sources=(TEMP, HUM, GUST, RAIN), until=10_000, seeds=(), **kwargs):
    builder = RecordBuilder(sources, zone=UTC, **kwargs)
    for seed in seeds:
        builder.seed(seed)
    return [
        (r.time - T0, r.span_s, dict(r.fields)) for r in replay(builder, observations, T0 + until)
    ]


def test_a_burst_is_one_record():
    """An Ecowitt gateway updates every entity at once."""
    records = build(
        see("temp", 4.2, 0), see("hum", 91, 0.4), see("temp", 4.3, 60), see("hum", 90, 60.9)
    )
    assert records == [
        (0, 15, {"temperature": 4.2, "humidity": 91}),
        (60, 60, {"temperature": 4.3, "humidity": 90}),
    ]


def test_a_record_holds_every_current_value():
    """Not only the one that changed."""
    records = build(see("temp", 4.2, 0), see("hum", 91, 0), see("temp", 4.3, 60))
    assert records[1] == (60, 60, {"temperature": 4.3, "humidity": 91})


def test_records_are_at_least_15_seconds_apart():
    """Closer, the server drops one, and its rain with it."""
    changes = [see("temp", 4 + i / 10, i * 3) for i in range(41)]
    records = build(*changes)
    times = [time for time, _, _ in records]
    assert all(b - a >= 15 for a, b in pairwise(times))
    assert len(records) == 10
    # The last change is not lost.
    assert records[-1][2]["temperature"] == 8.0


def test_a_value_is_never_dated_before_it_was_seen():
    records = build(see("temp", 1, 0), see("temp", 2, 16.9), see("temp", 3, 40.2))
    assert [(time, fields["temperature"]) for time, _, fields in records] == [
        (0, 1),
        (16, 2),
        (40, 3),
    ]


def test_unavailable_values_are_left_out():
    records = build(
        see("temp", 4.2, 0), see("hum", 91, 0), see("hum", "unavailable", 30), see("temp", 4.3, 60)
    )
    assert records[1:] == [(60, 60, {"temperature": 4.3})]


def test_nothing_is_sent_when_nothing_is_available():
    assert build(see("temp", "unknown", 0), see("hum", "unavailable", 60)) == []


def test_the_strongest_gust_of_the_interval():
    records = build(
        see("gust", 3.0, 0), see("gust", 9.0, 5), see("gust", 4.0, 14), see("gust", 5.0, 40)
    )
    assert [fields["wind_gust"] for _, _, fields in records] == [3.0, 9.0, 5.0]


def test_rain_is_what_fell_since_the_previous_record():
    records = build(
        see("rain", 100.0, 0),
        see("temp", 4, 0),
        see("temp", 5, 60),
        see("rain", 100.2, 90),
        see("rain", 100.4, 95),
        see("temp", 6, 120),
    )
    # No earlier value to compare the first one to: no rain in it, not "no rain fell".
    assert [fields.get("rain") for _, _, fields in records] == [None, 0.0, 0.2, 0.2, 0.0]


def test_rain_that_falls_after_days_without_a_change():
    """The recorder only keeps changes. The counter did hold its value all along: this is not
    the return of a sensor that was away for days, whose rise would belong to no day."""
    day = 86400
    records = build(
        see("rain", 100.0, 0),
        *(see("temp", i % 7, i * 1800) for i in range(1, 144)),
        see("rain", 100.2, 3 * day),
        until=4 * day,
    )
    assert records[-1][2]["rain"] == 0.2


def test_an_absent_rain_gauge_does_not_say_no_rain():
    records = build(
        see("rain", 100.0, 0),
        see("temp", 4, 0),
        see("rain", "unavailable", 30),
        see("temp", 5, 60),
        see("rain", 101.0, 120),
        see("temp", 6, 120),
    )
    assert [fields.get("rain") for _, _, fields in records] == [None, None, 1.0]


@pytest.mark.parametrize(("zone", "rain"), [("UTC", 0.0), ("Etc/GMT-3", 0.6)])
def test_a_day_counter_uses_the_stations_midnight(zone, rain):
    """1.0 mm at 20:00 UTC, 0.6 at 23:00 UTC. Three hours east, that is 02:00 the next day:
    0.6 mm fell since midnight. In UTC it is the same day, and a counter that slips."""
    source = Source("rain", "rain", daily=True)
    builder = RecordBuilder([source], zone=ZoneInfo(zone), previous_time=T0 + 8 * 3600)
    builder.seed(see("rain", 1.0, 8 * 3600))
    (record,) = replay(builder, [see("rain", 0.6, 11 * 3600)], T0 + 86400)
    assert record.fields == {"rain": rain}


def test_seeds_are_a_start_not_a_record():
    """After a restart: the values and counters as they were at the last record sent."""
    records = build(
        see("rain", 100.6, 60),
        seeds=(see("rain", 100.0, 0), see("temp", 4.0, 0)),
        previous_time=T0,
    )
    assert records == [(60, 60, {"rain": 0.6, "temperature": 4.0})]


def test_span_is_the_time_since_the_last_record_sent():
    assert build(see("temp", 4, 100), previous_time=T0)[0][:2] == (100, 100)
    assert build(see("temp", 4, 5), previous_time=T0)[0][:2] == (15, 15)
    assert build(see("temp", 4, 9 * 86400), previous_time=T0, until=10**6)[0][:2] == (
        9 * 86400,
        86400,
    )


def test_the_server_can_ask_for_records_further_apart():
    records = build(*(see("temp", i, i * 15) for i in range(8)), floor_s=60)
    assert [time for time, _, _ in records] == [0, 60, 120]


def test_values_too_old_are_left_out():
    """Live only: a dead sensor that Home Assistant still shows."""
    old = (see("hum", 91, 0), see("temp", 4, 0), see("temp", 5, 3500), see("temp", 6, 3700))
    assert [set(f) for _, _, f in build(*old, max_age_s=3600)] == [
        {"humidity", "temperature"},
        {"humidity", "temperature"},
        {"temperature"},
    ]
    assert build(*old)[-1][2] == {"humidity": 91, "temperature": 6}


def test_wrong_units_are_reported_and_left_out():
    builder = RecordBuilder([TEMP, HUM], zone=UTC)
    seen = [see("hum", 91, 0), Observation(T0, "temp", "4.2", "%")]
    (record,) = replay(builder, seen, T0 + 100)
    assert record.fields == {"humidity": 91}
    assert builder.wrong_units == {"temp": "%"}
    # Fixed by the user.
    builder.observe(see("temp", 4.2, 60))
    assert builder.wrong_units == {}


def test_entities_that_are_not_mapped_are_ignored():
    assert build(Observation(T0, "other", "5", "°C")) == []


def test_nothing_is_built_before_it_is_due():
    builder = RecordBuilder([TEMP], zone=UTC)
    assert builder.due is None
    builder.observe(see("temp", 4.2, 0))
    assert builder.due == T0 + 2
    assert builder.build(T0 + 1) is None
    assert builder.build(T0 + 2) is not None
    assert builder.due is None
    builder.observe(see("temp", 4.3, 5))
    assert builder.due == T0 + 15


def test_replay_leaves_the_unfinished_record_to_the_live_uploads():
    builder = RecordBuilder([TEMP], zone=UTC)
    seen = [see("temp", 4.2, 0), see("temp", 4.3, 60)]
    assert len(list(replay(builder, seen, T0 + 61))) == 1
    record = builder.build(T0 + 62)
    assert (record.time, record.fields) == (T0 + 60, {"temperature": 4.3})


@pytest.mark.parametrize(
    "sources",
    [
        (Source("a", "temperature"), Source("b", "temperature")),
        (Source("a", "rain_day"),),
        (Source("a", "rain_rate_piezo"),),
    ],
)
def test_bad_mappings(sources):
    with pytest.raises(ValueError, match="field"):
        RecordBuilder(sources, zone=UTC)


@pytest.mark.parametrize("name", ["live_15s", "catch_up_500", "duplicate", "raw_backfill"])
def test_reproduces_the_golden_request(name):
    """Entities living what the backend's golden request says give that very request."""
    records = json.loads((SPEC / f"{name}.body.json").read_text("utf-8"))["records"]
    fields = list(records[0]["fields"])
    units = {
        "temperature": "°C", "dewpoint": "°C", "humidity": "%", "pressure_sea_level": "hPa",
        "pressure_station": "hPa", "wind_speed": "m/s", "wind_gust": "m/s", "wind_dir": "°",
        "rain": "mm", "rain_rate": "mm/h", "solar_radiation": "W/m²", "uv": "UV index",
        "lightning_strike_count": "strikes",
    }  # fmt: skip
    totals = {"rain": 480.0, "lightning_strike_count": 7}
    start = records[0]["time"] - records[0]["span_s"]
    builder = RecordBuilder([Source(f, f) for f in fields], zone=UTC, previous_time=start)
    for field, total in totals.items():
        builder.seed(Observation(start, field, str(total), units[field]))
    seen = []
    for record in records:
        for field, value in record["fields"].items():
            if field in totals:
                totals[field] = value = round(totals[field] + value, 3)
            seen.append(Observation(record["time"] + 0.3, field, str(value), units[field]))
    built = [r.to_json() for r in replay(builder, seen, records[-1]["time"] + 100)]
    assert built == records
