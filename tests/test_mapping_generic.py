"""Sensors of any other brand: what they measure, and where, which only the user knows."""

from __future__ import annotations

import random
from dataclasses import replace
from zoneinfo import ZoneInfo

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartmixin import contract
from custom_components.smartmixin.builder import RecordBuilder, Source
from custom_components.smartmixin.mapping import (
    Conflict,
    Entity,
    Kind,
    Place,
    Reason,
    decide,
    entities_of_devices,
)
from custom_components.smartmixin.mapping import propose as propose_any
from custom_components.smartmixin.mapping.generic import FIELDS_BY_PLACE, read


def propose(entities, **kwargs):
    return propose_any(entities, metric=True, **kwargs)


def sensor(name, device_class=None, unit=None, state_class="measurement", **changes):
    entity = Entity(
        id=name,
        entity_id=f"sensor.{name}",
        platform="mqtt",
        unique_id=f"0x00158d0001_{name}",
        device_id="device",
        name="Max's bedroom",
        original_name=name.replace("_", " "),
        device_class=device_class,
        state_class=state_class,
        unit=unit,
        translation_key=None,
        diagnostic=False,
        value="1",
    )
    return replace(entity, **changes)


T = sensor("temperature", "temperature", "°C")
H = sensor("humidity", "humidity", "%")
LUX = sensor("light", "illuminance", "lx")
SOIL = sensor("moisture", "moisture", "%")
WIND = sensor("wind", "wind_speed", "m/s")
GUST = sensor("wind_gust", "wind_speed", "m/s")
RAIN = sensor("rain", "precipitation", "mm", "total_increasing")
RATE = sensor("rate", "precipitation_intensity", "mm/h")
LEAK = sensor("leak", "moisture", None, None, entity_id="binary_sensor.leak")


def on(device, *entities):
    return [replace(e, id=f"{device}.{e.id}", device_id=device) for e in entities]


@pytest.mark.parametrize(
    ("entity", "expected"),
    [
        (T, Kind.TEMPERATURE),
        (replace(T, unit="°F"), Kind.TEMPERATURE),
        (H, Kind.HUMIDITY),
        (sensor("pressure", "atmospheric_pressure", "hPa"), Kind.PRESSURE),
        (sensor("pressure", "pressure", "inHg"), Kind.PRESSURE),
        (sensor("mean_sea_level_pressure", "atmospheric_pressure", "hPa"), Kind.PRESSURE),
        (WIND, Kind.WIND_SPEED),
        (GUST, Kind.WIND_GUST),
        (replace(WIND, translation_key="gust_strength"), Kind.WIND_GUST),
        (replace(WIND, original_name="Rafale"), Kind.WIND_GUST),
        (replace(WIND, original_name="Windböe"), Kind.WIND_GUST),
        (sensor("wind_direction", "wind_direction", "°", "measurement_angle"), Kind.WIND_DIR),
        (sensor("wind_dir_deg", None, "°"), Kind.WIND_DIR),
        # Netatmo and Ambient Weather.
        (sensor("gust_angle", "wind_direction", "°"), Kind.WIND_GUST_DIR),
        (sensor("x", "wind_direction", "°", unique_id="3C:61_windgustdir"), Kind.WIND_GUST_DIR),
        (sensor("solar_radiation", "irradiance", "W/m²"), Kind.SOLAR),
        (LUX, Kind.ILLUMINANCE),
        (sensor("uv", None, "UV index"), Kind.UV),
        (sensor("uv", None, "UVI"), Kind.UV),
        (RATE, Kind.RAIN_RATE),
        (sensor("pm1", "pm1", "μg/m³"), Kind.PM1),
        (sensor("pm25", "pm25", "µg/m³"), Kind.PM2_5),
        (sensor("pm10", "pm10", "µg/m³"), Kind.PM10),
        (sensor("co2", "carbon_dioxide", "ppm"), Kind.CO2),
        (SOIL, Kind.SOIL_MOISTURE),
        (LEAK, Kind.LEAK),
        # Not a measure of now.
        *(
            (sensor(name, "temperature", "°C"), Reason.NOT_A_MEASURE)
            for name in (
                "dew_point", "feels_like", "heat_index", "wind_chill", "chill", "humidex",
                "apparent_temperature", "wet_bulb", "realfeel", "temperature_max", "min_temp",
                "temperature_forecast", "temperature_24h", "last_hour", "hourly_temperature",
                "highest", "lowest", "high_temperature", "normal_low", "trend", "target",
                "temperature_feeling",
                "Taupunkt", "Point de rosée", "Température ressentie", "Gefühlte Temperatur",
            )
        ),
        (replace(T, translation_key="feels_like"), Reason.NOT_A_MEASURE),
        (sensor("max_daily_gust", "wind_speed", "km/h"), Reason.NOT_A_MEASURE),
        (sensor("wind_lull", "wind_speed", "km/h"), Reason.NOT_A_MEASURE),
        (sensor("vapor_pressure", "pressure", "hPa"), Reason.NOT_A_MEASURE),
        (sensor("vpd", "pressure", "hPa"), Reason.NOT_A_MEASURE),
        (sensor("pm25_24h", "pm25", "µg/m³"), Reason.NOT_A_MEASURE),
        (sensor("pm25_average", "pm25", "µg/m³"), Reason.NOT_A_MEASURE),
        (sensor("humidity", "humidity", None), Reason.WRONG_UNIT),
        (sensor("pressure", "pressure", "°C"), Reason.WRONG_UNIT),
        # Of no interest here: not worth a word.
        (replace(T, diagnostic=True), None),
        (replace(LEAK, original_name="Rain state"), None),
        (replace(LEAK, original_name="Regen"), None),
        (sensor("absolute_humidity", "absolute_humidity", "g/m³"), None),
        (sensor("battery", "battery", "%"), None),
        (sensor("angle", None, "°"), None),
        (sensor("state", None, None, None), None),
    ],
    ids=lambda v: v.id if isinstance(v, Entity) else str(v),
)  # fmt: skip
def test_what_a_sensor_measures(entity, expected):
    assert read(entity) == expected


