"""Home Assistant states into the units the server expects."""

from __future__ import annotations

import pytest
from homeassistant.const import (
    CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    LIGHT_LUX,
    UnitOfIrradiance,
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfVolumetricFlux,
)

from custom_components.smartmixin import contract
from custom_components.smartmixin.convert import UnusableStateError, accepts_unit, convert


@pytest.mark.parametrize(
    ("field", "state", "unit", "expected"),
    [
        ("temperature", "4.2", "°C", 4.2),
        ("temperature", "39.56", "°F", 4.2),
        ("temperature", "277.35", "K", 4.2),
        ("temperature", "-40", "°F", -40),
        ("humidity", "91", "%", 91),
        ("pressure_sea_level", "1016.4", "hPa", 1016.4),
        ("pressure_sea_level", "1016.4", "mbar", 1016.4),
        ("pressure_sea_level", "101.64", "kPa", 1016.4),
        ("pressure_sea_level", "101640", "Pa", 1016.4),
        ("pressure_sea_level", "30.0143", "inHg", 1016.4008),
        ("pressure_station", "747.66", "mmHg", 996.7982),
        ("wind_speed", "3.4", "m/s", 3.4),
        ("wind_speed", "12.24", "km/h", 3.4),
        ("wind_speed", "10", "mph", 4.4704),
        ("wind_gust", "10", "kn", 5.1444),
        ("wind_gust", "10", "ft/s", 3.048),
        ("wind_dir", "225", "°", 225),
        ("solar_radiation", "812.4", "W/m²", 812.4),
        ("solar_radiation", "100", "BTU/(h⋅ft²)", 315.4591),
        ("illuminance", "1234.6", "lx", 1235),
        ("uv", "3.1", "UV index", 3.1),
        ("uv", "3.1", None, 3.1),
        ("uv", "3.1", "Index", 3.1),  # Ambient Weather
        ("rain", "2.54", "mm", 2.54),
        ("rain", "0.1", "in", 2.54),
        ("rain", "0.254", "cm", 2.54),
        ("rain_rate", "2.54", "mm/h", 2.54),
        ("rain_rate", "0.1", "in/h", 2.54),
        ("rain_rate", "24", "mm/d", 1),
        ("lightning_strike_count", "3", None, 3),
        ("lightning_strike_count", "3", "strikes", 3),
        ("lightning_last_distance", "12", "km", 12),
        ("lightning_last_distance", "10", "mi", 16.0934),
        ("pm2_5", "8.5", "µg/m³", 8.5),  # micro sign
        ("pm2_5", "8.5", "μg/m³", 8.5),  # Greek mu, which Home Assistant uses
        ("pm2_5", "0.0085", "mg/m³", 8.5),
        ("indoor_co2", "812", "ppm", 812),
        ("indoor_co2", "812000", "ppb", 812),
        ("soil_1_moisture_cb", "35", "cbar", 35),
        ("soil_1_moisture_cb", "35", "kPa", 35),
        ("soil_1_moisture_cb", "5.07632", "psi", 35.0),  # what a US Home Assistant shows
        ("leak_1", "on", None, 1),
        ("leak_1", "off", None, 0),
        ("leak_1", "1", None, 1),
        ("lightning_last_time", "2026-12-22T12:00:00+00:00", None, 1797940800),
        ("lightning_last_time", "2026-12-22T13:00:00+01:00", None, 1797940800),
        ("lightning_last_time", "1797940800", None, 1797940800),
    ],
)
def test_values(field, state, unit, expected):
    value = convert(field, state, unit)
    assert value == pytest.approx(expected, abs=5e-5)
    assert isinstance(value, int) or not contract.FIELDS[field].integer


@pytest.mark.parametrize("state", ["unavailable", "unknown", "", " ", "n/a", "nan", "inf", "1,5"])
@pytest.mark.parametrize("field", ["temperature", "rain", "lightning_last_time", "leak_1"])
def test_no_value(field, state):
    with pytest.raises(UnusableStateError) as error:
        convert(field, state, contract.FIELDS[field].unit)
    assert not error.value.wrong_unit


@pytest.mark.parametrize(
    ("field", "unit"),
    [
        ("temperature", None),
        ("temperature", "%"),
        ("humidity", "g/m³"),
        ("humidity", None),
        ("pressure_sea_level", "m"),
        ("wind_speed", "mm/h"),  # the same converter in Home Assistant, not the same quantity
        ("rain_rate", "m/s"),
        ("rain", "mm/h"),
        ("rain", "km"),
        ("lightning_last_distance", "mm"),
        ("wind_dir", None),
        ("solar_radiation", "lx"),
        ("illuminance", "W/m²"),
        ("uv", "W/m²"),
        ("lightning_strike_count", "km"),
        ("pm2_5", "ppm"),
        ("indoor_co2", "µg/m³"),
        ("lightning_last_time", "s"),
        ("leak_1", "%"),
    ],
)
def test_wrong_unit(field, unit):
    """Never sent as if it were the right one."""
    assert not accepts_unit(field, unit)
    with pytest.raises(UnusableStateError) as error:
        convert(field, "1", unit)
    assert error.value.wrong_unit


def test_a_time_without_a_zone_is_not_guessed():
    with pytest.raises(UnusableStateError):
        convert("lightning_last_time", "2026-12-22T12:00:00", None)


def test_every_field_takes_the_servers_own_unit():
    ours = {"lux": "lx", "index": None, "count": None, "0/1": None, "epoch_s": None, "cb": "cbar"}
    for name, spec in contract.FIELDS.items():
        assert accepts_unit(name, ours.get(spec.unit, spec.unit)), name


@pytest.mark.parametrize(
    ("field", "units"),
    [
        ("temperature", UnitOfTemperature),
        ("rain", UnitOfPrecipitationDepth),
        ("rain_rate", UnitOfVolumetricFlux),
        ("solar_radiation", UnitOfIrradiance),
        ("illuminance", [LIGHT_LUX]),
        ("pm2_5", [CONCENTRATION_MICROGRAMS_PER_CUBIC_METER]),
        ("pressure_sea_level", UnitOfPressure),
        ("soil_1_moisture_cb", UnitOfPressure),
        ("wind_speed", [u for u in UnitOfSpeed if "/h" not in u or u == "km/h"]),
    ],
)
def test_every_unit_a_user_can_choose(field, units):
    """The user can change the unit an entity shows; that must not stop the uploads."""
    units = [u for u in units if field != "wind_speed" or u not in ("in/s", "mm/s")]
    assert units
    for unit in units:
        assert accepts_unit(field, str(unit)), unit


@pytest.mark.parametrize("speed", [3.5, 7.5, 11.5])
def test_wind_speeds_survive_the_servers_rounding(speed):
    """It stores whole km/h: 3.4999 instead of 3.5 would lose one."""
    assert convert("wind_speed", str(speed), "km/h") * 3.6 >= speed


def test_a_value_too_large_once_converted():
    """Infinity is not JSON: it would block its whole batch for ever."""
    with pytest.raises(UnusableStateError):
        convert("rain", "1e308", "in")


@pytest.mark.parametrize(("field", "state"), [("uv", "on"), ("uv", "2026-12-22T12:00:00+00:00")])
def test_states_of_other_kinds_are_not_numbers(field, state):
    with pytest.raises(UnusableStateError):
        convert(field, state, None)


def test_no_negative_zero():
    assert str(convert("temperature", "-0.00001", "°C")) == "0.0"
