"""Sensors of any other brand: what they measure, and where, which only the user knows."""

from __future__ import annotations

from dataclasses import replace

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartmixin import contract
from custom_components.smartmixin.convert import accepts_unit
from custom_components.smartmixin.mapping import (
    Kind,
    Place,
    assign,
    propose,
    rain_sources,
    suggest_place,
)
from custom_components.smartmixin.mapping.entities import Entity, entities_of_devices
from custom_components.smartmixin.mapping.generic import FIELDS_BY_PLACE, kind_of


def sensor(name, device_class=None, unit=None, state_class="measurement", **changes):
    entity = Entity(
        id=changes.pop("id", name),
        entity_id=f"sensor.{name}",
        platform="mqtt",
        unique_id=f"0x00158d0001_{name}",
        device_id=changes.pop("device_id", "device"),
        name="Max's bedroom",
        original_name=changes.pop("original_name", name.replace("_", " ")),
        device_class=device_class,
        state_class=state_class,
        unit=unit,
        translation_key=None,
        diagnostic=False,
        value="1",
    )
    return replace(entity, **changes)


@pytest.mark.parametrize(
    ("entity", "kind"),
    [
        (sensor("temperature", "temperature", "°C"), Kind.TEMPERATURE),
        (sensor("temperature", "temperature", "°F"), Kind.TEMPERATURE),
        (sensor("humidity", "humidity", "%"), Kind.HUMIDITY),
        (sensor("pressure", "atmospheric_pressure", "hPa"), Kind.PRESSURE),
        (sensor("pressure", "pressure", "inHg"), Kind.PRESSURE),
        (sensor("wind_speed", "wind_speed", "km/h"), Kind.WIND_SPEED),
        (sensor("wind_gust", "wind_speed", "km/h"), Kind.WIND_GUST),
        (sensor("wind", "wind_speed", "km/h", translation_key="gust_strength"), Kind.WIND_GUST),
        (sensor("wind_direction", "wind_direction", "°", "measurement_angle"), Kind.WIND_DIR),
        (sensor("wind_dir_deg", None, "°"), Kind.WIND_DIR),
        (sensor("solar_radiation", "irradiance", "W/m²"), Kind.SOLAR),
        (sensor("light", "illuminance", "lx"), Kind.ILLUMINANCE),
        (sensor("uv", None, "UV index"), Kind.UV),
        (sensor("rain_rate", "precipitation_intensity", "mm/h"), Kind.RAIN_RATE),
        (sensor("pm1", "pm1", "μg/m³"), Kind.PM1),
        (sensor("pm25", "pm25", "µg/m³"), Kind.PM2_5),
        (sensor("pm10", "pm10", "µg/m³"), Kind.PM10),
        (sensor("co2", "carbon_dioxide", "ppm"), Kind.CO2),
        (sensor("soil_moisture", "moisture", "%"), Kind.SOIL_MOISTURE),
        (sensor("leak", "moisture", None, None, entity_id="binary_sensor.leak"), Kind.LEAK),
        (sensor("mean_sea_level_pressure", "atmospheric_pressure", "hPa"), Kind.PRESSURE),
        # Not a measure of the weather here, or not one to send.
        (sensor("device_temperature", "temperature", "°C", diagnostic=True), None),
        (sensor("dew_point", "temperature", "°C"), None),
        (sensor("x", "temperature", "°C", translation_key="feels_like"), None),
        (sensor("heat_index", "temperature", "°C"), None),
        (sensor("apparent_temperature", "temperature", "°C"), None),
        (sensor("temperature_max", "temperature", "°C"), None),
        (sensor("max_daily_gust", "wind_speed", "km/h"), None),
        (sensor("wind_lull", "wind_speed", "km/h"), None),
        (sensor("pm25_24h", "pm25", "µg/m³"), None),
        (sensor("pm25_average", "pm25", "µg/m³"), None),
        (sensor("temperature_forecast", "temperature", "°C"), None),
        (sensor("absolute_humidity", "absolute_humidity", "g/m³"), None),
        (sensor("humidity", "humidity", None), None),
        (sensor("rain_today", "precipitation", "mm", "total_increasing"), None),
        (sensor("rain_state", "moisture", None, None, entity_id="binary_sensor.rain_state"), None),
        (sensor("battery", "battery", "%"), None),
        (sensor("angle", None, "°"), None),
        (sensor("state", None, None, None), None),
    ],
    ids=lambda v: v.id if isinstance(v, Entity) else str(v),
)
def test_what_a_sensor_measures(entity, kind):
    assert kind_of(entity) == kind


