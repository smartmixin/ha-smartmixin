"""Choosing what to send: the forms, when a station is added and in its options."""

from __future__ import annotations

import json

import attr
import pytest
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartmixin import contract
from custom_components.smartmixin.builder import Source
from custom_components.smartmixin.const import DOMAIN
from custom_components.smartmixin.mapping import sources_of
from custom_components.smartmixin.mapping.generic import _BY_DEVICE_CLASS
from custom_components.smartmixin.setup_screens import field_label_key, is_public

from .conftest import KEY, LOADS_THE_INTEGRATION, STATION
from .test_translations import texts

pytestmark = LOADS_THE_INTEGRATION

SENSORS = {
    "temperature": ("temperature", "°C", "measurement", "21.3"),
    "humidity": ("humidity", "%", "measurement", "48"),
    "wind": ("wind_speed", "m/s", "measurement", "3.4"),
    "pressure": ("atmospheric_pressure", "hPa", "measurement", "1013"),
    "light": ("illuminance", "lx", "measurement", "900"),
    "rain": ("precipitation", "mm", "total_increasing", "12.4"),
    "rate": ("precipitation_intensity", "mm/h", "measurement", "0"),
    "hour": ("precipitation", "mm", "measurement", "0.2"),
    "pm25": ("pm25", "µg/m³", "measurement", "7"),
}


@pytest.fixture
def device(hass):
    """Makes a device with some sensors; gives its id and theirs."""

    def make(name, *sensors, platform="mqtt", **names):
        entry = MockConfigEntry(domain=platform)
        entry.add_to_hass(hass)
        made = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(platform, name)}, name=name
        )
        ids = {}
        for sensor in (*sensors, *names):
            what = names.get(sensor, sensor)
            device_class, unit, state_class, value = SENSORS[what]
            entity = er.async_get(hass).async_get_or_create(
                "sensor", platform, f"{name}-{sensor}",
                config_entry=entry, device_id=made.id,
                original_name=sensor.replace("_", " "), original_device_class=device_class,
                capabilities={"state_class": state_class}, unit_of_measurement=unit,
            )  # fmt: skip
            hass.states.async_set(
                entity.entity_id,
                value,
                {
                    "unit_of_measurement": unit,
                    "friendly_name": f"{name} {sensor.replace('_', ' ')}",
                },
            )
            ids[sensor] = entity.id
        return made.id, ids

    return make


class Form:
    """Fills in the forms, one after the other."""

    def __init__(self, hass, manager, result):
        self.hass, self.manager, self.result = hass, manager, result

    async def fill(self, **answers):
        self.result = await self.manager.async_configure(self.result["flow_id"], answers)
        await self.hass.async_block_till_done()
        self.check_the_texts()
        return self

    @property
    def step(self):
        return self.result.get("step_id", self.result["type"])

    @property
    def shown(self):
        return self.result["description_placeholders"] or {}

    def field(self, name):
        """``(value shown first, choices)`` of a field, as Home Assistant's page shows it
        (compute-initial-ha-form-data.ts): a choice that says nothing shows its first option."""
        for marker, selector in self.result["data_schema"].schema.items():
            if marker == name:
                config = getattr(selector, "config", {})
                options = [option["value"] for option in config.get("options", ())]
                if (marker.description or {}).get("suggested_value") is not None:
                    return marker.description["suggested_value"], options
                if callable(marker.default):
                    return marker.default(), options
                return options[0] if options else None, options
        raise KeyError(name)

    def check_the_texts(self):
        """A choice without a text would show as a raw word."""
        for selector in (self.result.get("data_schema") or vol.Schema({})).schema.values():
            config = getattr(selector, "config", {})
            for option in config.get("options", ()):
                if option["label"] == option["value"]:
                    key = f"selector.{config['translation_key']}.options.{option['value']}"
                    assert key in texts("en"), key

    @property
    def names(self):
        return [str(marker) for marker in self.result["data_schema"].schema]


