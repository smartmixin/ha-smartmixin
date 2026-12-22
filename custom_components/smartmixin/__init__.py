"""SmartMixin: upload a weather station's sensors from Home Assistant to SmartMixin."""

from __future__ import annotations

import os

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.loader import async_get_integration

from . import contract
from .api import ActionKind, InvalidServerUrlError, SmartMixinClient
from .const import DOMAIN, SERVER_URL_ENV

type SmartMixinConfigEntry = ConfigEntry[SmartMixinClient]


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
    if outcome.kind is ActionKind.REAUTH:
        raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="unknown_key")
    if outcome.code == "protocol_mismatch":
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="other_software")
    if outcome.code == "client_unsupported":
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="update_required")
    if outcome.state is None:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": outcome.message or f"HTTP {outcome.status}"},
        )
    if outcome.state.station not in (None, entry.unique_id):
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="other_station")
    entry.runtime_data = client
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SmartMixinConfigEntry) -> bool:
    return True
