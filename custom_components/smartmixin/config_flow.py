"""Adding a station with its upload key, replacing that key, and changing what is sent."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, NamedTuple

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import callback
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from . import async_create_client
from .api import InvalidServerUrlError
from .const import DOMAIN, SERVER_URL_ENV
from .keys import canonicalize_key, key_prefix
from .refusals import REFUSALS, explain
from .setup_screens import SCREEN_ERRORS, SetupScreens

# Each has its text in translations/.
ERRORS: Final = ("invalid_key", "other_station", *REFUSALS, *SCREEN_ERRORS)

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


def _cannot_connect(error: str) -> KeyCheck:
    return KeyCheck(errors={"base": "cannot_connect"}, placeholders={"error": error})


class SmartMixinConfigFlow(SetupScreens, ConfigFlow, domain=DOMAIN):
    """One entry per station; its unique id is the station's, not its key's."""

    VERSION = 1

    _data: dict[str, Any]

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SmartMixinOptionsFlow()

    async def _async_check(self, typed: str, expected_station: str | None = None) -> KeyCheck:
        # The app shows the key in groups of four.
        key = canonicalize_key("".join(typed.split()))
        if key is None:
            return KeyCheck(errors={CONF_API_KEY: "invalid_key"})
        try:
            client = await async_create_client(self.hass, key)
        except InvalidServerUrlError as error:
            return _cannot_connect(f"{SERVER_URL_ENV}: {error}")
        # Reading /state does not tie the key to Home Assistant; the first upload does.
        outcome = await client.async_get_state()
        if outcome.state is None:
            text, placeholders = explain(outcome)
            field = CONF_API_KEY if text == "unknown_key" else "base"
            return KeyCheck(errors={field: text}, placeholders=placeholders)
        station = outcome.state.station
        if station is None:
            return _cannot_connect("no station in the answer")
        if expected_station is not None and station != expected_station:
            return KeyCheck(errors={CONF_API_KEY: "other_station"})
        return KeyCheck(key, station)

    def _show(
        self, step_id: str, check: KeyCheck, entry: ConfigEntry | None = None
    ) -> ConfigFlowResult:
        placeholders = dict(check.placeholders or {})
        if entry is not None:
            # Which station, when there are several: the app shows the start of the key too.
            placeholders["name"] = entry.title
            placeholders["key_start"] = key_prefix(entry.data[CONF_API_KEY])
        return self.async_show_form(
            step_id=step_id,
            data_schema=KEY_SCHEMA,
            errors=check.errors,
            description_placeholders=placeholders or None,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        check = KeyCheck()
        if user_input is not None:
            check = await self._async_check(user_input[CONF_API_KEY])
            if check.station is not None:
                data = {CONF_API_KEY: check.key}
                # Forms left half-way, by a reload of the page, do not stand in the way: Home
                # Assistant drops them when these are done.
                known = await self.async_set_unique_id(check.station, raise_on_progress=False)
                if known is not None:
                    # It takes the new key. Not _abort_if_unique_id_configured: that one does
                    # not reload an entry in error, such as after a refused key.
                    return self.async_update_reload_and_abort(
                        known, data_updates=data, reason="already_configured"
                    )
                self._data = data
                self._begin({})
                return await self.async_step_devices()
        return self._show("user", check)

    async def _async_store(self, options: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(title="SmartMixin", data=self._data, options=options)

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
        return self._show(step_id, check, entry)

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


class SmartMixinOptionsFlow(SetupScreens, OptionsFlowWithReload):
    """What the station sends, again, with the former answers."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._begin(self.config_entry.options)
        return await self.async_step_devices()

    async def _async_store(self, options: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(data=options)
