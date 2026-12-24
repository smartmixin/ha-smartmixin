"""Live uploads: from the states of Home Assistant to the server, whatever it answers."""

from __future__ import annotations

from itertools import pairwise
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
)

from custom_components.smartmixin import uploader as module
from custom_components.smartmixin.const import DOMAIN

from .conftest import LOADS_THE_INTEGRATION
from .conftest_uploads import NOW, SPREAD, issues, settle

pytestmark = LOADS_THE_INTEGRATION


async def test_a_minute_of_weather(hass, server, sensors, station, advance):
    await station.load()
    sensors("temperature", 4.2)
    sensors("rain", 100)
    await advance(20)
    sensors("temperature", 4.3)
    sensors("rain", 100.2)
    await advance(39)
    assert server.posts == []
    await advance(5)
    assert len(server.posts) == 1
    assert server.bodies == [
        {
            "units": "metricwx",
            "records": [
                {"time": NOW, "span_s": 15, "fields": {"temperature": 4.2}},
                {"time": NOW + 20, "span_s": 20, "fields": {"temperature": 4.3, "rain": 0.2}},
            ],
        }
    ]
    # Nothing new, nothing sent.
    await advance(120)
    assert len(server.posts) == 1


async def test_a_value_reported_again_is_a_record(hass, server, sensors, station, advance):
    """The gateway still speaks: the same weather, not a silence."""
    await station.load()
    for _ in range(4):
        sensors("temperature", 4.2)
        await advance(16)
    await advance(60)
    assert [r["time"] - NOW for r in server.records] == [0, 16, 32, 48]


async def test_the_states_already_there(hass, server, sensors, station, advance):
    """A sensor that reports once an hour is in the first record all the same."""
    sensors("temperature", 4.2)
    sensors("rain", 100)
    await station.load()
    await advance(10)
    sensors("rain", 100.4)
    await advance(60)
    assert [r["fields"] for r in server.records] == [{"temperature": 4.2, "rain": 0.4}]


async def test_uploads_are_spread_among_installations():
    offsets = {SPREAD(f"entry{i}", 60) for i in range(500)}
    assert offsets == set(range(60))
    assert SPREAD("a", 60) == SPREAD("a", 60)


@pytest.mark.parametrize(
    ("status", "code", "headers", "wait"),
    [
        (None, None, None, 60),
        (500, None, None, 60),
        (200, None, None, 60),  # a captive portal
        (429, "throttled", {"Retry-After": "90"}, 90),
        (503, "push_stations_disabled", {"Retry-After": "600"}, 600),
        (400, "something_new", None, 60),
    ],
)
async def test_a_refusal_that_passes_loses_nothing(
    hass, server, sensors, station, advance, caplog, status, code, headers, wait
):
    await station.load()
    server.refuse(status, code, headers=headers)
    sensors("temperature", 1)
    await advance(61)
    assert len(server.posts) == 1
    sensors("temperature", 2)
    await advance(wait - 5)
    assert len(server.posts) == 1
    await advance(wait + 65)
    assert server.values("temperature") == [1, 2]
    assert issues(hass) == {}
    # Said once, and once more when it works again.
    ours = [r for r in caplog.records if r.name.startswith("custom_components.smartmixin")]
    assert [r.levelname for r in ours if r.levelname in ("WARNING", "INFO")] == ["WARNING", "INFO"]


async def test_less_and_less_often_during_an_outage(hass, server, sensors, station, advance):
    await station.load()
    server.refuse(None, times=50)
    sensors("temperature", 1)
    await advance(4 * 3600, step=20)
    gaps = [b - a for a, b in pairwise(server.posts)]
    assert 60 <= gaps[0] <= 100
    assert all(b > a for a, b in pairwise(gaps[:5]))
    # Then every half an hour, and a bit more, not all installations together.
    assert all(1800 <= gap <= 1800 * 1.25 + 20 for gap in gaps[6:])
    assert len(gaps) > 8


