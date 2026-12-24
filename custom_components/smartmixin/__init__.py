"""SmartMixin: upload a weather station's sensors from Home Assistant to SmartMixin."""

from __future__ import annotations

import os

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.loader import async_get_integration

from . import contract
from .api import InvalidServerUrlError, SmartMixinClient
from .const import DOMAIN, SERVER_URL_ENV
from .mapping import follow_twins, sources_of
from .refusals import NEEDS_THE_USER, explain
from .uploader import Uploader

type SmartMixinConfigEntry = ConfigEntry[Uploader]


async def async_create_client(hass: HomeAssistant, key: str) -> SmartMixinClient:
    """A client for this key. Raises InvalidServerUrlError on a bad development server."""
    integration = await async_get_integration(hass, DOMAIN)
    return SmartMixinClient(
        async_get_clientsession(hass),
        key,
        str(integration.version),
        server_url=os.environ.get(SERVER_URL_ENV) or contract.URL,
    )


async def async_setup_entry(hass: HomeAssistant, entry: SmartMixinConfigEntry) -> bool:
    try:
        client = await async_create_client(hass, entry.data[CONF_API_KEY])
    except InvalidServerUrlError as error:
        raise ConfigEntryError(f"{SERVER_URL_ENV}: {error}") from None
    outcome = await client.async_get_state()
    if outcome.state is None:
        refusal = explain(outcome)
        if refusal.text == "unknown_key":
            error_type: type[HomeAssistantError] = ConfigEntryAuthFailed
        elif refusal.text in NEEDS_THE_USER:
            error_type = ConfigEntryError
        else:
            error_type = ConfigEntryNotReady
        raise error_type(
            translation_domain=DOMAIN,
            translation_key=refusal.text,
            translation_placeholders=refusal.placeholders,
        )
    if outcome.state.station not in (None, entry.unique_id):
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="other_station")
    sources = follow_twins(hass, sources_of(entry.options))
    entry.runtime_data = Uploader(hass, entry, client, sources)
    entry.runtime_data.start(outcome.state)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SmartMixinConfigEntry) -> bool:
    return True
