"""The forms that choose what to send: the same when a station is added and in its options.

Devices, then the place of each one (or of each of its sensors), the rain gauge, the sensors that
compete for one field, and a summary that says what will be public. The answers are stored with
the sources they give, and shown again the next time.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryBaseFlow, ConfigFlowResult
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import (
    BooleanSelector,
    DeviceSelector,
    DeviceSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util.unit_system import METRIC_SYSTEM

from .const import CONF_PAST_READINGS, DOMAIN
from .mapping import (
    CONF_SOURCES,
    Decision,
    Entity,
    Kind,
    Place,
    Placeable,
    Proposal,
    Rain,
    current_devices,
    decide,
    entities_of_devices,
    propose,
    sources_of,
)
from .mapping.generic import DEVICE_CLASSES, FIELDS_BY_PLACE

# In the options of an entry.
CONF_DEVICES: Final = "devices"
CONF_PLACES: Final = "places"
CONF_CHOSEN: Final = "chosen"
CONF_NO_RAIN: Final = "no_rain"

NOT_SENT: Final = "not_sent"
EACH: Final = "each"
MIDNIGHT: Final = "midnight"
OTHER: Final = "other"

SCREEN_ERRORS: Final = ("no_device", "no_sensor", "nothing_chosen")

# ``(group, key)`` to a text of ``selector`` in translations/.
type Texts = Callable[[str, str], str]

# Brands that SmartMixin reads by itself, from the user's account there.
_ALREADY_READ: Final = {
    "ambient_station": "Ambient Weather",
    "ecowitt": "Ecowitt",
    "netatmo": "Netatmo",
    "weatherflow": "WeatherFlow Tempest",
    "weatherflow_cloud": "WeatherFlow Tempest",
    "weatherlink": "Davis WeatherLink",
}

_CHANNEL: Final = re.compile(r"(temp_humidity|probe|soil|leaf|pm25|leak)_(\d+)(.*)")
_PRIVATE: Final = re.compile(r"(?:indoor|temp_humidity|probe|soil|leaf|pm25|leak|aqi_combo)_.*")


def is_public(field: str) -> bool:
    """Whether SmartMixin shows it to others than the station's owner."""
    return not _PRIVATE.fullmatch(field)


def field_label_key(field: str) -> tuple[str, int | None]:
    """The key of the field's name in translations/, and its channel."""
    if match := _CHANNEL.fullmatch(field):
        return match.group(1) + match.group(3), int(match.group(2))
    return field, None


def _name(field: str, text: Texts) -> str:
    key, channel = field_label_key(field)
    return text("field", key).replace("{n}", str(channel))


def _places_of(sensors: Iterable[Placeable]) -> list[Place]:
    """Where at least one of them has something to send."""
    kinds = {sensor.kind for sensor in sensors}
    return [place for place in Place if any(place in FIELDS_BY_PLACE[kind] for kind in kinds)]


def _choice(options: Iterable[str | SelectOptionDict], texts: str) -> SelectSelector:
    """A choice among options named in translations/ under ``selector.<texts>``, or by their
    own label."""
    named = [
        SelectOptionDict(value=option, label=option) if isinstance(option, str) else option
        for option in options
    ]
    return SelectSelector(
        SelectSelectorConfig(options=named, translation_key=texts, mode=SelectSelectorMode.DROPDOWN)
    )


def _asked(name: str, first: str | None) -> vol.Required:
    """A field to answer. With nothing to show first, it has to be said: else Home Assistant's
    page shows the first option, and one click would make a bedroom public."""
    if first is None:
        return vol.Required(name, description={"suggested_value": ""})
    return vol.Required(name, default=first)