async def test_records_the_server_will_never_take(hass, server, sensors, station, advance):
    await station.load()
    server.refuse(400, "invalid_payload")
    sensors("temperature", 1)
    await advance(70)
    sensors("temperature", 2)
    await advance(70)
    assert server.values("temperature") == [2]


async def test_too_large_is_sent_in_halves(hass, server, sensors, station, advance):
    await station.load()
    server.refuse(413, "too_many_records", times=2)
    for i in range(4):
        sensors("temperature", i)
        await advance(15)
    await advance(30)
    assert [len(b["records"]) for b in server.bodies][:3] == [4, 2, 1]
    assert server.values("temperature") == [0, 1, 2, 3]


async def test_one_record_too_large_does_not_block_the_others(
    hass, server, sensors, station, advance
):
    await station.load()
    server.refuse(413, "too_many_records")
    sensors("temperature", 1)
    await advance(70)
    sensors("temperature", 2)
    await advance(70)
    assert server.values("temperature") == [2]


async def test_a_refused_key(hass, server, sensors, station, advance):
    await station.load()
    server.refuse(401, "unknown_key", times=9)
    sensors("temperature", 1)
    await advance(70)
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    # Nothing more until there is a new key: too many failures would block the address.
    sensors("temperature", 2)
    await advance(7200, step=60)
    assert len(server.posts) == 1


@pytest.mark.parametrize(
    ("code", "issue"),
    [("protocol_mismatch", "other_software"), ("client_unsupported", "update_required")],
)
async def test_what_needs_the_user(hass, server, sensors, station, advance, code, issue):
    await station.load()
    server.refuse(403, code)
    server.refuse(403, code, state=True)
    sensors("temperature", 1)
    await advance(70)
    assert issues(hass) == {issue: {"name": "Garden"}}
    # Looked at once an hour, without an upload.
    await advance(3500, step=50)
    assert (len(server.posts), len(server.gets)) == (1, 0)
    await advance(200, step=10)
    assert (len(server.posts), len(server.gets)) == (1, 1)
    assert issue in issues(hass)
    # Solved: it goes on by itself.
    await advance(3700, step=50)
    assert issues(hass) == {}
    sensors("temperature", 2)
    await advance(70)
    assert server.values("temperature")[-1] == 2


async def test_the_pace_of_the_server(hass, server, sensors, station, advance):
    server.state |= {"post_interval_s": 300, "min_record_interval_s": 60}
    await station.load()
    for i in range(20):
        sensors("temperature", i)
        await advance(15)
    await advance(10)
    assert len(server.posts) == 1
    times = [r["time"] for r in server.records]
    assert min(b - a for a, b in pairwise(times)) == 60


async def test_the_pace_is_read_again_every_day(hass, server, sensors, station, advance):
    await station.load()
    server.state["post_interval_s"] = 900
    server.refuse(500, state=True)
    await advance(24 * 3600 + 120, step=120)
    assert len(server.gets) == 1
    # Failed: again an hour later, and the uploads go on.
    sensors("temperature", 1)
    await advance(120)
    assert len(server.posts) == 1
    await advance(3600, step=30)
    assert len(server.gets) == 2
    sensors("temperature", 2)
    await advance(200)
    assert len(server.posts) == 1
    await advance(700)
    assert len(server.posts) == 2


async def test_a_long_outage_does_not_fill_the_memory(
    hass, server, sensors, station, advance, monkeypatch
):
    monkeypatch.setattr(module, "QUEUE_MAX", 5)
    await station.load()
    server.refuse(None, times=3)
    for i in range(20):
        sensors("temperature", i)
        await advance(20)
    await advance(700)
    # The oldest are sent; the rest is for the recorder, from there.
    assert server.values("temperature")[:5] == [0, 1, 2, 3, 4]
    assert len(server.gets) == 1
    sensors("temperature", 99)
    await advance(70)
    assert server.values("temperature")[-1] == 99