@pytest.mark.parametrize(
    "unique_id",
    [
        "00:15:8d:00:02:45:dc:53-1-1026",  # Zigbee, an Aqara
        "A4:C1:38:5D:8D:18-temperature",  # Bluetooth
        "70:ee:50:3d:12:aa-temperature",  # Netatmo
        "0x00158d00024d1h_temperature"[:20] + "_temperature",
        "7d8e4b1a-3d5f-4c1d-9d2d-8d7d6d5d4d3d",
        "1h2k3-24 temperature",
        12345,
    ],
)
def test_addresses_are_not_words(unique_id):
    """``8d`` in a Xiaomi address is not eight days."""
    assert read(replace(T, unique_id=str(unique_id))) is Kind.TEMPERATURE
    assert len(propose([replace(RAIN, unique_id=str(unique_id))]).rain) == 1


def test_where_each_measure_can_go():
    """Outdoor measures are public. Nothing from inside a house may go to one of them."""
    public = {
        template
        for places in FIELDS_BY_PLACE.values()
        for place, template in places.items()
        if place in (Place.OUTDOOR, Place.SEA_LEVEL, Place.STATION)
    } - {"leak_{n}"}
    assert public == {
        "temperature", "humidity", "pressure_sea_level", "pressure_station", "wind_speed",
        "wind_gust", "wind_dir", "wind_gust_dir", "solar_radiation", "illuminance", "uv",
        "rain_rate", "pm1_0", "pm2_5", "pm10_0", "co2",
    }  # fmt: skip
    private = {
        (kind, place): template
        for kind, places in FIELDS_BY_PLACE.items()
        for place, template in places.items()
        if template not in public
    }
    assert private == {
        (Kind.TEMPERATURE, Place.INDOOR): "indoor_temperature",
        (Kind.TEMPERATURE, Place.ROOM): "temp_humidity_{n}_temperature",
        (Kind.TEMPERATURE, Place.SOIL): "soil_{n}_temperature",
        (Kind.TEMPERATURE, Place.PROBE): "probe_{n}_temperature",
        (Kind.HUMIDITY, Place.INDOOR): "indoor_humidity",
        (Kind.HUMIDITY, Place.ROOM): "temp_humidity_{n}_humidity",
        (Kind.HUMIDITY, Place.SOIL): "soil_{n}_moisture_pct",
        (Kind.PM2_5, Place.INDOOR): "pm25_{n}",
        (Kind.PM2_5, Place.ROOM): "pm25_{n}",
        (Kind.CO2, Place.INDOOR): "indoor_co2",
        (Kind.SOIL_MOISTURE, Place.SOIL): "soil_{n}_moisture_pct",
        (Kind.LEAK, Place.OUTDOOR): "leak_{n}",
        (Kind.LEAK, Place.INDOOR): "leak_{n}",
        (Kind.LEAK, Place.ROOM): "leak_{n}",
    }
    for places in FIELDS_BY_PLACE.values():
        for template in places.values():
            assert template.format(n=1) in contract.FIELDS
    outdoor = {k: p[Place.OUTDOOR] for k, p in FIELDS_BY_PLACE.items() if Place.OUTDOOR in p}
    assert outdoor == {
        Kind.TEMPERATURE: "temperature", Kind.HUMIDITY: "humidity", Kind.WIND_SPEED: "wind_speed",
        Kind.WIND_GUST: "wind_gust", Kind.WIND_DIR: "wind_dir", Kind.UV: "uv",
        Kind.WIND_GUST_DIR: "wind_gust_dir", Kind.SOLAR: "solar_radiation",
        Kind.ILLUMINANCE: "illuminance", Kind.RAIN_RATE: "rain_rate", Kind.PM1: "pm1_0",
        Kind.PM2_5: "pm2_5", Kind.PM10: "pm10_0", Kind.CO2: "co2", Kind.LEAK: "leak_{n}",
    }  # fmt: skip


