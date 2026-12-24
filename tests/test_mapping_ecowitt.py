"""Ecowitt gateways: real uploads through Home Assistant's own integration, then our mapping,
against what the backend reads when the same gateway uploads to it directly."""

from __future__ import annotations

import json
import time
from dataclasses import replace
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
from custom_components.smartmixin.builder import Observation, RecordBuilder, Source
from custom_components.smartmixin.mapping import Reason, decide
from custom_components.smartmixin.mapping import propose as propose_any
from custom_components.smartmixin.mapping.ecowitt import (
    field_of,
    is_fed,
    key_of,
    protocol_name,
    rain_counter_of,
)
from custom_components.smartmixin.mapping.entities import entities_of_devices

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "ecowitt.json").read_text("utf-8"))
CAPTURES = FIXTURE["captures"]
# Read by the backend from the upload, but not in a record: cumulated, or another gauge's.
NOT_INSTANT = {"rain_rate", "rain_rate_piezo"}


@pytest.fixture
def propose(hass):
    """As the setup calls it."""

    def call(entities, **kwargs):
        return propose_any(entities, metric=hass.config.units is METRIC_SYSTEM, **kwargs)

    return call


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
async def test_same_values_as_a_direct_upload(upload, propose, name):
    proposal = propose(await upload(name))
    assert proposal.to_place == ()
    assert {n.reason for n in proposal.not_sent} <= {Reason.NO_FIELD}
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
async def test_rain_gauges(upload, propose, name, counters, kinds):
    """The counter that starts again least often, for each gauge, with its own rate."""
    proposal = propose(await upload(name))
    assert [protocol_name(key_of(r.counter)) for r in proposal.rain] == counters
    assert [r.kind for r in proposal.rain] == kinds
    for rain in proposal.rain:
        assert rain.daily is False
        rate = {"bucket": "rainratein", "piezo": "rrain_piezo"}[rain.kind]
        assert protocol_name(key_of(rain.rate)) == rate
        sources = decide(proposal, {}, rain).sources
        assert [(s.field, s.daily) for s in sources if s not in proposal.known] == [
            ("rain", False),
            ("rain_rate", False),
        ]


@pytest.mark.parametrize(
    ("bucket", "piezo", "event", "first", "sure"),
    [
        ("3.909", "4.114", "0.063", "bucket", True),  # as captured: two real gauges
        ("0.000", "4.114", "0.063", "piezo", True),  # the placeholder of a console without a bucket
        ("0.150", "0.200", "0.063", "piezo", True),  # 3.8 mm in a year is one too
        ("0.700", "9.000", "0.063", "piezo", True),  # 18 mm against 229: it drifted
        ("0.700", "4.114", "0.063", "bucket", True),  # 18 mm against 104: a dry year
        ("0.900", "20.00", "0.063", "bucket", True),  # 23 mm is no drift
        ("0.700", "9.000", "9.500", "bucket", True),  # an event above its year: a broken piezo
        ("0.050", "9.000", "9.500", "bucket", True),  # and broken it stays, in January too
        ("0.000", "0.000", "0.000", "bucket", True),
    ],
)
async def test_which_of_two_gauges_comes_first(upload, propose, bucket, piezo, event, first, sure):
    """The backend's rule. The user can choose the other one."""
    changes = {"yearlyrainin": bucket, "yrain_piezo": piezo, "erain_piezo": event}
    proposal = propose(await upload("gw2000a_2", changes))
    assert (proposal.rain[0].kind, proposal.rain_is_sure) == (first, sure)
    assert len(proposal.rain) == 2


@pytest.mark.parametrize("silent", ["yearlyrainin", "yrain_piezo"])
async def test_two_gauges_not_heard_yet(upload, propose, silent):
    """Just after a start of Home Assistant: a question, not a guess that would record no rain."""
    entities = [
        replace(e, value=None) if protocol_name(key_of(e)) == silent else e
        for e in await upload("gw2000a_2")
    ]
    proposal = propose(entities)
    assert len(proposal.rain) == 2
    assert not proposal.rain_is_sure


async def test_a_console_with_only_a_day_counter(upload, propose):
    """It starts again at midnight, which the counting must know."""
    only = (None, ("bucket", "daily"))
    entities = [e for e in await upload("ws2900") if rain_counter_of(key_of(e)) in only]
    (rain,) = propose(entities).rain
    assert rain.daily is True


async def test_a_counter_the_gateway_no_longer_sends(upload, propose):
    entities = [
        replace(e, value=None) if key_of(e).startswith("totalrain") else e
        for e in await upload("ws2900")
    ]
    (rain,) = propose(entities).rain
    assert protocol_name(key_of(rain.counter)) == "monthlyrainin"


@pytest.mark.parametrize(
    ("name", "order"),
    [
        (
            "gw1100b",
            ["totalrainin", "yearlyrainin", "monthlyrainin", "weeklyrainin", "dailyrainin"],
        ),
        ("gw3000a", ["yrain_piezo", "mrain_piezo", "wrain_piezo", "drain_piezo", "erain_piezo"]),
    ],
)
async def test_counters_from_the_longest(upload, propose, name, order):
    """After a time without Home Assistant, less is lost."""
    entities = await upload(name)
    for expected in order:
        (rain,) = propose(entities).rain
        assert protocol_name(key_of(rain.counter)) == expected
        assert rain.daily is (expected in ("dailyrainin", "drain_piezo"))
        entities = [e for e in entities if protocol_name(key_of(e)) != expected]


