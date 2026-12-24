"""Adding a station, replacing its key after a refusal (reauth) or by choice (reconfigure)."""

from __future__ import annotations

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartmixin import contract
from custom_components.smartmixin.const import DOMAIN

from .conftest import KEY, LOADS_THE_INTEGRATION, OTHER_KEY, STATION

pytestmark = LOADS_THE_INTEGRATION


def answer(aioclient_mock, status=200, code=None, body=None, headers=None):
    aioclient_mock.clear_requests()
    if code is not None:
        body = {"detail": {"code": code, "message": "server words"}}
    aioclient_mock.get(contract.STATE_URL, status=status, json=body, headers=headers or {})


def sent_keys(aioclient_mock):
    return [call[3]["Authorization"] for call in aioclient_mock.mock_calls]


async def start(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "user")
    assert not result["errors"]
    return result


async def submit(hass, result, key):
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: key})
    await hass.async_block_till_done()
    return result


async def choose(hass, result):
    """The rest of the setup, in its shortest form (test_setup_screens.py has the others)."""
    assert result["step_id"] == "devices"
    owner = MockConfigEntry(domain="mqtt")
    owner.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("mqtt", "garden")}, name="Garden"
    )
    er.async_get(hass).async_get_or_create(
        "sensor",
        "mqtt",
        "garden",
        config_entry=owner,
        device_id=device.id,
        original_device_class="temperature",
        unit_of_measurement="°C",
    )
    for answers in ({"devices": [device.id]}, {"place": "outdoor"}, {}):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], answers)
    await hass.async_block_till_done()
    return result


@pytest.fixture
def entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, title="Garden", unique_id=STATION, data={CONF_API_KEY: KEY}
    )
    entry.add_to_hass(hass)
    return entry


async def test_add_a_station(hass, aioclient_mock, server_state):
    answer(aioclient_mock, body=server_state)
    result = await submit(hass, await start(hass), f" {KEY.upper()} ")
    result = await choose(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SmartMixin"
    # Stored as the server knows it, whatever was typed.
    assert result["data"] == {CONF_API_KEY: KEY}
    assert result["result"].unique_id == STATION
    assert result["result"].state is config_entries.ConfigEntryState.LOADED
    assert set(sent_keys(aioclient_mock)) == {f"Bearer {KEY}"}


@pytest.mark.parametrize("separator", [" ", "\u00a0", "  "])
async def test_the_key_as_the_app_shows_it(hass, aioclient_mock, server_state, separator):
    """The app displays it in groups of four."""
    answer(aioclient_mock, body=server_state)
    typed = separator.join(KEY[i : i + 4] for i in range(0, 24, 4))
    result = await submit(hass, await start(hass), typed)
    assert result["step_id"] == "devices"
    assert sent_keys(aioclient_mock) == [f"Bearer {KEY}"]


async def test_the_key_is_not_shown_while_typing(hass):
    result = await start(hass)
    ((marker, selector),) = result["data_schema"].schema.items()
    assert marker == CONF_API_KEY
    assert selector.config["type"] == "password"


async def test_what_is_not_a_key_is_refused_without_a_request(hass, aioclient_mock):
    result = await submit(hass, await start(hass), "not a key")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_API_KEY: "invalid_key"}
    assert aioclient_mock.mock_calls == []


REFUSALS = [
    (401, "unknown_key", {}, {CONF_API_KEY: "unknown_key"}, {}),
    (403, "protocol_mismatch", {}, {"base": "other_software"}, {}),
    (403, "client_unsupported", {}, {"base": "update_required"}, {}),
    (
        429,
        "too_many_failures",
        {"Retry-After": "600"},
        {"base": "too_many_attempts"},
        {"minutes": "10"},
    ),
    (429, "throttled", {"Retry-After": "61"}, {"base": "too_many_attempts"}, {"minutes": "2"}),
    (503, "push_stations_disabled", {"Retry-After": "3600"}, {"base": "service_paused"}, {}),
    (400, "invalid_payload", {}, {"base": "cannot_connect"}, {"error": "server words"}),
    (403, None, {}, {"base": "cannot_connect"}, {"error": "HTTP 403"}),
    (413, None, {}, {"base": "cannot_connect"}, {"error": "HTTP 413"}),
    (500, None, {}, {"base": "cannot_connect"}, {"error": "HTTP 500"}),
]


@pytest.mark.parametrize(("status", "code", "headers", "errors", "placeholders"), REFUSALS)
async def test_refusals_are_explained_and_can_be_retried(
    hass, aioclient_mock, server_state, status, code, headers, errors, placeholders
):
    answer(aioclient_mock, status, code, headers=headers)
    result = await submit(hass, await start(hass), KEY)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    shown = result["description_placeholders"] or {}
    assert placeholders.items() <= shown.items()
    # The same form accepts the next attempt.
    answer(aioclient_mock, body=server_state)
    result = await submit(hass, result, KEY)
    assert result["step_id"] == "devices"