def test_nothing_is_sent_before_the_user_said_where():
    proposal = propose([T, H, RAIN])
    assert proposal.known == ()
    assert [(p.entity, p.kind) for p in proposal.to_place] == [
        (T, Kind.TEMPERATURE),
        (H, Kind.HUMIDITY),
    ]
    assert not proposal.rain_is_sure
    assert decide(proposal, {}).sources == ()


def settle(places, stored=(), entities=None, chosen=None):
    """``places``: ``{place: entities}``."""
    everything = entities or [e for group in places.values() for e in group]
    placed = {e.id: place for place, group in places.items() for e in group}
    return decide(propose(everything, stored=stored), placed, stored=stored, chosen=chosen or {})


def fields(decision):
    return {source.entity: source.field for source in decision.sources}


def test_places():
    decision = settle(
        {
            Place.OUTDOOR: on("garden", T, H, LUX),
            Place.INDOOR: on("console", T, H, LUX),
            Place.ROOM: [*on("bedroom", T, H), *on("cellar", H, T)],
            Place.SOIL: on("lawn", SOIL, T, LUX),
            Place.PROBE: on("pool", T),
        }
    )
    assert fields(decision) == {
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
    assert [e.id for e in decision.left_out] == ["console.light", "lawn.light"]
    assert decision.conflicts == ()


def test_two_sensors_for_one_field_is_a_question():
    """Not the first by name: that one may be the living room."""
    garden, balcony = on("garden", T, H), on("balcony", T)
    decision = settle({Place.OUTDOOR: [*garden, *balcony]})
    assert decision.conflicts == (Conflict("temperature", (garden[0], balcony[0])),)
    assert fields(decision) == {"garden.humidity": "humidity"}


def gateway(key, **changes):
    entity = replace(T, id=key, platform="ecowitt", unique_id=f"ABC-{key}", device_id="gateway")
    return replace(entity, **changes)


def test_the_answer_settles_a_conflict():
    garden, balcony = on("garden", T)[0], on("balcony", T)[0]
    decision = settle({Place.OUTDOOR: [garden, balcony]}, chosen={"temperature": balcony.id})
    assert decision.conflicts == ()
    assert fields(decision) == {balcony.id: "temperature"}
    assert decision.left_out == (garden,)


def test_a_gateway_and_another_sensor_outdoors():
    """A better thermometer than the gateway's, perhaps: a question too."""
    garden, ecowitt = on("garden", T)[0], gateway("tempc")
    everything = {"entities": [ecowitt, garden]}
    decision = settle({Place.OUTDOOR: [garden]}, **everything)
    assert decision.conflicts == (Conflict("temperature", (ecowitt, garden)),)
    assert decision.sources == ()
    for winner, loser in ((garden, ecowitt), (ecowitt, garden)):
        settled = settle({Place.OUTDOOR: [garden]}, chosen={"temperature": winner.id}, **everything)
        assert fields(settled) == {winner.id: "temperature"}
        assert settled.left_out == (loser,)
    # An answer that no longer makes sense is asked again.
    again = settle({Place.OUTDOOR: [garden]}, chosen={"temperature": "gone"}, **everything)
    assert again.conflicts == decision.conflicts


def test_channels_of_the_gateway_are_not_shared():
    room = on("room", T, H)
    decision = settle({Place.ROOM: room}, entities=[gateway("temp1c"), *room])
    assert fields(decision) == {
        "temp1c": "temp_humidity_1_temperature",
        "room.temperature": "temp_humidity_2_temperature",
        "room.humidity": "temp_humidity_2_humidity",
    }


def test_the_setup_again_moves_nothing():
    """A chart follows a channel."""
    rooms = [*on("b", T, H), *on("c", T, H)]
    garden = on("garden", T)
    first = settle({Place.ROOM: rooms, Place.OUTDOOR: garden})
    assert settle({Place.ROOM: rooms, Place.OUTDOOR: garden}, stored=first.sources) == first
    # With a new room before them, and one removed.
    now = [*on("a", T, H), *on("c", T, H)]
    second = settle({Place.ROOM: now, Place.OUTDOOR: garden}, stored=first.sources)
    assert fields(second) == {
        "a.temperature": "temp_humidity_1_temperature",
        "a.humidity": "temp_humidity_1_humidity",
        "c.temperature": "temp_humidity_2_temperature",
        "c.humidity": "temp_humidity_2_humidity",
        "garden.temperature": "temperature",
    }


def test_a_sensor_added_to_a_device_joins_its_channel():
    a, b = on("a", T, H), on("b", T, H)
    stored = settle({Place.ROOM: [a[0], b[0]]}).sources
    again = settle({Place.ROOM: [b[1], a[1], b[0], a[0]]}, stored=stored)
    assert fields(again) == {
        "a.temperature": "temp_humidity_1_temperature",
        "a.humidity": "temp_humidity_1_humidity",
        "b.temperature": "temp_humidity_2_temperature",
        "b.humidity": "temp_humidity_2_humidity",
    }


def test_a_sensor_that_moves_leaves_its_channel():
    a = on("a", T)
    stored = settle({Place.ROOM: a}).sources
    assert fields(settle({Place.OUTDOOR: a}, stored=stored)) == {"a.temperature": "temperature"}


def test_a_gateway_does_not_take_a_stored_channel():
    room = on("room", T)
    stored = settle({Place.ROOM: room}).sources
    ecowitt = gateway("temp1c")
    entities = [ecowitt, *room]
    decision = settle({Place.ROOM: room}, stored=stored, entities=entities)
    assert decision.sources == stored
    assert decision.left_out == (ecowitt,)


@pytest.mark.parametrize("place", [None, Place.OUTDOOR, Place.PROBE])
def test_a_channel_goes_to_the_gateway_once_free(place):
    """At once, not the next time."""
    room = on("room", T)
    stored = settle({Place.ROOM: room}).sources
    decision = settle(
        {place: room} if place else {}, stored=stored, entities=[gateway("temp1c"), *room]
    )
    assert fields(decision)["temp1c"] == "temp_humidity_1_temperature"


def test_a_stored_sensor_that_can_no_longer_be_read_holds_nothing():
    stored = [
        Source("garden.temperature", "temperature"),
        Source("x", "temp_humidity_1_temperature"),
    ]
    entities = [
        gateway("tempc"),
        gateway("temp1c"),
        replace(on("garden", T)[0], original_name="Dew point"),
        replace(T, id="x", unit="%"),
    ]
    assert fields(settle({}, stored=stored, entities=entities)) == {
        "tempc": "temperature",
        "temp1c": "temp_humidity_1_temperature",
    }


def test_the_form_shows_the_former_answers():
    """Not the guess again: one click would make public what the user had corrected."""
    entities = [T, WIND, replace(H, original_name="Moisture"), RAIN]
    placed = {T.id: Place.ROOM, WIND.id: Place.OUTDOOR, H.id: Place.SOIL}
    first = propose(entities)
    assert (first.to_place[0].stored, first.to_place[0].guess) == (None, Place.OUTDOOR)
    assert first.stored_rain is None
    decision = decide(first, placed, first.rain[0], daily=True)
    again = propose(entities, stored=decision.sources)
    assert {p.entity.id: p.stored for p in again.to_place} == placed
    assert again.stored_rain == replace(first.rain[0], daily=True)
    assert decide(again, placed, again.stored_rain, stored=decision.sources) == decision


def test_one_device_with_several_sensors_of_a_kind():
    """Never the temperature of the attic with the humidity of the cellar."""

    def named(name, entity):
        return replace(entity, id=name, original_name=name)

    entities = [
        named("Attic temperature", T),
        named("Cellar humidity", H),
        named("Cellar temperature", T),
        named("Barn humidity", H),
    ]
    assert fields(settle({Place.ROOM: entities})) == {
        "Attic temperature": "temp_humidity_1_temperature",
        "Cellar humidity": "temp_humidity_2_humidity",
        "Cellar temperature": "temp_humidity_2_temperature",
        "Barn humidity": "temp_humidity_3_humidity",
    }
    probes = [named(f"Probe {i}", SOIL) for i in range(3)]
    assert list(fields(settle({Place.SOIL: probes})).values()) == [
        "soil_1_moisture_pct",
        "soil_2_moisture_pct",
        "soil_3_moisture_pct",
    ]


def test_one_of_several_sensors_placed_elsewhere():
    """The attic's temperature and the cellar's humidity do not become one room for that."""
    attic, cellar_t, cellar_h = (
        replace(T, id="a", original_name="Attic temperature"),
        replace(T, id="b", original_name="Cellar temperature"),
        replace(H, id="c", original_name="Cellar humidity"),
    )
    for others in ({}, {Place.PROBE: [cellar_t]}):
        decision = settle(
            {Place.ROOM: [attic, cellar_h], **others}, entities=[attic, cellar_t, cellar_h]
        )
        assert fields(decision)["a"] == "temp_humidity_1_temperature"
        assert fields(decision)["c"] == "temp_humidity_2_humidity"


def test_soil_probes_of_one_device_by_their_numbers():
    entities = [
        replace(e, id=f"{name} {i}", original_name=f"Soil {name} {i}")
        for i in (1, 2)
        for name, e in (("temperature", T), ("moisture", SOIL))
    ]
    assert fields(settle({Place.SOIL: entities})) == {
        "temperature 1": "soil_1_temperature",
        "moisture 1": "soil_1_moisture_pct",
        "temperature 2": "soil_2_temperature",
        "moisture 2": "soil_2_moisture_pct",
    }


def test_leaks_have_a_channel_each():
    leaks = [*on("a", LEAK), *on("b", LEAK)]
    assert list(fields(settle({Place.INDOOR: leaks})).values()) == ["leak_1", "leak_2"]


def test_entities_without_a_device_share_nothing():
    alone = [replace(T, device_id=None), replace(H, device_id=None)]
    assert list(fields(settle({Place.ROOM: alone})).values()) == [
        "temp_humidity_1_temperature",
        "temp_humidity_2_humidity",
    ]


def test_two_sensors_stored_on_one_channel():
    """An entry edited by hand: they are parted, and nothing breaks."""
    a, b = on("a", T)[0], on("b", T)[0]
    stored = [Source(e.id, "temp_humidity_1_temperature") for e in (a, b)]
    assert fields(settle({Place.ROOM: [a, b]}, stored=stored)) == {
        a.id: "temp_humidity_1_temperature",
        b.id: "temp_humidity_2_temperature",
    }


@pytest.mark.parametrize(
    ("celsius", "fahrenheit", "metric", "live"),
    [
        ("20", None, True, "tempc"),
        (None, "68", False, "tempf"),
        # Units changed, Home Assistant not started again: the former still speaks.
        ("20", None, False, "tempc"),
        (None, "68", True, "tempf"),
        # Neither: the one that will.
        (None, None, True, "tempc"),
        (None, None, False, "tempf"),
        ("20", "68", True, "tempc"),
        ("20", "68", False, "tempf"),
    ],
)
def test_the_live_one_of_two_twins(celsius, fahrenheit, metric, live):
    twins = [gateway("tempc", value=celsius), gateway("tempf", value=fahrenheit, unit="°F")]
    for entities in (twins, twins[::-1]):
        assert [s.entity for s in propose_any(entities, metric=metric).known] == [live]


def test_more_sensors_than_channels():
    rooms = [e for i in range(10) for e in on(f"room{i}", T)]
    decision = settle({Place.ROOM: rooms})
    assert len(decision.sources) == 8
    assert [e.device_id for e in decision.left_out] == ["room8", "room9"]
    # Moisture has more channels than the temperature of the soil: 1 and 10 are not the same.
    soil = [e for i in range(17) for e in on(f"s{i:02}", SOIL)]
    decision = settle({Place.SOIL: soil})
    assert [s.field for s in decision.sources] == [f"soil_{i}_moisture_pct" for i in range(1, 17)]
    assert [e.device_id for e in decision.left_out] == ["s16"]


def test_pressure_is_asked_for_by_itself():
    pressure = sensor("pressure", "atmospheric_pressure", "hPa")
    assert propose([pressure, WIND]).to_place[0].guess is None
    assert fields(settle({Place.SEA_LEVEL: [pressure]})) == {"pressure": "pressure_sea_level"}
    assert fields(settle({Place.STATION: [pressure]})) == {"pressure": "pressure_station"}
    assert fields(settle({Place.OUTDOOR: [pressure]})) == {}


def named(entity, **names):
    return replace(entity, **names)


@pytest.mark.parametrize(
    ("entities", "device", "guess"),
    [
        ([T, WIND], "Station", Place.OUTDOOR),
        # Ambient Weather: one device, inside and outside.
        ([replace(T, original_name="Inside temperature"), WIND], "Station", Place.INDOOR),
        ([replace(H, translation_key="humidity_indoor"), WIND], "Station", Place.INDOOR),
        ([replace(T, original_name="Temperature 3"), WIND], "Station", Place.ROOM),
        ([replace(T, original_name="Außentemperatur Garten")], "", Place.OUTDOOR),
        ([T, SOIL], "Flower", Place.SOIL),
        ([SOIL, WIND], "", Place.SOIL),
        ([replace(T, original_name="Soil temperature 10"), WIND], "", Place.SOIL),
        ([replace(H, translation_key="soil_humidity_1"), WIND], "", Place.SOIL),
        ([replace(T, original_name="Temperature 10"), WIND], "", Place.ROOM),
        ([replace(T, original_name="Temp1"), WIND], "", Place.ROOM),
        ([replace(T, original_name=None), WIND], "", Place.OUTDOOR),
        ([replace(T, original_name="Air temperature"), WIND], "", Place.OUTDOOR),
        # Words we do not know: no guess, whatever else the device measures.
        *(
            ([replace(T, original_name=name), WIND], "Outdoor station", None)
            for name in (
                "Console temperature",
                "Living room temperature",
                "inTemp",
                "in_temp",
                "Temperature A",
            )
        ),
        # A motion sensor in a bathroom measures UV and light.
        ([T, sensor("uv", None, "UV index"), LUX], "MultiSensor 6", None),
        ([sensor("uv", None, "UV index"), WIND], "", Place.OUTDOOR),
        ([sensor("CO2", "carbon_dioxide", "ppm"), WIND], "", Place.OUTDOOR),
        ([sensor("PM 2.5", "pm25", "µg/m³"), WIND], "", Place.OUTDOOR),
        ([T], "Outdoor sensor", Place.OUTDOOR),
        ([T], "Capteur extérieur", Place.OUTDOOR),
        ([T], "Living room indoor", Place.INDOOR),
        ([T], "Bedroom", None),
        ([T], "Outdoor probe near the indoor unit", None),
        ([WIND], "Indoor", Place.OUTDOOR),
        # A presence sensor measures light too.
        ([T, LUX], "Hall", None),
        ([sensor("PM2.5", "pm25", "µg/m³"), WIND], "", Place.OUTDOOR),
        # No field for the light of a room.
        ([LUX], "Indoor", None),
    ],
)
def test_a_first_guess_of_the_place(entities, device, guess):
    """Only what the form shows first."""
    proposal = propose(entities, device_names={"device": device})
    assert proposal.to_place[0].guess == guess


def test_the_numbers_of_an_address_are_not_channels():
    zigbee = replace(T, unique_id="00:15:8d:00:02:45:dc:53-1-1026")
    (placeable,) = propose([zigbee], device_names={"device": "Outdoor"}).to_place
    assert placeable.guess is Place.OUTDOOR


def test_guesses_do_not_cross_devices():
    proposal = propose([*on("a", T), *on("b", WIND), replace(T, device_id=None),
                        replace(WIND, device_id=None)])  # fmt: skip
    assert [p.guess for p in proposal.to_place] == [None, Place.OUTDOOR, None, Place.OUTDOOR]


def test_an_ambient_station_as_guessed():
    """The living room must not become the weather of the town."""
    station = [
        sensor(key, device_class, unit, original_name=name, translation_key=key)
        for key, device_class, unit, name in (
            ("inside_temperature", "temperature", "°F", "Inside temperature"),
            ("humidity_indoor", "humidity", "%", "Humidity indoor"),
            ("temperature", "temperature", "°F", "Temperature"),
            ("humidity", "humidity", "%", "Humidity"),
            ("wind_direction", "wind_direction", "°", "Wind direction"),
            ("wind_gust_direction", "wind_direction", "°", "Wind gust direction"),
            ("wind_speed", "wind_speed", "mph", "Wind speed"),
        )
    ]
    proposal = propose(station)
    decision = decide(proposal, {p.entity.id: p.guess for p in proposal.to_place})
    assert fields(decision) == {
        "inside_temperature": "indoor_temperature",
        "humidity_indoor": "indoor_humidity",
        "temperature": "temperature",
        "humidity": "humidity",
        "wind_direction": "wind_dir",
        "wind_gust_direction": "wind_gust_dir",
        "wind_speed": "wind_speed",
    }


def test_rain_of_an_unknown_gauge():
    """When its counter starts again is a question for the user."""
    proposal = propose([RAIN, RATE, T])
    (rain,) = proposal.rain
    assert (rain.counter, rain.rate, rain.daily, rain.kind) == (RAIN, RATE, None, "unknown")
    assert [p.entity for p in proposal.to_place] == [T]
    with pytest.raises(ValueError, match="daily"):
        decide(proposal, {}, rain)
    for daily in (True, False):
        assert decide(proposal, {}, rain, daily=daily).sources == (
            Source("rain", "rain", daily=daily),
            Source("rate", "rain_rate"),
        )


def test_the_longest_counter_first():
    """After a time without Home Assistant, less is lost. Only the shortest needs a question."""
    names = ("Daily rain", "Lifetime rain", "Weekly rain", "Monthly rain", "Yearly rain",
             "Total precipitation today", "Rain")  # fmt: skip
    proposal = propose([replace(RAIN, id=n, original_name=n) for n in names])
    rains = proposal.rain
    assert [(r.counter.id, r.daily) for r in rains] == [
        ("Lifetime rain", False),
        ("Yearly rain", False),
        ("Monthly rain", False),
        ("Weekly rain", False),
        ("Daily rain", None),
        ("Total precipitation today", None),
        ("Rain", None),
    ]
    # What the gauge says of itself is not for the user to change.
    assert decide(proposal, {}, rains[0], daily=True).sources[0].daily is False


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
        replace(RAIN, original_name="Pluie dernière heure"),
        replace(RAIN, original_name="Regen letzte Stunde"),
        replace(RAIN, translation_key="rain_24h"),
        replace(RAIN, unique_id="gauge_rain_24h"),
        replace(RAIN, original_name="Rain yesterday"),
        replace(RAIN, unit="%"),
    ],
)
def test_what_is_not_a_rain_counter_is_never_offered(entity):
    """But it is said: the user has a gauge, and must know why it is not there."""
    proposal = propose([entity])
    assert (proposal.rain, proposal.to_place) == ((), ())
    assert [(n.entity, n.reason) for n in proposal.not_sent] == [
        (entity, Reason.RAIN_NOT_A_COUNTER)
    ]


