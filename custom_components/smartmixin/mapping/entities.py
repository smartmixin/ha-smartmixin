"""What Home Assistant knows of a device's sensors, for the mapping rules."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

DOMAINS = (Platform.SENSOR, Platform.BINARY_SENSOR)


@dataclass(frozen=True)
class Entity:
    # The registry's id: unlike the entity_id, the user cannot change it.
    id: str
    entity_id: str
    # The integration it comes from, and its name for the sensor.
    platform: str
    unique_id: str
    device_id: str | None
    # As the user sees it, and as its integration named it.
    name: str
    original_name: str | None
    device_class: str | None
    state_class: str | None
    # The unit its state is shown in.
    unit: str | None
    translation_key: str | None
    diagnostic: bool
    value: str | None

    @property
    def domain(self) -> str:
        return self.entity_id.partition(".")[0]


def _entity(hass: HomeAssistant, entry: er.RegistryEntry) -> Entity:
    state = hass.states.get(entry.entity_id)
    unit, value = entry.unit_of_measurement, None
    if state is not None:
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT, unit)
        if state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            value = state.state
    return Entity(
        id=entry.id,
        entity_id=entry.entity_id,
        platform=entry.platform,
        unique_id=str(entry.unique_id),
        device_id=entry.device_id,
        name=entry.name or entry.original_name or entry.entity_id,
        original_name=entry.original_name,
        device_class=entry.device_class or entry.original_device_class,
        state_class=(entry.capabilities or {}).get("state_class"),
        unit=unit,
        translation_key=entry.translation_key,
        diagnostic=entry.entity_category is not None,
        value=value,
    )


@callback
def entities_of_devices(hass: HomeAssistant, device_ids: Iterable[str]) -> list[Entity]:
    """The enabled sensors of these devices, device by device."""
    registry = er.async_get(hass)
    return [
        _entity(hass, entry)
        for device_id in device_ids
        for entry in sorted(
            er.async_entries_for_device(registry, device_id), key=lambda e: e.entity_id
        )
        if entry.domain in DOMAINS
    ]