async def test_unloading_stops_everything(hass, server, sensors, station, advance):
    await station.load()
    sensors("temperature", 1)
    await advance(1)
    assert await hass.config_entries.async_unload(station.entry_id)
    sensors("temperature", 2)
    await advance(200)
    assert server.requests == []


async def test_an_entity_renamed_by_the_user(hass, server, sensors, station, advance):
    await station.load()
    entity = sensors.entities["temperature"]
    er.async_get(hass).async_update_entity(entity.entity_id, new_entity_id="sensor.new_name")
    await hass.async_block_till_done()
    hass.states.async_set("sensor.new_name", "7", {"unit_of_measurement": "°C"})
    await advance(70)
    assert server.values("temperature") == [7]


async def test_an_entity_that_is_gone(hass, server, sensors, station, advance):
    await station.load()
    er.async_get(hass).async_remove(sensors.entities["temperature"].entity_id)
    await hass.async_block_till_done()
    assert issues(hass) == {"missing_entities": {"name": "Garden", "count": "1"}}
    # The others go on. (Not in the second in which the station was added: what is seen then
    # is where the counters start.)
    await settle(hass, advance, 5)
    sensors("rain", 1)
    await advance(20)
    sensors("rain", 2)
    await advance(60)
    assert server.values("rain") == [1.0]


async def test_a_unit_that_does_not_fit(hass, server, sensors, station, advance):
    await station.load()
    entity_id = sensors.entities["temperature"].entity_id
    sensors("temperature", 50, unit="%")
    sensors("rain", 1)
    await advance(20)
    assert issues(hass) == {"wrong_unit": {"name": "Garden", "entities": f"{entity_id} (%)"}}
    sensors("temperature", 5)
    await advance(20)
    assert issues(hass) == {}


async def test_a_clock_that_is_wrong(hass, server, sensors, station, advance):
    """The records would be dated wrong, or refused as coming from the future."""
    server.clock_lag = 900
    await station.load()
    assert issues(hass) == {"clock": {"name": "Garden", "minutes": "15"}}
    server.clock_lag = 0
    await advance(3600 + 120, step=60)
    assert issues(hass) == {}


async def test_an_old_version(hass, server, sensors, station, advance):
    server.state["client"] = {"latest": "0.2.0", "status": "outdated", "message": "words"}
    await station.load()
    await advance(5)
    assert issues(hass) == {"outdated": {"name": "Garden", "latest": "0.2.0"}}
    assert await hass.config_entries.async_unload(station.entry_id)
    assert issues(hass) == {}


async def test_after_a_change_of_units(hass, server, station, advance):
    """The ecowitt integration makes new entities; the stored ones never change again."""
    owner = MockConfigEntry(domain="ecowitt")
    owner.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("ecowitt", "gw")}
    )
    celsius, fahrenheit = (
        er.async_get(hass).async_get_or_create(
            "sensor", "ecowitt", f"GW-{key}", config_entry=owner, device_id=device.id
        )
        for key in ("tempc", "tempf")
    )
    source = {"entity": celsius.id, "field": "temperature", "daily": False}
    hass.config_entries.async_update_entry(station, options=station.options | {"sources": [source]})
    hass.config.units = US_CUSTOMARY_SYSTEM
    await station.load()
    hass.states.async_set(fahrenheit.entity_id, "50", {"unit_of_measurement": "°F"})
    await advance(70)
    assert server.values("temperature") == [10]


async def test_an_outage_longer_than_the_queue_with_big_requests(
    hass, server, sensors, station, advance, monkeypatch
):
    """What is left in the queue is dropped: the recorder has it too, and what follows."""
    monkeypatch.setattr(module, "QUEUE_MAX", 5)
    server.state["max_records_per_request"] = 2
    await station.load()
    server.refuse(None, times=3)
    for i in range(20):
        sensors("temperature", i)
        await advance(20)
    await advance(700)
    await settle(hass, advance)
    assert server.values("temperature") == list(range(20))