@pytest.fixture
def add(hass, aioclient_mock, server_state):
    """Adds a station, up to the choice of the devices."""

    async def start():
        aioclient_mock.get(contract.STATE_URL, json=server_state)
        manager = hass.config_entries.flow
        result = await manager.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        form = await Form(hass, manager, result).fill(**{CONF_API_KEY: KEY})
        assert form.step == "devices"
        assert form.field("devices")[0] == []
        return form

    return start


@pytest.fixture
def change(hass):
    async def start(entry):
        manager = hass.config_entries.options
        result = await manager.async_init(entry.entry_id)
        assert result["step_id"] == "devices"
        return Form(hass, manager, result)

    return start


async def test_a_simple_station(hass, add, device):
    garden, ids = device("Garden", "temperature", "humidity")
    form = await (await add()).fill(devices=[garden])
    assert form.step == "device"
    assert form.shown["device"] == "Garden"
    assert "Garden temperature (21.3 °C)" in form.shown["sensors"]
    default, places = form.field("place")
    assert default == "outdoor"
    assert places == ["outdoor", "indoor", "room", "soil", "probe", "not_sent", "each"]
    await form.fill(place="outdoor")
    assert form.step == "summary"
    await form.fill()
    assert form.result["type"] is FlowResultType.CREATE_ENTRY
    entry = form.result["result"]
    assert entry.unique_id == STATION
    assert entry.data == {CONF_API_KEY: KEY}
    assert sources_of(entry.options) == [
        Source(ids["temperature"], "temperature"),
        Source(ids["humidity"], "humidity"),
    ]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    # It is written to a file.
    assert json.loads(json.dumps(dict(entry.options))) == dict(entry.options)


async def test_no_place_is_shown_first_when_nothing_tells(hass, add, device):
    """One click must not make a bedroom public."""
    some, _ = device("Bedroom", "temperature", "humidity")
    form = await (await add()).fill(devices=[some])
    assert form.field("place")[0] == ""
    # Nor does it go on without an answer.
    with pytest.raises(InvalidData):
        await form.fill(place="")


async def test_the_summary_says_what_is_public(hass, add, device):
    garden, _ = device("Garden", "temperature", "hour")
    bedroom, _ = device("Bedroom", "temperature", "light")
    form = await (await add()).fill(devices=[garden, bedroom])
    await form.fill(place="outdoor")
    assert form.shown["device"] == "Bedroom"
    await form.fill(place="room")
    public, private, not_sent = form.shown["content"].split("\n\n**")
    assert "Garden temperature" in public
    assert "Bedroom temperature" in private
    assert "Room 1" in private
    assert "Garden hour" in not_sent
    assert "Bedroom light" in not_sent


async def test_the_summary_in_the_language_of_home_assistant(hass, add, device):
    hass.config.language = "fr"
    garden, _ = device("Jardin", "temperature")
    form = await (await (await add()).fill(devices=[garden])).fill(place="outdoor")
    assert "Température extérieure" in form.shown["content"]
    assert "public" in form.shown["content"].lower()


async def test_sensors_of_one_device_in_several_places(hass, add, device):
    """An Ambient station: one device, inside and outside."""
    station, ids = device(
        "Station", "wind", "pressure", inside_temperature="temperature", temperature="temperature"
    )
    form = await (await add()).fill(devices=[station])
    # Two temperatures: one answer for the device would not do.
    assert form.step == "sensors"
    assert {name: form.field(name)[0] for name in form.names} == {
        "Station inside temperature (21.3 °C)": "indoor",
        "Station temperature (21.3 °C)": "outdoor",
        "Station wind (3.4 m/s)": "outdoor",
        "Station pressure (1013 hPa)": "",
    }
    assert form.field("Station wind (3.4 m/s)")[1] == ["outdoor", "not_sent"]
    assert form.field("Station pressure (1013 hPa)")[1] == ["sea_level", "station", "not_sent"]
    await form.fill(
        **{
            "Station inside temperature (21.3 °C)": "indoor",
            "Station temperature (21.3 °C)": "outdoor",
            "Station wind (3.4 m/s)": "not_sent",
            "Station pressure (1013 hPa)": "station",
        }
    )
    await form.fill()
    assert {s.field: s.entity for s in sources_of(form.result["result"].options)} == {
        "indoor_temperature": ids["inside_temperature"],
        "temperature": ids["temperature"],
        "pressure_station": ids["pressure"],
    }