def test_every_field_that_can_be_chosen_exists():
    for kind, places in FIELDS_BY_PLACE.items():
        for place, template in places.items():
            assert template.format(n=1) in contract.FIELDS, (kind, place)


def test_nothing_is_sent_before_the_user_said_where():
    """Outdoor measures are public: a bedroom must never become the weather of a town."""
    entities = [sensor("temperature", "temperature", "°C"), sensor("humidity", "humidity", "%")]
    proposal = propose(entities)
    assert proposal.known == ()
    assert [(p.entity.id, p.kind) for p in proposal.to_place] == [
        ("temperature", Kind.TEMPERATURE),
        ("humidity", Kind.HUMIDITY),
    ]


T = sensor("temperature", "temperature", "°C")
H = sensor("humidity", "humidity", "%")
LUX = sensor("light", "illuminance", "lx")
SOIL = sensor("moisture", "moisture", "%")


def on(device, *entities):
    return [replace(e, id=f"{device}.{e.id}", device_id=device) for e in entities]


def fields(assigned):
    return {source.entity: source.field for source in assigned.sources}


def test_places():
    placed = [
        *((e, Place.OUTDOOR) for e in on("garden", T, H, LUX)),
        *((e, Place.INDOOR) for e in on("console", T, H, LUX)),
        *((e, Place.ROOM) for e in on("bedroom", T, H)),
        *((e, Place.ROOM) for e in on("cellar", H, T)),
        *((e, Place.SOIL) for e in on("lawn", SOIL, T, LUX)),
        *((e, Place.PROBE) for e in on("pool", T)),
    ]
    assigned = assign(placed, taken={})
    assert fields(assigned) == {
        "garden.temperature": "temperature",
        "garden.humidity": "humidity",
        "garden.light": "illuminance",
        "console.temperature": "indoor_temperature",
        "console.humidity": "indoor_humidity",
        "bedroom.temperature": "temp_humidity_1_temperature",
        "bedroom.humidity": "temp_humidity_1_humidity",
        "cellar.humidity": "temp_humidity_2_humidity",
        "cellar.temperature": "temp_humidity_2_temperature",
        "lawn.moisture": "soil_1_moisture_pct",
        "lawn.temperature": "soil_1_temperature",
        "pool.temperature": "probe_1_temperature",
    }
    # The light in a room, or on a soil probe, is not the light outside.
    assert [e.id for e in assigned.left_out] == ["console.light", "lawn.light"]


def test_channels_never_move():
    """A chart follows a channel: adding a sensor must not renumber the others."""
    taken = {
        "temp_humidity_2_temperature": "bedroom",
        "temp_humidity_1_humidity": "gone",
        "temperature": "garden",
    }
    placed = [
        *((e, Place.ROOM) for e in on("attic", T, H)),
        *((e, Place.ROOM) for e in on("bedroom", H)),
        *((e, Place.OUTDOOR) for e in on("balcony", T)),
    ]
    assigned = assign(placed, taken)
    assert fields(assigned) == {
        # Not channel 1, where another sensor's humidity is.
        "attic.temperature": "temp_humidity_3_temperature",
        "attic.humidity": "temp_humidity_3_humidity",
        # Beside its own temperature.
        "bedroom.humidity": "temp_humidity_2_humidity",
    }
    assert [e.id for e in assigned.left_out] == ["balcony.temperature"]


def test_one_device_with_several_probes():
    probes = [replace(SOIL, id=f"p{i}") for i in range(3)]
    assigned = assign([(p, Place.SOIL) for p in probes], taken={})
    assert fields(assigned) == {f"p{i}": f"soil_{i + 1}_moisture_pct" for i in range(3)}


def test_more_sensors_than_channels():
    rooms = [e for i in range(10) for e in on(f"room{i}", T)]
    assigned = assign([(e, Place.ROOM) for e in rooms], taken={})
    assert len(assigned.sources) == 8
    assert [e.device_id for e in assigned.left_out] == ["room8", "room9"]


def test_pressure_is_asked_for_by_itself():
    pressure = sensor("pressure", "atmospheric_pressure", "hPa")
    assert fields(assign([(pressure, Place.SEA_LEVEL)], {})) == {"pressure": "pressure_sea_level"}
    assert fields(assign([(pressure, Place.STATION)], {})) == {"pressure": "pressure_station"}
    assert fields(assign([(pressure, Place.OUTDOOR)], {})) == {}


