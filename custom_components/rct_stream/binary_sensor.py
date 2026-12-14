"""Binary sensors of the inverter."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RctConfigEntry
from .const import FAULT_OBJECTS
from .entity import RctEntity
from .faults import FaultWords
from .hub import RctHub


@dataclass(frozen=True, kw_only=True)
class RctBinarySensorEntityDescription(BinarySensorEntityDescription):
    objects: tuple[str, ...]
    fast: bool = False
    rare: bool = False
    expires: bool = True


FAULT = RctBinarySensorEntityDescription(
    key="fault",
    translation_key="fault",
    device_class=BinarySensorDeviceClass.PROBLEM,
    objects=FAULT_OBJECTS,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: RctConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([RctFaultBinarySensor(entry.runtime_data, FAULT)])


class RctFaultBinarySensor(RctEntity, BinarySensorEntity):
    """On while any fault bit is set, unknown until all fault words have arrived."""

    def __init__(self, hub: RctHub, description: RctBinarySensorEntityDescription) -> None:
        super().__init__(hub, description)
        self._words = FaultWords(FAULT_OBJECTS)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._words.attributes()

    def handle_value(self, name: str, value: Any) -> bool:
        if not self._words.update(name, value):
            return False
        if self._words.active():
            self._attr_is_on = True  # a set bit is a fault, whatever the other words say
        else:
            self._attr_is_on = False if self._words.complete else None
        return True