async def test_sensor_by_sensor_on_request(hass, add, device):
    both, ids = device("Both", "temperature", "humidity")
    form = await (await (await add()).fill(devices=[both])).fill(place="each")
    assert form.step == "sensors"
    await form.fill(**{"Both temperature (21.3 °C)": "outdoor", "Both humidity (48 %)": "not_sent"})
    await form.fill()
    assert sources_of(form.result["result"].options) == [Source(ids["temperature"], "temperature")]


async def test_sensors_with_the_same_name(hass, add, device):
    twice, ids = device("Twin", a="temperature", b="temperature")
    for sensor in ids:
        entity = er.async_get(hass).async_get(ids[sensor]).entity_id
        hass.states.async_set(entity, "20", {"unit_of_measurement": "°C", "friendly_name": "T"})
    form = await (await add()).fill(devices=[twice])
    assert len(set(form.names)) == 2


async def test_pressure_has_its_own_question(hass, add, device):
    station, _ = device("Station", "temperature", "pressure")
    form = await (await add()).fill(devices=[station])
    assert form.names == ["place", "pressure"]
    assert form.field("pressure") == ("", ["sea_level", "station", "not_sent"])
    await (await form.fill(place="indoor", pressure="sea_level")).fill()
    assert {s.field for s in sources_of(form.result["result"].options)} == {
        "indoor_temperature",
        "pressure_sea_level",
    }


async def test_a_barometer_alone(hass, add, device):
    barometer, _ = device("Barometer", "pressure")
    form = await (await add()).fill(devices=[barometer])
    assert form.names == ["pressure"]


async def test_the_rain_gauge(hass, add, device):
    gauge, ids = device("Gauge", "rain", "rate")
    form = await (await add()).fill(devices=[gauge])
    assert form.step == "rain"
    assert form.field("gauge") == ("", [ids["rain"], "not_sent"])
    await form.fill(gauge=ids["rain"])
    assert form.step == "rain_reset"
    assert form.field("reset") == ("", ["midnight", "other"])
    await (await form.fill(reset="midnight")).fill()
    assert sources_of(form.result["result"].options) == [
        Source(ids["rain"], "rain", daily=True),
        Source(ids["rate"], "rain_rate"),
    ]


async def test_no_rain(hass, add, device):
    garden, _ = device("Garden", "wind", "rain")
    form = await (await (await add()).fill(devices=[garden])).fill(place="outdoor")
    await form.fill(gauge="not_sent")
    assert form.step == "summary"
    await form.fill()
    assert {s.field for s in sources_of(form.result["result"].options)} == {"wind_speed"}


async def test_a_gauge_that_says_when_it_starts_again(hass, add, device):
    gauge, ids = device("Gauge", yearly_rain="rain")
    form = await (await (await add()).fill(devices=[gauge])).fill(gauge=ids["yearly_rain"])
    assert form.step == "summary"


async def test_two_sensors_for_one_field(hass, add, device):
    garden, first = device("Garden", "temperature", "humidity")
    roof, second = device("Roof", "temperature", "humidity")
    form = await (await add()).fill(devices=[garden, roof])
    await (await form.fill(place="outdoor")).fill(place="outdoor")
    for field in ("temperature", "humidity"):
        assert form.step == "conflict"
        name = {"temperature": "Outdoor temperature", "humidity": "Outdoor humidity"}[field]
        assert form.shown["measure"] == name
        assert form.field("sensor") == ("", [first[field], second[field]])
        chosen = {"temperature": second, "humidity": first}[field][field]
        await form.fill(sensor=chosen)
    assert form.step == "summary"
    await form.fill()
    assert {s.field: s.entity for s in sources_of(form.result["result"].options)} == {
        "temperature": second["temperature"],
        "humidity": first["humidity"],
    }