@pytest.mark.parametrize(
    ("entities", "names", "place"),
    [
        ([T, H, sensor("wind", "wind_speed", "m/s")], "Station", Place.OUTDOOR),
        ([T, SOIL], "Flower", Place.SOIL),
        ([T, H], "Outdoor sensor", Place.OUTDOOR),
        ([T, H], "Capteur extérieur", Place.OUTDOOR),
        ([T, H], "Living room indoor", Place.INDOOR),
        ([T, H], "Bedroom", None),
        ([T, H], "Outdoor probe near the indoor unit", None),
    ],
)
def test_a_first_guess_of_the_place(entities, names, place):
    """Only what the form shows first: the user decides."""
    assert suggest_place(entities, names) == place


RAIN = sensor("rain", "precipitation", "mm", "total_increasing")
RATE = sensor("rate", "precipitation_intensity", "mm/h")


def test_rain_of_an_unknown_gauge():
    """When its counter starts again is a question for the user."""
    proposal = propose([RAIN, RATE, T])
    (rain,) = proposal.rain
    assert (rain.counter, rain.rate, rain.daily, rain.kind) == (RAIN, RATE, None, "unknown")
    assert [p.entity for p in proposal.to_place] == [T]
    with pytest.raises(ValueError, match="daily"):
        rain_sources(rain)


@pytest.mark.parametrize(
    "entity",
    [
        # A rolling hour: its falls look like resets, and its rises would count again.
        replace(RAIN, state_class=None),
        replace(RAIN, state_class="measurement"),
        # Netatmo's last hour, WeatherFlow's last minute: an amount per report.
        replace(RAIN, state_class="total"),
        replace(RAIN, original_name="Rain last hour"),
        replace(RAIN, original_name="Rain last 24 h"),
        replace(RAIN, unique_id="gauge_rain_24h"),
        replace(RAIN, original_name="Rain yesterday"),
        replace(RAIN, unit="%"),
        replace(RAIN, diagnostic=True),
    ],
)
def test_what_is_not_a_rain_counter_is_never_offered(entity):
    proposal = propose([entity])
    assert proposal.rain == ()
    assert proposal.to_place == ()


def test_a_rate_without_a_counter():
    (placeable,) = propose([RATE]).to_place
    assert placeable.kind is Kind.RAIN_RATE


def test_known_units_only():
    for entity in (T, H, RAIN, RATE, LUX, SOIL):
        kind = kind_of(entity)
        if kind:
            template = next(iter(FIELDS_BY_PLACE[kind].values()))
            assert accepts_unit(template.format(n=1), entity.unit)


async def test_reading_the_registries(hass):
    entry = MockConfigEntry(domain="mqtt")
    entry.add_to_hass(hass)
    devices, registry = dr.async_get(hass), er.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("mqtt", "a")}
    )
    other = devices.async_get_or_create(config_entry_id=entry.entry_id, identifiers={("mqtt", "b")})

    def add(domain, name, device_id=device.id, **kwargs):
        return registry.async_get_or_create(
            domain,
            "mqtt",
            name,
            config_entry=entry,
            device_id=device_id,
            original_name=name,
            **kwargs,
        )

    temperature = add(
        "sensor", "temp",
        capabilities={"state_class": "measurement"},
        original_device_class="temperature",
        unit_of_measurement="°C",
        translation_key="outdoor",
    )  # fmt: skip
    hass.states.async_set(temperature.entity_id, "39.2", {"unit_of_measurement": "°F"})
    add("binary_sensor", "leak", original_device_class="moisture")
    chosen = add("sensor", "chosen", original_device_class=None)
    registry.async_update_entity(chosen.entity_id, device_class="humidity", name="My humidity")
    add("sensor", "off", disabled_by=er.RegistryEntryDisabler.USER)
    add("switch", "plug")
    add("sensor", "elsewhere", device_id=other.id)
    found = {e.unique_id: e for e in entities_of_devices(hass, [device.id])}
    assert set(found) == {"temp", "leak", "chosen"}
    assert found["temp"] == Entity(
        id=temperature.id,
        entity_id=temperature.entity_id,
        platform="mqtt",
        unique_id="temp",
        device_id=device.id,
        name="temp",
        original_name="temp",
        device_class="temperature",
        state_class="measurement",
        # What the state is shown in, not what the entity was created with.
        unit="°F",
        translation_key="outdoor",
        diagnostic=False,
        value="39.2",
    )
    assert (found["leak"].domain, found["leak"].value) == ("binary_sensor", None)
    assert (found["chosen"].device_class, found["chosen"].name) == ("humidity", "My humidity")
    assert found["chosen"].original_name == "chosen"
