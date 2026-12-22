"""Adding a station with its upload key, and replacing that key."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Final, NamedTuple

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from . import async_create_client
from .api import ActionKind, Outcome
from .const import DOMAIN
from .keys import canonicalize_key

# Each has its text in translations/.
ERRORS: Final = (
    "invalid_key",
    "unknown_key",
    "other_station",
    "other_software",
    "update_required",
    "too_many_attempts",
    "service_paused",
    "cannot_connect",
)

KEY_SCHEMA: Final = vol.Schema(
    {
        vol.Required(CONF_API_KEY): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
        )
    }
)


class KeyCheck(NamedTuple):
    """``station`` is set if, and only if, the key is good."""

    key: str = ""
    station: str | None = None
    errors: dict[str, str] | None = None
    placeholders: dict[str, str] | None = None


def _refused(outcome: Outcome) -> KeyCheck:
    if outcome.kind is ActionKind.REAUTH:
        return KeyCheck(errors={CONF_API_KEY: "unknown_key"})
    if outcome.code == "protocol_mismatch":
        return KeyCheck(errors={"base": "other_software"})
    if outcome.code == "client_unsupported":
        return KeyCheck(errors={"base": "update_required"})
    if outcome.code == "push_stations_disabled":
        return KeyCheck(errors={"base": "service_paused"})
    if outcome.kind is ActionKind.PAUSE:
        return KeyCheck(
            errors={"base": "too_many_attempts"},
            placeholders={"minutes": str(math.ceil(outcome.wait / 60))},
        )
    error = outcome.message or f"HTTP {outcome.status}"
    return KeyCheck(errors={"base": "cannot_connect"}, placeholders={"error": error})


class SmartMixinConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry per station; its unique id is the station's, not its key's."""

    VERSION = 1

    async def _async_check(self, typed: str, expected_station: str | None = None) -> KeyCheck:
        key = canonicalize_key(typed)
        if key is None:
            return KeyCheck(errors={CONF_API_KEY: "invalid_key"})
        client = await async_create_client(self.hass, key)
        # Reading /state does not tie the key to Home Assistant; the first upload does.
        outcome = await client.async_get_state()
        if outcome.state is None:
            return _refused(outcome)
        station = outcome.state.station
        if station is None:
            return _refused(outcome)
        if expected_station is not None and station != expected_station:
            return KeyCheck(errors={CONF_API_KEY: "other_station"})
        return KeyCheck(key, station)

    def _show(self, step_id: str, check: KeyCheck) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=KEY_SCHEMA,
            errors=check.errors,
            description_placeholders=check.placeholders,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        check = KeyCheck()
        if user_input is not None:
            check = await self._async_check(user_input[CONF_API_KEY])
            if check.station is not None:
                data = {CONF_API_KEY: check.key}
                await self.async_set_unique_id(check.station)
                # A station already there takes the new key.
                self._abort_if_unique_id_configured(updates=data)
                return self.async_create_entry(title="SmartMixin", data=data)
        return self._show("user", check)

    async def _async_replace_key(
        self, step_id: str, entry: ConfigEntry, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        check = KeyCheck()
        if user_input is not None:
            check = await self._async_check(user_input[CONF_API_KEY], entry.unique_id)
            if check.station is not None:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_KEY: check.key}
                )
        return self._show(step_id, check)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._async_replace_key("reauth_confirm", self._get_reauth_entry(), user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._async_replace_key(
            "reconfigure", self._get_reconfigure_entry(), user_input
        )