async def test_the_summary_says_which_sensor_was_left(hass, add, device):
    gateway, g = device("GW", platform="ecowitt", tempf="temperature")
    roof, r = device("Roof", "temperature")
    for chosen, left in ((r["temperature"], "GW tempf"), (g["tempf"], "Roof temperature")):
        form = await (await (await add()).fill(devices=[gateway, roof])).fill()
        await (await form.fill(place="outdoor")).fill(sensor=chosen)
        assert f"{left} (21.3 °C): you chose another sensor" in form.shown["content"]


async def test_the_summary_when_a_place_has_no_use(hass, add, device):
    """The light of a room has no field."""
    bedroom, _ = device("Bedroom", "temperature", "light")
    form = await (await (await add()).fill(devices=[bedroom])).fill(place="room")
    left = "Bedroom light (900 lx): nothing to send from there, or no channel left"
    assert left in form.shown["content"]


async def test_a_brand_smartmixin_already_reads(hass, add, device):
    """The station would be there twice. Said, not refused."""
    netatmo, _ = device("Netatmo", "temperature", platform="netatmo")
    form = await (await add()).fill(devices=[netatmo])
    assert form.step == "already_linked"
    assert form.shown["brands"] == "Netatmo"
    await form.fill()
    assert form.step == "device"


async def test_nothing_to_send(hass, add, device):
    plug, _ = device("Plug")
    garden, _ = device("Garden", "temperature")
    form = await (await add()).fill(devices=[])
    assert (form.step, form.result["errors"]) == ("devices", {"devices": "no_device"})
    await form.fill(devices=[plug])
    assert (form.step, form.result["errors"]) == ("devices", {"devices": "no_sensor"})
    assert form.field("devices")[0] == [plug]
    await (await form.fill(devices=[garden])).fill(place="not_sent")
    assert (form.step, form.result["errors"]) == ("devices", {"base": "nothing_chosen"})
    await (await form.fill(devices=[garden])).fill(place="outdoor")
    assert form.step == "summary"


async def test_the_devices_offered(hass, add):
    """All those with a sensor that the mapping may take."""
    form = await add()
    [selector] = form.result["data_schema"].schema.values()
    sensors, leaks = selector.config["entity"]
    assert sensors["domain"] == ["sensor"]
    assert {*sensors["device_class"]} == {*_BY_DEVICE_CLASS, "precipitation"}
    assert (leaks["domain"], leaks["device_class"]) == (["binary_sensor"], ["moisture"])


async def test_the_name_the_user_gave(hass, add, device):
    some, _ = device("ZB-1234", "temperature")
    dr.async_get(hass).async_update_device(some, name_by_user="Cellar")
    form = await (await add()).fill(devices=[some])
    assert form.shown["device"] == "Cellar"


async def test_a_name_that_changes_meanwhile(hass, add, device):
    """The fields of a form are named after the sensors: the answers must still be found."""
    both, ids = device("Both", "temperature", "humidity")
    form = await (await (await add()).fill(devices=[both])).fill(place="each")
    registry = er.async_get(hass)
    hass.states.async_remove(registry.async_get(ids["temperature"]).entity_id)
    humidity = registry.async_get(ids["humidity"]).entity_id
    hass.states.async_set(humidity, "50", {"friendly_name": "Renamed"})
    await form.fill(**{"Both temperature (21.3 °C)": "outdoor", "Both humidity (48 %)": "outdoor"})
    assert "Both humidity (48 %)" in form.shown["content"]
    await form.fill()
    assert len(sources_of(form.result["result"].options)) == 2


