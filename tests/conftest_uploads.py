"""A server, a garden and a clock, for the tests of the uploads."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.components.recorder.tasks import SynchronizeTask
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.smartmixin import contract
from custom_components.smartmixin import past as past_readings
from custom_components.smartmixin import uploader as module
from custom_components.smartmixin.const import DOMAIN

from .conftest import KEY, STATION

SPREAD = module.spread
NOW = 1797940800  # 2026-12-22 12:00 UTC
HOUR, DAY = 3600, 24 * 3600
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
async def recorder_answers(hass, recorder_mock, monkeypatch):
    """Waits for the recorder, and for what is made of its answers. Both come from other threads,
    in real time, while the time of the tests is not: on a slow machine, minutes would pass
    before a read ends."""
    asked = set()
    execute, written = recorder_mock.async_add_executor_job, recorder_mock.async_block_till_done

    def ask(target, *args):
        answer = execute(target, *args)
        asked.add(answer)
        answer.add_done_callback(asked.discard)
        return answer

    async def write():
        waiting = object()
        asked.add(waiting)
        try:
            await written()
        finally:
            asked.discard(waiting)

    calculate = hass.async_add_executor_job

    def ask_for_records(target, *args):
        answer = calculate(target, *args)
        if target is past_readings.rebuild:
            asked.add(answer)
            answer.add_done_callback(asked.discard)
        return answer

    monkeypatch.setattr(hass, "async_add_executor_job", ask_for_records)
    monkeypatch.setattr(recorder_mock, "async_add_executor_job", ask)
    monkeypatch.setattr(recorder_mock, "async_block_till_done", write)

    async def wait():
        for _ in range(8):
            await asyncio.sleep(0)
        while asked:
            await execute(lambda: None)
            for _ in range(8):
                await asyncio.sleep(0)

    return wait


@pytest.fixture
def advance(hass, freezer, recorder_answers):
    """Lets time pass, second by second or by larger steps."""

    async def pass_time(seconds, step=1):
        await recorder_answers()
        for _ in range(int(seconds / step)):
            freezer.tick(step)
            async_fire_time_changed(hass)
            await recorder_answers()

    return pass_time


@pytest.fixture
def jump(freezer, monkeypatch):
    """Corrects the clock of the computer: the time of the day, not the time that passes."""
    shift = [0.0]
    passed = time.monotonic  # the event loop's clock too
    monkeypatch.setattr(time, "monotonic", lambda: passed() - shift[0])

    def by(seconds):
        shift[0] += seconds
        freezer.move_to(dt_util.utc_from_timestamp(time.time() + seconds))

    return by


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
async def station(hass, server, sensors, on_the_minute, recorder_answers):
    """A station that sends a temperature and the rain, loaded. Its uploads fall on minutes.
    Its owner added it long ago."""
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
    object.__setattr__(entry, "created_at", dt_util.utc_from_timestamp(NOW - 1000 * DAY))
    entry.add_to_hass(hass)

    async def load(*, wait=True):
        """``wait``: until it sends what it sees live, if that needs no time to pass."""
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        if wait:
            await recorder_answers()
        # Not what a quick catch-up may have sent already.
        server.requests[:] = [r for r in server.requests if r[0] != "GET"]
        return entry

    entry.load = load
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
def just_added(station):
    object.__setattr__(station, "created_at", dt_util.utc_from_timestamp(NOW))


@pytest.fixture
def on_the_minute(monkeypatch):
    monkeypatch.setattr(module, "spread", lambda entry_id, interval: 0)


def issues(hass):
    return {
        i.translation_key: i.translation_placeholders
        for i in ir.async_get(hass).issues.values()
        if i.domain == DOMAIN
    }


@pytest.fixture
def past(hass, sensors, freezer):
    """Lives the states of the past, ``(seconds from NOW, name, state)``; ends at NOW."""

    async def live(states):
        for at, name, state in sorted(states, key=lambda s: s[0]):
            freezer.move_to(dt_util.utc_from_timestamp(NOW + at))
            sensors(name, state)
        await get_instance(hass).async_block_till_done()
        freezer.move_to(dt_util.utc_from_timestamp(NOW))

    return live


def rain(server):
    return round(sum(r["fields"].get("rain", 0) for r in server.records), 3)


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
