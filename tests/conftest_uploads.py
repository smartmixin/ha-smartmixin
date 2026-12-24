"""A server, a garden and a clock, for the tests of the uploads."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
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
from custom_components.smartmixin import uploader as module
from custom_components.smartmixin.const import DOMAIN

from .conftest import KEY, STATION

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
async def station(hass, server, sensors, on_the_minute):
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


@pytest.fixture
def on_the_minute(monkeypatch):
    monkeypatch.setattr(module, "spread", lambda entry_id, interval: 0)


def issues(hass):
    return {
        i.translation_key: i.translation_placeholders
        for i in ir.async_get(hass).issues.values()
        if i.domain == DOMAIN
    }