async def test_the_pressure_is_not_asked_twice(hass, add, device):
    station, _ = device("Station", "temperature", "humidity", "pressure")
    form = await (await (await add()).fill(devices=[station])).fill(
        place="each", pressure="station"
    )
    assert form.step == "sensors"
    assert form.field("Station pressure (1013 hPa)")[0] == "station"


async def test_two_pressures_on_one_device(hass, add, device):
    station, _ = device("Station", relative="pressure", absolute="pressure")
    form = await (await add()).fill(devices=[station])
    assert form.step == "sensors"


async def test_one_sensor_is_in_one_place(hass, add, device):
    garden, _ = device("Garden", "temperature")
    form = await (await add()).fill(devices=[garden])
    assert "each" not in form.field("place")[1]


async def test_guesses_that_differ(hass, add, device):
    """One of each kind, but one answer would be wrong for one of them."""
    station, _ = device("Station", outdoor_temperature="temperature", indoor_humidity="humidity")
    form = await (await add()).fill(devices=[station])
    assert form.step == "sensors"


async def test_a_device_home_assistant_has_split(hass, add, change, device):
    """Home Assistant 2026.8 gives new ids to a device that several integrations share. The former
    id still finds the device and its sensors, which now say another one."""
    registry = dr.async_get(hass)
    if not hasattr(registry, "async_get_devices_for_composite_device_id"):
        pytest.skip("this Home Assistant splits no device")
    garden, ids = device("Garden", "temperature")
    form = await (await (await add()).fill(devices=[garden])).fill(place="outdoor")
    entry = (await form.fill()).result["result"]
    former = "0" * 32
    registry._devices[garden] = attr.evolve(registry.async_get(garden), composite_device_id=former)
    assert registry.async_get(former) is not None
    hass.config_entries.async_update_entry(entry, options={**entry.options, "devices": [former]})
    await hass.async_block_till_done()
    form = await change(entry)
    assert form.field("devices")[0] == [garden]
    # Also when the page still sends the former one.
    await form.fill(devices=[former])
    assert form.shown["device"] == "Garden"
    assert form.field("place")[0] == "outdoor"
    await (await form.fill(place="outdoor")).fill()
    assert entry.options["devices"] == [garden]
    assert sources_of(entry.options) == [Source(ids["temperature"], "temperature")]


async def test_a_device_made_of_others(hass, add, device):
    """Home Assistant 2026.10: the sensors of a station may be on its child devices."""
    registry = dr.async_get(hass)
    if not hasattr(registry, "async_get_or_create_child"):
        pytest.skip("this Home Assistant has no child devices")
    entry = MockConfigEntry(domain="mqtt")
    entry.add_to_hass(hass)
    station = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("mqtt", "station")}, name="Station"
    )
    child = registry.async_get_or_create_child(
        config_entry_id=entry.entry_id,
        identifiers={("mqtt", "mast")},
        name="Mast",
        parent_device_id=station.id,
    )
    er.async_get(hass).async_get_or_create(
        "sensor", "mqtt", "t", config_entry=entry, device_id=child.id,
        original_name="temperature", original_device_class="temperature",
        capabilities={"state_class": "measurement"}, unit_of_measurement="°C",
    )  # fmt: skip
    form = await (await add()).fill(devices=[station.id])
    assert form.shown["device"] == "Mast"
    await (await form.fill(place="outdoor")).fill()
    assert form.result["result"].options["devices"] == [station.id, child.id]


async def test_a_gateway(hass, add, device):
    """Its sensors are known: only its brand is worth a word."""
    gateway, ids = device("GW", platform="ecowitt", tempf="temperature", yearlyrainin="rain")
    form = await (await add()).fill(devices=[gateway])
    assert form.step == "already_linked"
    await form.fill()
    assert form.step == "summary"
    await form.fill()
    assert sources_of(form.result["result"].options) == [
        Source(ids["tempf"], "temperature"),
        Source(ids["yearlyrainin"], "rain"),
    ]