def test_the_rate_of_the_right_gauge():
    other_rate = replace(RATE, id="rate2")
    assert [r.rate for r in propose([RAIN, *on("other", RATE)]).rain] == [None]
    alone = [replace(RAIN, device_id=None), replace(RATE, device_id=None)]
    assert [r.rate for r in propose(alone).rain] == [None]
    # Two on one device: no telling which. The user can place one.
    proposal = propose([RAIN, RATE, other_rate])
    assert proposal.rain[0].rate is None
    assert [p.entity for p in proposal.to_place] == [RATE, other_rate]
    decision = decide(proposal, {"rate2": Place.OUTDOOR}, proposal.rain[0], daily=False)
    assert [(s.entity, s.field) for s in decision.sources] == [
        ("rain", "rain"),
        ("rate2", "rain_rate"),
    ]


def test_two_rates_is_a_question():
    far = on("far", RATE)[0]
    proposal = propose([RAIN, RATE, far])
    decision = decide(proposal, {far.id: Place.OUTDOOR}, proposal.rain[0], daily=False)
    assert decision.conflicts == (Conflict("rain_rate", (RATE, far)),)


def test_random_setups_again_and_again():
    """Whatever the answers: no private sensor in a public field, nothing lost, something that
    can be sent, and the same again with the same answers."""
    rng = random.Random(6)
    zone = ZoneInfo("UTC")
    public = {t for p in FIELDS_BY_PLACE.values() if (t := p.get(Place.OUTDOOR)) and "{n}" not in t}
    kinds = (T, H, SOIL, LUX, WIND, GUST, RAIN, RATE, LEAK)
    keys = ("tempc", "tempf", "tempinc", "temp1c", "temp2c", "humidity1", "soilmoisture1")
    everything = [e for d in "abcd" for e in on(d, *kinds)] + [gateway(k) for k in keys]
    everything += [
        replace(e, id=f"a2.{e.id}", device_id="a", original_name=f"Two {e.id}") for e in (T, H)
    ]
    for _ in range(100):
        stored = ()
        for _ in range(3):
            entities = rng.sample(everything, rng.randint(1, len(everything)))
            proposal = propose(entities, stored=stored)
            to_place = [p.entity.id for p in proposal.to_place if rng.random() < 0.8]
            places = {entity: rng.choice(list(Place)) for entity in to_place}
            rain = rng.choice((None, *proposal.rain))
            chosen: dict[str, str] = {}
            while True:
                decision = decide(proposal, places, rain, daily=True, stored=stored, chosen=chosen)
                if not decision.conflicts:
                    break
                chosen |= {c.field: rng.choice(c.entities).id for c in decision.conflicts}
            RecordBuilder(decision.sources, zone=zone)
            for source in decision.sources:
                if source.field in public - {"rain_rate"} and source.entity in places:
                    assert places[source.entity] is Place.OUTDOOR
            done = {s.entity for s in decision.sources} | {e.id for e in decision.left_out}
            assert places.keys() | {s.entity for s in proposal.known} <= done
            stored = decision.sources
            proposal = propose(entities, stored=stored)
            again = decide(proposal, places, rain, daily=True, stored=stored, chosen=chosen)
            assert set(again.sources) == set(stored)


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
    hass.states.async_set(chosen.entity_id, "unavailable", {})
    override = add(
        "sensor", "override", original_device_class="temperature", unit_of_measurement="%"
    )
    registry.async_update_entity(override.entity_id, device_class="humidity")
    add("sensor", "off", disabled_by=er.RegistryEntryDisabler.USER)
    add("switch", "plug")
    add("sensor", "elsewhere", device_id=other.id)
    found = {e.unique_id: e for e in entities_of_devices(hass, [device.id])}
    assert set(found) == {"temp", "leak", "chosen", "override"}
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
    assert found["chosen"].value is None
    assert (found["override"].device_class, found["override"].unit) == ("humidity", "%")
