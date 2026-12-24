"""Live uploads: from the states of Home Assistant to the server, whatever it answers."""

from __future__ import annotations

import asyncio
import json
import time
from itertools import pairwise

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_API_KEY
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.smartmixin import contract
from custom_components.smartmixin import uploader as module
from custom_components.smartmixin.const import DOMAIN

from .conftest import KEY, LOADS_THE_INTEGRATION, STATION

pytestmark = LOADS_THE_INTEGRATION

SPREAD = module.spread
NOW = 1797940800  # 2026-12-22 12:00 UTC
COUNTS = {"duplicates": 0, "throttled": 0, "refused_future": 0, "refused_invalid": 0, "issues": []}


class Server:
    """Answers ``/state`` and the uploads; keeps the records it accepted."""

    def __init__(self, state):
        self.state = state
        self.requests: list[tuple[str, float]] = []
        self.bodies: list[dict] = []
        self.records: list[dict] = []
        self.answers: list[tuple] = []  # for the next uploads, instead of accepting them
        self.state_answers: list[tuple] = []
        self.clock_lag = 0

    def refuse(self, status, code=None, *, times=1, headers=None, state=False):
        body = {"detail": {"code": code, "message": "server words"}} if code else None
        (self.state_answers if state else self.answers).extend([(status, body, headers)] * times)

    async def answer(self, method, url, data):
        self.requests.append((method.upper(), time.time() - NOW))
        answers = self.state_answers if method.upper() == "GET" else self.answers
        if method.upper() == "POST":
            self.bodies.append(json.loads(data))
        if answers:
            status, body, headers = answers.pop(0)
            if status is None:
                raise TimeoutError
            return AiohttpClientMockResponse(
                method, url, status=status, json=body, headers=headers or {}
            )
        if method.upper() == "GET":
            return AiohttpClientMockResponse(
                method, url, json=self.state | {"server_time": int(time.time()) - self.clock_lag}
            )
        new = self.bodies[-1]["records"]
        self.records += new
        self.state["newest"] = max(r["time"] for r in new)
        body = COUNTS | {"stored": len(new), "newest": self.state["newest"]}
        return AiohttpClientMockResponse(method, url, json=body)

    @property
    def posts(self):
        return [at for method, at in self.requests if method == "POST"]

    @property
    def gets(self):
        return [at for method, at in self.requests if method == "GET"]

    def values(self, field):
        return [r["fields"].get(field) for r in self.records]


@pytest.fixture
def server(aioclient_mock, server_state, freezer):
    freezer.move_to(dt_util.utc_from_timestamp(NOW))
    fake = Server(server_state | {"min_post_interval_s": 2})
    aioclient_mock.get(contract.STATE_URL, side_effect=fake.answer)
    aioclient_mock.post(contract.URL, side_effect=fake.answer)
    return fake


@pytest.fixture
def advance(hass, freezer):
    """Lets time pass, second by second or by larger steps."""

    async def pass_time(seconds, step=1):
        for _ in range(int(seconds / step)):
            freezer.tick(step)
            async_fire_time_changed(hass)
            for _ in range(8):
                await asyncio.sleep(0)

    return pass_time


@pytest.fixture
def sensors(hass):
    """The entities of a garden: ``see(name, state)`` updates one."""
    owner = MockConfigEntry(domain="mqtt")
    owner.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("mqtt", "garden")}
    )
    units = {"temperature": "°C", "rain": "mm"}
    entities = {
        name: er.async_get(hass).async_get_or_create(
            "sensor", "mqtt", name, config_entry=owner, device_id=device.id
        )
        for name in units
    }

    def see(name, state, unit=None):
        attributes = {"unit_of_measurement": unit or units[name]}
        hass.states.async_set(entities[name].entity_id, str(state), attributes)

    see.entities = entities
    return see


@pytest.fixture
async def station(hass, server, sensors):
    """A station that sends a temperature and the rain, loaded. Its uploads fall on minutes."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Garden",
        unique_id=STATION,
        data={CONF_API_KEY: KEY},
        options={
            "devices": [],
            "places": {},
            "chosen": {},
            "sources": [
                {"entity": e.id, "field": name, "daily": False}
                for name, e in sensors.entities.items()
            ],
        },
    )
    entry.add_to_hass(hass)

    async def load():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        server.requests.clear()
        return entry

    entry.load = load
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture(autouse=True)
def on_the_minute(monkeypatch):
    monkeypatch.setattr(module, "spread", lambda entry_id, interval: 0)


def issues(hass):
    return {
        i.translation_key: i.translation_placeholders
        for i in ir.async_get(hass).issues.values()
        if i.domain == DOMAIN
    }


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
    server.refuse(413, None)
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
    # The others go on.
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
    await advance(24 * 3600 + 120, step=120)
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