async def test_a_gateway_without_a_gauge(hass, add, device):
    gateway, _ = device("GW", platform="ecowitt", tempf="temperature")
    form = await (await add()).fill(devices=[gateway])
    assert (await form.fill()).step == "summary"


async def test_a_gateway_again(hass, add, change, device):
    """In the options, its gauge can be refused, and its brand is no news."""
    gateway, ids = device("GW", platform="ecowitt", tempf="temperature", yearlyrainin="rain")
    form = await (await (await add()).fill(devices=[gateway])).fill()
    entry = (await form.fill()).result["result"]
    form = await (await change(entry)).fill(devices=[gateway])
    assert form.step == "rain"
    assert form.field("gauge")[0] == ids["yearlyrainin"]


async def test_a_gateway_added_later(hass, add, change, device):
    garden, _ = device("Garden", "temperature")
    gateway, ids = device("GW", platform="ecowitt", humidity="humidity", yearlyrainin="rain")
    form = await (await (await add()).fill(devices=[garden])).fill(place="outdoor")
    entry = (await form.fill()).result["result"]
    form = await (await (await change(entry)).fill(devices=[garden, gateway])).fill()
    await form.fill(place="outdoor")
    assert form.field("gauge")[0] == ids["yearlyrainin"]


async def test_the_twins_of_a_gateway(hass, add, device):
    """After a change of units, the entities of the other system never change again."""
    gateway, ids = device("GW", platform="ecowitt", tempf="temperature", tempc="temperature")
    form = await (await (await (await add()).fill(devices=[gateway])).fill()).fill()
    assert sources_of(form.result["result"].options) == [Source(ids["tempc"], "temperature")]


async def test_the_summary_says_what_the_user_refused(hass, add, device):
    garden, _ = device("Garden", "temperature", "humidity")
    gauges, g = device("Gauge", yearly_rain="rain", total_rain="rain")
    form = await (await (await add()).fill(devices=[garden, gauges])).fill(place="each")
    await form.fill(
        **{"Garden temperature (21.3 °C)": "outdoor", "Garden humidity (48 %)": "not_sent"}
    )
    await form.fill(gauge=g["total_rain"])
    sent, not_sent = form.shown["content"].split("\n\n**")
    assert "Gauge total rain" in sent
    assert "Garden humidity (48 %): you chose not to send it" in not_sent
    assert "Gauge yearly rain (12.4 mm): another rain counter is sent" in not_sent
    assert "total rain" not in not_sent


async def test_the_summary_without_rain(hass, add, device):
    gauge, _ = device("Gauge", "wind", "rain", "rate")
    form = await (await (await add()).fill(devices=[gauge])).fill(place="outdoor")
    await form.fill(gauge="not_sent")
    _, not_sent = form.shown["content"].split("\n\n**")
    for sensor in ("rain (12.4 mm)", "rate (0 mm/h)"):
        assert f"Gauge {sensor}: you chose not to send it" in not_sent


@pytest.fixture
async def configured(hass, add, device):
    """A garden, a bedroom, a gauge, two thermometers outside, answered to every question."""
    garden, g = device("Garden", "temperature", "humidity", "rain")
    bedroom, b = device("Bedroom", "temperature", "light")
    roof, r = device("Roof", "temperature")
    form = await (await add()).fill(devices=[garden, bedroom, roof])
    await form.fill(place="outdoor")
    await form.fill(**{"place": "room"})
    await form.fill(place="outdoor")
    await form.fill(gauge=g["rain"])
    await form.fill(reset="other")
    await form.fill(sensor=r["temperature"])
    await form.fill()
    return form.result["result"], [garden, bedroom, roof], (g, b, r)


