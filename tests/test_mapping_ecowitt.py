"""Ecowitt gateways: real uploads through Home Assistant's own integration, then our mapping,
against what the backend reads when the same gateway uploads to it directly."""

from __future__ import annotations

import json
import time
from http import HTTPStatus
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from aioecowitt.sensor import SENSOR_MAP
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartmixin import contract
from custom_components.smartmixin.builder import Observation, RecordBuilder
from custom_components.smartmixin.mapping import propose, rain_sources
from custom_components.smartmixin.mapping.ecowitt import (
    field_of,
    key_of,
    protocol_name,
    rain_counter_of,
)
from custom_components.smartmixin.mapping.entities import entities_of_devices

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "ecowitt.json").read_text("utf-8"))
CAPTURES = FIXTURE["captures"]
# Read by the backend from the upload, but not in a record: cumulated, or another gauge's.
NOT_INSTANT = {"rain_rate", "rain_rate_piezo"}


@pytest.fixture(params=[METRIC_SYSTEM, US_CUSTOMARY_SYSTEM], ids=["metric", "imperial"])
def upload(request, hass, hass_client_no_auth):
    """Uploads a capture to Home Assistant; gives the entities of the gateway."""
    hass.config.units = request.param

    async def send(name, changes=None):
        if not hass.config_entries.async_entries("ecowitt"):
            assert await async_setup_component(hass, "http", {})
            entry = MockConfigEntry(domain="ecowitt", title="GW", data={"webhook_id": "gateway"})
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)
        client = await hass_client_no_auth()
        form = CAPTURES[name]["form"] | (changes or {})
        response = await client.post("/api/webhook/gateway", data=form)
        assert response.status == HTTPStatus.OK
        await hass.async_block_till_done()
        (entry,) = hass.config_entries.async_entries("ecowitt")
        devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        return entities_of_devices(hass, [device.id for device in devices])

    return send


@pytest.mark.parametrize("name", CAPTURES)
async def test_same_values_as_a_direct_upload(hass, upload, name):
    proposal = propose(await upload(name))
    assert proposal.to_place == ()
    assert proposal.left_out == ()
    entities = {e.id: e for e in await upload(name)}
    builder = RecordBuilder(proposal.known, zone=ZoneInfo("UTC"))
    now = time.time()
    for source in proposal.known:
        entity = entities[source.entity]
        builder.observe(Observation(now, entity.id, entity.value or "unknown", entity.unit))
    fields = builder.build(now + 10).fields
    assert builder.wrong_units == {}
    expected = {k: v for k, v in CAPTURES[name]["instant"].items() if k not in NOT_INSTANT}
    got = {k: v for k, v in fields.items() if contract.FIELDS[k].shape == "instant"}
    assert set(got) == set(expected)
    for field, value in expected.items():
        sent = got[field] * (3.6 if field.startswith("wind_") and "dir" not in field else 1)
        # The backend rounds wind to 1 km/h and the rest to 0.1, Home Assistant in its own way.
        assert sent == pytest.approx(value, abs=0.51 if field.startswith("wind_") else 0.11), field


@pytest.mark.parametrize(
    ("name", "counters", "kinds"),
    [
        ("gw1100b", ["totalrainin"], ["bucket"]),
        ("gw2000a_1", ["yrain_piezo"], ["piezo"]),
        ("gw2000a_2", ["yearlyrainin", "yrain_piezo"], ["bucket", "piezo"]),
        ("gw3000a", ["yrain_piezo"], ["piezo"]),
        ("ws2900", ["totalrainin"], ["bucket"]),
    ],
)
async def test_rain_gauges(upload, name, counters, kinds):
    """The counter that starts again least often, for each gauge, with its own rate."""
    proposal = propose(await upload(name))
    assert [protocol_name(key_of(r.counter)) for r in proposal.rain] == counters
    assert [r.kind for r in proposal.rain] == kinds
    for rain in proposal.rain:
        assert rain.daily is False
        rate = {"bucket": "rainratein", "piezo": "rrain_piezo"}[rain.kind]
        assert protocol_name(key_of(rain.rate)) == rate
        assert [(s.field, s.daily) for s in rain_sources(rain)] == [
            ("rain", False),
            ("rain_rate", False),
        ]


