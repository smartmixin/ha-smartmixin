"""The sources stored in an entry's options."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any, Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM

from ..builder import Source
from . import ecowitt
from .entities import entities_of_devices

CONF_SOURCES: Final = "sources"


def sources_of(options: Mapping[str, Any]) -> list[Source]:
    return [Source(**source) for source in options.get(CONF_SOURCES, ())]


@callback
def follow_twins(hass: HomeAssistant, sources: Iterable[Source]) -> list[Source]:
    """The sources, with the Ecowitt entities that change now: after a change of Home
    Assistant's units, the integration makes new ones, and leaves the former behind."""
    sources = list(sources)
    registry = er.async_get(hass)
    stored = {s.entity: entry for s in sources if (entry := registry.async_get(s.entity))}
    gateways = {
        entry.device_id
        for entry in stored.values()
        if entry.platform == ecowitt.PLATFORM and entry.device_id
    }
    twins: dict[str, str] = {}
    for gateway in gateways:
        entities = [
            e for e in entities_of_devices(hass, [gateway]) if e.platform == ecowitt.PLATFORM
        ]
        live = {
            ecowitt.protocol_name(ecowitt.key_of(e)): e.id
            for e in ecowitt.live(entities, metric=hass.config.units is METRIC_SYSTEM)
        }
        twins |= {e.id: live[ecowitt.protocol_name(ecowitt.key_of(e))] for e in entities}
    return [replace(s, entity=twins.get(s.entity, s.entity)) for s in sources]