async def test_the_options_show_the_former_answers(hass, change, configured):
    entry, devices, (g, _, r) = configured
    before = dict(entry.options)
    form = await change(entry)
    assert form.field("devices")[0] == devices
    await form.fill(devices=devices)
    for place in ("outdoor", "room", "outdoor"):
        assert form.field("place")[0] == place
        await form.fill(place=place)
    assert form.field("gauge")[0] == g["rain"]
    await form.fill(gauge=g["rain"])
    assert form.field("reset")[0] == "other"
    await form.fill(reset="other")
    assert form.field("sensor")[0] == r["temperature"]
    await form.fill(sensor=r["temperature"])
    await form.fill()
    assert form.result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == before


async def test_changing_the_options(hass, change, configured, aioclient_mock):
    entry, (garden, bedroom, _), (g, _, _) = configured
    requests = len(aioclient_mock.mock_calls)
    form = await change(entry)
    # Without the roof, there is no question any more.
    await form.fill(devices=[garden, bedroom])
    await (await form.fill(place="outdoor")).fill(place="not_sent")
    await (await form.fill(gauge="not_sent")).fill()
    assert sources_of(entry.options) == [
        Source(g["temperature"], "temperature"),
        Source(g["humidity"], "humidity"),
    ]
    # Reloaded, to send what was chosen.
    assert len(aioclient_mock.mock_calls) == requests + 1
    assert entry.state is config_entries.ConfigEntryState.LOADED
    # What was not to be sent stays so, instead of a guess.
    form = await (await change(entry)).fill(devices=[garden, bedroom])
    await form.fill(place="outdoor")
    assert form.field("place")[0] == "not_sent"
    await form.fill(place="not_sent")
    assert form.field("gauge")[0] == "not_sent"


async def test_answers_that_were_dropped(hass, add, device):
    """Going back to the devices starts again."""
    garden, g = device("Garden", "temperature")
    bedroom, _ = device("Bedroom", "temperature")
    form = await (await (await add()).fill(devices=[bedroom])).fill(place="not_sent")
    assert form.step == "devices"
    await (await (await form.fill(devices=[garden])).fill(place="outdoor")).fill()
    assert form.result["result"].options["places"] == {g["temperature"]: "outdoor"}


async def test_another_gauge_than_the_former(hass, change, add, device):
    """Never refused by the user: not to be shown as such."""
    first, a = device("First", yearly_rain="rain")
    second, b = device("Second", yearly_rain="rain")
    form = await (await add()).fill(devices=[first, second])
    entry = (await (await form.fill(gauge=a["yearly_rain"])).fill()).result["result"]
    form = await (await change(entry)).fill(devices=[second])
    assert form.field("gauge") == ("", [b["yearly_rain"], "not_sent"])


async def test_a_counter_that_starts_again_at_midnight(hass, change, add, device):
    gauge, ids = device("Gauge", "rain")
    form = await (await (await add()).fill(devices=[gauge])).fill(gauge=ids["rain"])
    entry = (await (await form.fill(reset="midnight")).fill()).result["result"]
    form = await (await change(entry)).fill(devices=[gauge])
    await form.fill(gauge=ids["rain"])
    assert form.field("reset")[0] == "midnight"


async def test_a_room_keeps_its_channel(hass, change, add, device):
    rooms = [device(name, "temperature") for name in ("Bedroom", "Cellar")]
    form = await (await add()).fill(devices=[room for room, _ in rooms])
    await (await form.fill(place="room")).fill(place="room")
    entry = (await form.fill()).result["result"]
    cellar, ids = rooms[1]
    form = await (await change(entry)).fill(devices=[cellar])
    assert form.field("place")[0] == "room"
    await (await form.fill(place="room")).fill()
    assert sources_of(entry.options) == [Source(ids["temperature"], "temp_humidity_2_temperature")]