async def test_a_key_refused_later(hass, server, sensors, station, advance):
    """By the daily look, with nothing to upload."""
    await station.load()
    server.refuse(401, "unknown_key", state=True, times=9)
    await advance(24 * 3600 + 120, step=120)
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1
    await advance(24 * 3600, step=120)
    assert len(server.gets) == 1


async def test_a_key_refused_after_a_pause(hass, server, sensors, station, advance):
    await station.load()
    server.refuse(404)
    server.refuse(401, "unknown_key", state=True, times=9)
    sensors("temperature", 1)
    await advance(3800, step=20)
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1
    await advance(7200, step=60)
    assert len(server.gets) == 1


async def test_a_failing_server_says_how_long_to_wait(hass, server, sensors, station, advance):
    await station.load()
    server.refuse(503, headers={"Retry-After": "600"})
    sensors("temperature", 1)
    await advance(650, step=5)
    assert len(server.posts) == 1
    await advance(30)
    assert server.values("temperature") == [1]


def test_installations_do_not_come_back_together():
    waits = {module._backoff(1) for _ in range(200)}
    assert min(waits) >= 60
    assert max(waits) <= 75
    assert len(waits) > 8


async def test_the_records_of_the_server_pace(hass, server, sensors, station, advance):
    """At setup, then as read again every day."""
    server.state["min_record_interval_s"] = 30
    await station.load()
    for i in range(6):
        sensors("temperature", i)
        await advance(10)
    await advance(60)
    assert {b - a for a, b in pairwise(r["time"] for r in server.records)} == {30}
    server.state["min_record_interval_s"] = 45
    await advance(24 * 3600 + 120, step=120)
    server.records.clear()
    for i in range(12):
        sensors("temperature", i)
        await advance(10)
    await advance(60)
    assert {b - a for a, b in pairwise(r["time"] for r in server.records)} == {45}


async def test_a_state_that_disappears(hass, server, sensors, station, advance):
    """Its integration is unloaded, not the entity removed: no measure any more."""
    await station.load()
    sensors("temperature", 1)
    sensors("rain", 1)
    await advance(20)
    hass.states.async_remove(sensors.entities["temperature"].entity_id)
    sensors("rain", 2)
    await advance(60)
    assert server.records[-1]["fields"] == {"rain": 1.0}


async def test_a_state_whose_unit_changes(hass, server, sensors, station, advance):
    """The value is the same, not the measure: dated from the change of the unit."""
    await station.load()
    sensors("temperature", 50, unit="°F")
    await advance(20)
    sensors("temperature", 50, unit="°C")
    await advance(60)
    assert [(r["time"] - NOW, r["fields"]["temperature"]) for r in server.records] == [
        (0, 10),
        (20, 50),
    ]


async def test_no_timer_is_left_behind(hass, server, sensors, station, advance):
    await station.load()
    sensors("temperature", 1)
    await advance(1)
    uploader = station.runtime_data
    assert uploader._cancel_timer is not None
    er.async_get(hass).async_get_or_create("sensor", "mqtt", "another")
    await advance(1)
    assert await hass.config_entries.async_unload(station.entry_id)
    assert uploader._cancel_timer is None
    with patch.object(module, "follow_twins") as looks:
        await advance(20)
    looks.assert_not_called()


async def test_the_days_are_those_of_home_assistant(hass, server, sensors, station, advance):
    """A daily counter starts again at midnight there, not in Greenwich."""
    await hass.config.async_set_time_zone("Pacific/Kiritimati")  # UTC+14: it is 2:00
    sources = [s | {"daily": s["field"] == "rain"} for s in station.options["sources"]]
    hass.config_entries.async_update_entry(station, options=station.options | {"sources": sources})
    await station.load()
    assert station.runtime_data._builder._counters["rain"]._zone.key == "Pacific/Kiritimati"
