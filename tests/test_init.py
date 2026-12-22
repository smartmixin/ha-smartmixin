"""Loading and unloading a station."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_API_KEY
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartmixin import contract
from custom_components.smartmixin.api import SmartMixinClient
from custom_components.smartmixin.const import DOMAIN

from .conftest import KEY, LOADS_THE_INTEGRATION, STATION
from .test_manifest import MANIFEST

pytestmark = LOADS_THE_INTEGRATION


@pytest.fixture
def entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=STATION, data={CONF_API_KEY: KEY})
    entry.add_to_hass(hass)
    return entry


async def setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_load_and_unload(hass, aioclient_mock, server_state, entry):
    aioclient_mock.get(contract.STATE_URL, json=server_state)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert isinstance(entry.runtime_data, SmartMixinClient)
    (call,) = aioclient_mock.mock_calls
    assert call[3]["User-Agent"].startswith(f"ha-smartmixin/{MANIFEST['version']} homeassistant/")
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_a_refused_key_asks_for_a_new_one(hass, aioclient_mock, entry):
    aioclient_mock.get(
        contract.STATE_URL, status=401, json={"detail": {"code": "unknown_key", "message": "x"}}
    )
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH


RETRY, ERROR = ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize(
    ("status", "code", "state", "text", "placeholders"),
    [
        (500, None, RETRY, "cannot_connect", {"error": "HTTP 500"}),
        (429, "throttled", RETRY, "too_many_attempts", {"minutes": "1"}),
        (503, "push_stations_disabled", RETRY, "service_paused", None),
        # Retrying cannot help: the user has something to do.
        (403, "protocol_mismatch", ERROR, "other_software", None),
        (403, "client_unsupported", ERROR, "update_required", None),
    ],
)
async def test_other_refusals(hass, aioclient_mock, entry, status, code, state, text, placeholders):
    detail = {"detail": {"code": code, "message": "server words"}} if code else None
    aioclient_mock.get(contract.STATE_URL, status=status, json=detail)
    await setup(hass, entry)
    assert entry.state is state
    assert entry.error_reason_translation_key == text
    assert entry.error_reason_translation_placeholders == placeholders
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_a_key_moved_to_another_station_does_not_load(
    hass, aioclient_mock, server_state, entry
):
    """A restored or edited entry must not upload into another station."""
    aioclient_mock.get(contract.STATE_URL, json=server_state | {"station": "psh_9z8y7x6w5v"})
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == "other_station"


async def test_a_server_that_no_longer_names_the_station_is_fine(
    hass, aioclient_mock, server_state, entry
):
    del server_state["station"]
    aioclient_mock.get(contract.STATE_URL, json=server_state)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED


async def test_development_server(hass, aioclient_mock, server_state, entry, monkeypatch):
    monkeypatch.setenv("SMARTMIXIN_SERVER_URL", "http://127.0.0.1:8000/push")
    aioclient_mock.get("http://127.0.0.1:8000/push/state", json=server_state)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED


async def test_a_development_server_cannot_take_the_key_in_clear(
    hass, aioclient_mock, entry, monkeypatch
):
    monkeypatch.setenv("SMARTMIXIN_SERVER_URL", "http://example.test/push")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert aioclient_mock.mock_calls == []