async def test_strikes_are_a_day_counter(upload, propose):
    sources = {s.field: s.daily for s in propose(await upload("gw2000a_2")).known}
    assert sources["lightning_strike_count"] is True
    assert {"lightning_last_distance", "lightning_last_time"} <= set(sources)


async def test_a_second_gateway(upload, propose):
    """The first one gives what both have; the second stays there when it was stored."""
    entities = await upload("gw3000a")
    first = {e.id for e in entities}
    both = await upload("gw1100b", {"PASSKEY": "F" * 32})
    second = {e.id for e in both} - first
    ordered = sorted(both, key=lambda e: e.id in second)
    proposal = propose(ordered)
    by_field = {s.field: s for s in proposal.known}
    assert len(by_field) == len(proposal.known)
    assert by_field["temperature"].entity in first
    assert by_field["soil_1_moisture_pct"].entity in second
    twice = {n.entity.id for n in proposal.not_sent if n.reason is Reason.ALREADY_GIVEN}
    assert twice
    assert twice <= second
    # A question: rain is rarely the same in two places.
    assert len(proposal.rain) == 2
    assert not proposal.rain_is_sure
    again = propose(sorted(both, key=lambda e: e.id in first), stored=proposal.known)
    assert set(again.known) == set(proposal.known)


@pytest.mark.parametrize("name", CAPTURES)
async def test_after_a_change_of_units(hass, upload, propose, name):
    """The entities in the former units stay in Home Assistant, and never change again."""
    before = propose(await upload(name))
    metric = hass.config.units is METRIC_SYSTEM
    hass.config.units = US_CUSTOMARY_SYSTEM if metric else METRIC_SYSTEM
    (entry,) = hass.config_entries.async_entries("ecowitt")
    assert await hass.config_entries.async_reload(entry.entry_id)
    entities = await upload(name)
    values = {e.id: e.value for e in entities}
    after = propose(entities)
    # One that never saw a lightning has no distance in miles.
    either = {"lightning_last_distance"}
    assert {s.field for s in after.known} | either == {s.field for s in before.known} | either
    assert {s.entity for s in after.known} != {s.entity for s in before.known}
    empty = {s.field for s in after.known if values[s.entity] is None}
    assert empty <= {"lightning_last_distance", "lightning_last_time"}
    for rain in after.rain:
        assert rain.counter.value is not None
        assert rain.rate.value is not None
    assert {n.reason for n in after.not_sent} <= {Reason.NO_FIELD}
    # The setup again, with the former entities stored: what the user does to repair it.
    stored = decide(before, {}, before.rain[0]).sources
    repaired = propose(entities, stored=stored)
    assert set(repaired.known) == set(after.known)
    assert repaired.rain == after.rain


async def test_between_a_change_of_units_and_the_restart(hass, upload, propose):
    """The integration goes on with its former entities until then."""
    entities = await upload("gw2000a_2")
    before = propose(entities)
    metric = hass.config.units is METRIC_SYSTEM
    hass.config.units = US_CUSTOMARY_SYSTEM if metric else METRIC_SYSTEM
    assert propose(entities) == before


async def test_the_counter_stays_while_the_gateway_is_silent(upload, propose):
    """Not another one, that the gateway may never have sent."""
    entities = await upload("gw1100b")
    counters = {protocol_name(key_of(e)): e for e in entities if rain_counter_of(key_of(e))}
    stored = [Source(counters["yearlyrainin"].id, "rain")]
    silent = [replace(e, value=None) for e in entities]
    for now in (entities, silent):
        proposal = propose(now, stored=stored)
        assert proposal.rain[0].counter.id == counters["yearlyrainin"].id
        assert proposal.stored_rain == proposal.rain[0]
    # Without a choice before, and nothing heard: a question.
    assert not propose(silent).rain_is_sure
    assert propose(entities).rain_is_sure
    # The stored one says nothing any more, others do.
    changed = [replace(e, value=None) if e.id == stored[0].entity else e for e in entities]
    assert propose(changed, stored=stored).rain[0].counter == counters["totalrainin"]


async def test_what_smartmixin_does_not_store_is_said(upload, propose):
    entities = await upload("gw3000a")
    said = {key_of(n.entity) for n in propose(entities).not_sent}
    assert said & {"vpd", "maxdailygust", "maxdailygustkmh"}
    # The counters not chosen, and the rates, are no loss.
    assert not said & {"drain_piezo", "drain_piezomm", "rrain_piezo", "rrain_piezomm"}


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


def test_one_entity_of_each_pair_is_fed():
    """Against the integration's own lists of what it creates in each unit system."""
    from homeassistant.components.ecowitt.sensor import _IMPERIAL, _METRIC

    for key, mapping in SENSOR_MAP.items():
        if field_of(key) is None and rain_counter_of(key) is None:
            continue
        assert is_fed(key, metric=True) == (mapping.stype not in _IMPERIAL), key
        assert is_fed(key, metric=False) == (mapping.stype not in _METRIC), key