async def test_the_answer_rather_than_what_it_gave(hass, change, add, device):
    """Indoors and another room give the same field for these particles."""
    some, _ = device("Purifier", "pm25")
    form = await (await (await add()).fill(devices=[some])).fill(place="room")
    entry = (await form.fill()).result["result"]
    form = await (await change(entry)).fill(devices=[some])
    assert form.field("place")[0] == "room"
    # Without the answer, what it gave.
    hass.config_entries.async_update_entry(entry, options={**entry.options, "places": {}})
    await hass.async_block_till_done()
    form = await (await change(entry)).fill(devices=[some])
    assert form.field("place")[0] == "indoor"


async def test_a_place_that_is_no_longer_possible(hass, change, add, device):
    """The sensor's class was changed: it now measures the water in the ground."""
    some, ids = device("Probe", "humidity")
    form = await (await (await add()).fill(devices=[some])).fill(place="outdoor")
    entry = (await form.fill()).result["result"]
    registry = er.async_get(hass)
    registry.async_update_entity(
        registry.async_get(ids["humidity"]).entity_id, device_class="moisture"
    )
    form = await (await change(entry)).fill(devices=[some])
    assert form.field("place") == ("soil", ["soil", "not_sent"])


async def test_a_device_that_is_gone(hass, change, configured):
    entry, (garden, bedroom, roof), _ = configured
    dr.async_get(hass).async_remove_device(roof)
    form = await change(entry)
    assert form.field("devices")[0] == [garden, bedroom]


async def test_leaving_the_options_changes_nothing(hass, change, configured):
    entry, (garden, *_), _ = configured
    before = dict(entry.options)
    form = await (await change(entry)).fill(devices=[garden])
    hass.config_entries.options.async_abort(form.result["flow_id"])
    assert entry.options == before


def test_what_is_public():
    """As the backend decides (push/modules.py, stations/privacy.py): only the outdoor and the
    lightning modules are shown to others."""
    public = {field for field in contract.FIELDS if is_public(field)}
    assert public == {
        "temperature", "humidity", "dewpoint", "heat_index", "wind_chill", "humidex",
        "apparent_temperature", "pressure_sea_level", "pressure_station", "wind_speed", "wind_dir",
        "wind_gust", "wind_gust_dir", "solar_radiation", "illuminance", "uv", "rain", "rain_rate",
        "et", "lightning_strike_count", "lightning_distance", "lightning_last_distance",
        "lightning_last_time", "pm1_0", "pm2_5", "pm10_0", "co2",
    }  # fmt: skip


def test_every_field_has_a_name():
    names = {k.removeprefix("selector.field.options.") for k in texts("en")}
    for field in contract.FIELDS:
        key, channel = field_label_key(field)
        assert key in names, field
        text = texts("en")[f"selector.field.options.{key}"]
        assert ("{n}" in text) == (channel is not None), field


async def test_the_past_is_sent_unless_the_user_says_no(hass, add, device):
    garden, _ = device("Garden", "temperature")
    form = await add()
    await form.fill(devices=[garden])
    await form.fill(place="outdoor")
    assert form.step == "summary"
    assert form.field("past_readings") == (True, [])
    await form.fill()
    assert form.result["options"]["past_readings"] is True


async def test_the_past_refused_stays_so(hass, add, change, device):
    garden, _ = device("Garden", "temperature")
    form = await add()
    await form.fill(devices=[garden])
    await form.fill(place="outdoor")
    await form.fill(past_readings=False)
    assert form.result["options"]["past_readings"] is False
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    form = await change(entry)
    await form.fill(devices=[garden])
    await form.fill(place="outdoor")
    assert form.field("past_readings") == (False, [])


async def test_a_station_of_the_first_version_was_not_asked(hass, add, change, device):
    garden, _ = device("Garden", "temperature")
    form = await add()
    await form.fill(devices=[garden])
    await form.fill(place="outdoor")
    await form.fill()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    options = {k: v for k, v in entry.options.items() if k != "past_readings"}
    hass.config_entries.async_update_entry(entry, options=options)
    form = await change(entry)
    await form.fill(devices=[garden])
    await form.fill(place="outdoor")
    assert form.field("past_readings") == (False, [])
