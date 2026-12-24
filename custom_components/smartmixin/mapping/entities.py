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
from homeassistant.helpers import device_registry as dr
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
def current_devices(hass: HomeAssistant, device_ids: Iterable[str]) -> list[str]:
    """The devices that hold the sensors of these. Home Assistant 2026.8 gave new ids to those
    that several integrations shared: the former id still finds the sensors, but these say the
    new ones. Since 2026.10, a device may also have child devices with sensors of their own."""
    registry, entities = dr.async_get(hass), er.async_get(hass)
    children_of = getattr(dr, "async_entries_for_parent_device", None)
    current: dict[str, None] = {}
    for device_id in device_ids:
        if registry.async_get(device_id) is None:
            continue
        found = er.async_entries_for_device(entities, device_id, include_disabled_entities=True)
        ids = {entry.device_id: None for entry in found if entry.device_id} or {device_id: None}
        for i in ids:
            current[i] = None
            if children_of is not None:
                current |= {child.id: None for child in children_of(registry, i)}
    return list(current)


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