@pytest.mark.parametrize(
    ("bucket", "piezo", "event", "first"),
    [
        ("3.909", "4.114", "0.063", "bucket"),  # as captured: two real gauges
        ("0.000", "4.114", "0.063", "piezo"),  # the placeholder of a console without a bucket
        ("0.150", "0.200", "0.063", "piezo"),  # 3.8 mm in a year is one too
        ("0.700", "9.000", "0.063", "piezo"),  # 18 mm against 229: it drifted
        ("0.700", "4.114", "0.063", "bucket"),  # 18 mm against 104: a dry year
        ("0.700", "9.000", "9.500", "bucket"),  # an event above its year: a broken piezo
        ("0.000", "0.000", "0.000", "bucket"),
    ],
)
async def test_which_of_two_gauges_comes_first(upload, bucket, piezo, event, first):
    """The backend's rule (ecowitt/measures/rain.py). The user can choose the other one."""
    changes = {"yearlyrainin": bucket, "yrain_piezo": piezo, "erain_piezo": event}
    proposal = propose(await upload("gw2000a_2", changes))
    assert proposal.rain[0].kind == first
    assert len(proposal.rain) == 2


async def test_a_console_with_only_a_day_counter(upload):
    """It starts again at midnight, which the counting must know."""
    only = (None, ("bucket", "daily"))
    entities = [e for e in await upload("ws2900") if rain_counter_of(key_of(e)) in only]
    (rain,) = propose(entities).rain
    assert rain.daily is True


async def test_strikes_are_a_day_counter(upload):
    sources = {s.field: s.daily for s in propose(await upload("gw2000a_2")).known}
    assert sources["lightning_strike_count"] is True
    assert {"lightning_last_distance", "lightning_last_time"} <= set(sources)


async def test_a_second_gateway_does_not_replace_the_first(hass, upload):
    await upload("gw3000a")
    entities = await upload("gw1100b", {"PASSKEY": "F" * 32})
    proposal = propose(entities)
    fields = [s.field for s in proposal.known]
    assert len(fields) == len(set(fields))
    assert proposal.left_out
    first = {s.field: s.entity for s in proposal.known}
    outside = {e.id for e in proposal.left_out}
    assert first["temperature"] not in outside
    assert len(proposal.rain) == 2


def test_every_key_of_the_integration_is_decided():
    """Mapped as the backend maps it, rain, or knowingly not sent."""
    backend = FIXTURE["fields"]
    undecided = []
    for key in SENSOR_MAP:
        name = protocol_name(key)
        field, rain = field_of(key), rain_counter_of(key)
        wanted = backend.get(name)
        if wanted is None:
            if field or rain:
                undecided.append(key)
        elif wanted == "lightning_strike_count_day":
            assert field == "lightning_strike_count"
        elif contract.FIELDS.get(wanted) and wanted not in NOT_INSTANT:
            assert field == wanted, key
        else:
            assert field is None, key
            assert rain or name in ("rainratein", "rrain_piezo"), key
    assert undecided == []


def test_metric_names_are_the_protocols():
    metric = {
        "tempc": "tempf", "tempinc": "tempinf", "temp3c": "temp3f", "tf_ch8c": "tf_ch8",
        "tf_co2c": "tf_co2", "baromrelhpa": "baromrelin", "windspeedkmh": "windspeedmph",
        "windgustkmh": "windgustmph", "totalrainmm": "totalrainin", "rainratemm": "rainratein",
        "yrain_piezomm": "yrain_piezo", "lightning_mi": "lightning", "humidity3": "humidity3",
        "uv": "uv",
    }  # fmt: skip
    assert {key: protocol_name(key) for key in metric} == metric