class SetupScreens(ConfigEntryBaseFlow):
    """The steps, for both flows. ``_begin`` first; ``_async_store`` gets the new options."""

    _former: Mapping[str, Any]
    _proposal: Proposal
    _devices: list[str]
    _names: dict[str, str]
    _labels: dict[str, str]
    _to_ask: list[str]
    _answers: dict[str, str]
    _chosen: dict[str, str]
    _rain: Rain | None
    _no_rain: bool
    _daily: bool | None

    def _begin(self, former: Mapping[str, Any]) -> None:
        self._former = former
        self._devices = current_devices(self.hass, former.get(CONF_DEVICES, ()))

    async def _async_store(self, options: dict[str, Any]) -> ConfigFlowResult:
        raise NotImplementedError

    # Devices

    def _show_devices(self, errors: dict[str, str] | None = None) -> ConfigFlowResult:
        selector = DeviceSelector(
            DeviceSelectorConfig(
                multiple=True,
                entity=[
                    {"domain": "sensor", "device_class": list(DEVICE_CLASSES)},
                    {"domain": "binary_sensor", "device_class": ["moisture"]},
                ],
            )
        )
        return self.async_show_form(
            step_id="devices",
            data_schema=vol.Schema(
                {vol.Required("devices", default=list(self._devices)): selector}
            ),
            errors=errors,
            last_step=False,
        )

    async def async_step_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self._show_devices()
        self._devices = current_devices(self.hass, user_input["devices"])
        if not self._devices:
            return self._show_devices({"devices": "no_device"})
        registry = dr.async_get(self.hass)
        found = [device for d in self._devices if (device := registry.async_get(d))]
        self._names = {device.id: device.name_by_user or device.name or "" for device in found}
        self._proposal = propose(
            entities_of_devices(self.hass, self._names),
            metric=self.hass.config.units is METRIC_SYSTEM,
            device_names=self._names,
            stored=sources_of(self._former),
        )
        proposal = self._proposal
        self._labels = self._label(proposal.entities.values())
        if not (proposal.known or proposal.rain or proposal.to_place):
            return self._show_devices({"devices": "no_sensor"})
        self._answers, self._chosen = {}, {}
        self._rain, self._no_rain, self._daily = None, False, None
        self._to_ask = [d for d in self._names if self._sensors_of(d)]
        if self._new_brands():
            return await self.async_step_already_linked()
        return await self._async_next_device()

    def _new_brands(self) -> str:
        former = current_devices(self.hass, self._former.get(CONF_DEVICES, ()))
        return ", ".join(
            sorted(
                {
                    _ALREADY_READ[entity.platform]
                    for entity in self._proposal.entities.values()
                    if entity.platform in _ALREADY_READ and entity.device_id not in former
                }
            )
        )

    async def async_step_already_linked(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="already_linked",
                data_schema=vol.Schema({}),
                description_placeholders={"brands": self._new_brands()},
                last_step=False,
            )
        return await self._async_next_device()

    # Places

    def _sensors_of(self, device_id: str) -> list[Placeable]:
        return [p for p in self._proposal.to_place if p.entity.device_id == device_id]

    def _first_answer(self, item: Placeable, offered: Iterable[Place]) -> str | None:
        """The former answer, a deliberate absence included, else a guess."""
        former = self._former.get(CONF_PLACES, {}).get(item.entity.id)
        if former != NOT_SENT and former not in offered:
            former = None
        return self._answers.get(item.entity.id) or former or item.stored or item.guess

    async def _async_next_device(self) -> ConfigFlowResult:
        if not self._to_ask:
            return await self._async_after_places()
        sensors = self._sensors_of(self._to_ask[0])
        pressures = [p for p in sensors if p.kind is Kind.PRESSURE]
        others = [p for p in sensors if p.kind is not Kind.PRESSURE]
        offered = _places_of(others)
        same_place = len({self._first_answer(p, offered) for p in others}) < 2
        several = max(Counter(p.kind for p in others).values(), default=0) > 1
        if same_place and not several and len(pressures) < 2:
            return await self.async_step_device()
        return await self.async_step_sensors()

    async def async_step_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """One answer for all the sensors of a device, but the pressure."""
        device_id = self._to_ask[0]
        sensors = self._sensors_of(device_id)
        pressures = [p for p in sensors if p.kind is Kind.PRESSURE]
        others = [p for p in sensors if p.kind is not Kind.PRESSURE]
        if user_input is not None:
            self._answers |= {p.entity.id: user_input["pressure"] for p in pressures}
            if user_input.get("place") == EACH:
                return await self.async_step_sensors()
            self._answers |= {p.entity.id: user_input["place"] for p in others}
            self._to_ask.pop(0)
            return await self._async_next_device()
        schema: dict[vol.Marker, SelectSelector] = {}
        if others:
            places = _places_of(others)
            choices = [*places, NOT_SENT, *([EACH] if len(others) > 1 else [])]
            schema[_asked("place", self._first_answer(others[0], places))] = _choice(
                choices, "place"
            )
        if pressures:
            places = _places_of(pressures)
            first = self._first_answer(pressures[0], places)
            schema[_asked("pressure", first)] = _choice([*places, NOT_SENT], "place")
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(schema),
            description_placeholders=self._about(device_id, sensors),
            last_step=False,
        )

    async def async_step_sensors(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """One answer for each sensor of a device. The fields are named after the sensors: Home
        Assistant shows the name of a field that has no translation."""
        device_id = self._to_ask[0]
        sensors = self._sensors_of(device_id)
        labels = self._labels
        if user_input is not None:
            self._answers |= {p.entity.id: user_input[labels[p.entity.id]] for p in sensors}
            self._to_ask.pop(0)
            return await self._async_next_device()
        return self.async_show_form(
            step_id="sensors",
            data_schema=vol.Schema(
                {
                    _asked(labels[p.entity.id], self._first_answer(p, _places_of([p]))): _choice(
                        [*_places_of([p]), NOT_SENT], "place"
                    )
                    for p in sensors
                }
            ),
            description_placeholders=self._about(device_id, sensors),
            last_step=False,
        )

    def _about(self, device_id: str, sensors: Iterable[Placeable]) -> dict[str, str]:
        return {
            "device": self._names[device_id],
            "sensors": "\n".join(f"- {self._labels[p.entity.id]}" for p in sensors),
        }

    def _label(self, entities: Iterable[Entity]) -> dict[str, str]:
        """By entity id, its name and its value, all different. Made once: the answers come back
        under these names, which may have changed in Home Assistant meanwhile."""
        labels: dict[str, str] = {}
        for entity in entities:
            state = self.hass.states.get(entity.entity_id)
            label = state.name if state else entity.name
            if entity.value is not None:
                label += f" ({' '.join(filter(None, (entity.value, entity.unit)))})"
            if label in labels.values():
                label += f" {entity.entity_id}"
            labels[entity.id] = label
        return labels

    # Rain

    async def _async_after_places(self) -> ConfigFlowResult:
        gauges = self._proposal.rain
        if not gauges:
            return await self._async_after_rain()
        if len(gauges) == 1 and self._proposal.rain_is_sure and not self._former:
            self._rain = gauges[0]
            return await self._async_after_rain()
        return await self.async_step_rain()

    async def async_step_rain(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        gauges = {gauge.counter.id: gauge for gauge in self._proposal.rain}
        if user_input is not None:
            self._rain = gauges.get(user_input["gauge"])
            self._no_rain = self._rain is None
            if self._rain is not None and self._rain.daily is None:
                return await self.async_step_rain_reset()
            return await self._async_after_rain()
        first = None
        if self._proposal.stored_rain is not None:
            first = self._proposal.stored_rain.counter.id
        elif self._former.get(CONF_NO_RAIN):
            first = NOT_SENT
        elif self._proposal.rain_is_sure:
            first = self._proposal.rain[0].counter.id
        options = [SelectOptionDict(value=i, label=self._labels[i]) for i in gauges]
        return self.async_show_form(
            step_id="rain",
            data_schema=vol.Schema(
                {_asked("gauge", first): _choice([*options, NOT_SENT], "gauge")}
            ),
            last_step=False,
        )

    async def async_step_rain_reset(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._rain is not None
        if user_input is not None:
            self._daily = user_input["reset"] == MIDNIGHT
            return await self._async_after_rain()
        first, former = None, self._proposal.stored_rain
        if former is not None and former.counter == self._rain.counter:
            first = MIDNIGHT if former.daily else OTHER
        return self.async_show_form(
            step_id="rain_reset",
            data_schema=vol.Schema(
                {_asked("reset", first): _choice([MIDNIGHT, OTHER], "rain_reset")}
            ),
            description_placeholders={"gauge": self._labels[self._rain.counter.id]},
            last_step=False,
        )

    # Conflicts, and the end

    def _decide(self) -> Decision:
        places = {i: Place(place) for i, place in self._answers.items() if place != NOT_SENT}
        return decide(
            self._proposal,
            places,
            self._rain,
            daily=self._daily,
            chosen=self._chosen,
            stored=sources_of(self._former),
        )

    async def _async_after_rain(self) -> ConfigFlowResult:
        decision = self._decide()
        if decision.conflicts:
            return await self.async_step_conflict()
        if not decision.sources:
            return self._show_devices({"base": "nothing_chosen"})
        return await self.async_step_summary()

    async def async_step_conflict(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        conflict = self._decide().conflicts[0]
        if user_input is not None:
            self._chosen[conflict.field] = user_input["sensor"]
            return await self._async_after_rain()
        sensors = [entity.id for entity in conflict.entities]
        former = self._former.get(CONF_CHOSEN, {}).get(conflict.field)
        options = [SelectOptionDict(value=i, label=self._labels[i]) for i in sensors]
        text = await self._async_texts()
        return self.async_show_form(
            step_id="conflict",
            data_schema=vol.Schema(
                {
                    _asked("sensor", former if former in sensors else None): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    ),
                }
            ),
            description_placeholders={"measure": _name(conflict.field, text)},
            last_step=False,
        )

    async def async_step_summary(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        decision = self._decide()
        if user_input is None:
            return self.async_show_form(
                step_id="summary",
                data_schema=vol.Schema(
                    {
                        # A station of the first version was not asked.
                        vol.Required(
                            CONF_PAST_READINGS,
                            default=self._former.get(CONF_PAST_READINGS, not self._former),
                        ): BooleanSelector()
                    }
                ),
                description_placeholders={"content": await self._async_describe(decision)},
                last_step=True,
            )
        return await self._async_store(
            {
                CONF_DEVICES: self._devices,
                CONF_PLACES: self._answers,
                CONF_CHOSEN: self._chosen,
                CONF_NO_RAIN: self._no_rain,
                CONF_PAST_READINGS: user_input[CONF_PAST_READINGS],
                CONF_SOURCES: [
                    {"entity": s.entity, "field": s.field, "daily": s.daily}
                    for s in decision.sources
                ],
            }
        )

    async def _async_texts(self) -> Texts:
        """The texts of ``selector``, in Home Assistant's language."""
        translations = await async_get_translations(
            self.hass, self.hass.config.language, "selector", {DOMAIN}
        )

        def text(group: str, key: str) -> str:
            return translations.get(f"component.{DOMAIN}.selector.{group}.options.{key}", key)

        return text

    def _refused(self, decision: Decision) -> dict[str, str]:
        """The sensors that the user's answers leave out, with the reason."""
        refused = {i: "refused" for i, place in self._answers.items() if place == NOT_SENT}
        sent = {source.entity for source in decision.sources}
        for gauge in self._proposal.rain:
            for entity in (gauge.counter, gauge.rate):
                if entity is not None and entity.id not in sent:
                    refused[entity.id] = "refused" if self._no_rain else "other_gauge"
        return refused

    async def _async_describe(self, decision: Decision) -> str:
        """What is sent, public then private, and what is not."""
        text, labels = await self._async_texts(), self._labels
        parts: dict[str, list[str]] = {"public": [], "private": [], NOT_SENT: []}
        for source in decision.sources:
            group = "public" if is_public(source.field) else "private"
            parts[group].append(f"{_name(source.field, text)}: {labels[source.entity]}")
        contested = {
            item.entity.id: FIELDS_BY_PLACE[item.kind].get(self._answers.get(item.entity.id, ""))
            for item in self._proposal.to_place
        } | {source.entity: source.field for source in self._proposal.known}
        reasons: dict[str, str] = {
            entity.id: "other_sensor" if contested.get(entity.id) in self._chosen else "left_out"
            for entity in decision.left_out
        }
        reasons |= {item.entity.id: item.reason for item in self._proposal.not_sent}
        for entity_id, reason in (self._refused(decision) | reasons).items():
            parts[NOT_SENT].append(f"{labels[entity_id]}: {text('reason', reason)}")
        return "\n\n".join(
            f"**{text('summary', group)}**\n" + "\n".join(f"- {line}" for line in lines)
            for group, lines in parts.items()
            if lines
        )