async def test_no_connection(hass, aioclient_mock):
    aioclient_mock.get(contract.STATE_URL, exc=TimeoutError())
    result = await submit(hass, await start(hass), KEY)
    assert result["errors"] == {"base": "cannot_connect"}
    assert result["description_placeholders"] == {"error": "TimeoutError"}


async def test_a_bad_development_server(hass, aioclient_mock, monkeypatch):
    monkeypatch.setenv("SMARTMIXIN_SERVER_URL", "http://example.test/push")
    result = await submit(hass, await start(hass), KEY)
    assert result["errors"] == {"base": "cannot_connect"}
    assert "SMARTMIXIN_SERVER_URL" in result["description_placeholders"]["error"]
    assert aioclient_mock.mock_calls == []


async def test_a_state_without_its_station_is_not_accepted(hass, aioclient_mock, server_state):
    """Without it, nothing would stop the key of another station later."""
    del server_state["station"]
    answer(aioclient_mock, body=server_state)
    result = await submit(hass, await start(hass), KEY)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_the_same_station_twice(hass, aioclient_mock, server_state, entry):
    answer(aioclient_mock, body=server_state)
    result = await submit(hass, await start(hass), KEY)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_adding_a_known_station_with_its_new_key(hass, aioclient_mock, server_state, entry):
    answer(aioclient_mock, body=server_state)
    result = await submit(hass, await start(hass), OTHER_KEY)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")
    assert entry.data == {CONF_API_KEY: OTHER_KEY}


async def test_adding_a_station_whose_key_was_refused(hass, aioclient_mock, server_state, entry):
    """Instead of answering the request for a new key, the user adds the station again."""
    answer(aioclient_mock, 401, "unknown_key")
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    answer(aioclient_mock, body=server_state)
    result = await submit(hass, await start(hass), OTHER_KEY)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")
    assert entry.state is config_entries.ConfigEntryState.LOADED
    # The request for a new key is gone. One request for the form, one to load.
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert sent_keys(aioclient_mock) == [f"Bearer {OTHER_KEY}"] * 2


async def test_two_stations(hass, aioclient_mock, server_state, entry):
    answer(aioclient_mock, body=server_state | {"station": "psh_9z8y7x6w5v"})
    result = await choose(hass, await submit(hass, await start(hass), OTHER_KEY))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data == {CONF_API_KEY: KEY}


async def test_starting_again(hass, aioclient_mock, server_state):
    """After the page was reloaded, the former forms are still there, out of the user's reach."""
    answer(aioclient_mock, body=server_state)
    left = await submit(hass, await start(hass), KEY)
    second = await submit(hass, await start(hass), KEY)
    assert (await choose(hass, second))["type"] is FlowResultType.CREATE_ENTRY
    # And they cannot make a second entry.
    with pytest.raises(UnknownFlow):
        await choose(hass, left)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.fixture(params=["reauth", "reconfigure"])
def change_key(request, hass, entry):
    """Opens the form that replaces the key of ``entry``."""

    async def open_form():
        if request.param == "reauth":
            result = await entry.start_reauth_flow(hass)
            step = "reauth_confirm"
        else:
            result = await entry.start_reconfigure_flow(hass)
            step = "reconfigure"
        assert (result["type"], result["step_id"]) == (FlowResultType.FORM, step)
        # Which station, when there are several: its name here, and the start of its key, which
        # the app shows.
        shown = result["description_placeholders"]
        assert (shown["name"], shown["key_start"]) == ("Garden", KEY[:4])
        return result

    open_form.reason = f"{request.param}_successful"
    return open_form


async def test_replace_the_key(hass, aioclient_mock, server_state, entry, change_key):
    answer(aioclient_mock, body=server_state)
    result = await submit(hass, await change_key(), OTHER_KEY)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, change_key.reason)
    assert entry.data == {CONF_API_KEY: OTHER_KEY}
    assert entry.unique_id == STATION
    # Reloaded with the new key.
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert sent_keys(aioclient_mock)[-1] == f"Bearer {OTHER_KEY}"


async def test_the_key_of_another_station_is_refused(
    hass, aioclient_mock, server_state, entry, change_key
):
    """It would mix the measures of two stations."""
    answer(aioclient_mock, body=server_state | {"station": "psh_9z8y7x6w5v"})
    result = await submit(hass, await change_key(), OTHER_KEY)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_API_KEY: "other_station"}
    assert result["description_placeholders"]["name"] == "Garden"
    assert entry.data == {CONF_API_KEY: KEY}
    answer(aioclient_mock, body=server_state)
    result = await submit(hass, result, OTHER_KEY)
    assert result["reason"] == change_key.reason


async def test_a_refused_new_key_changes_nothing(hass, aioclient_mock, entry, change_key):
    answer(aioclient_mock, 401, "unknown_key")
    result = await submit(hass, await change_key(), OTHER_KEY)
    assert result["errors"] == {CONF_API_KEY: "unknown_key"}
    assert entry.data == {CONF_API_KEY: KEY}
