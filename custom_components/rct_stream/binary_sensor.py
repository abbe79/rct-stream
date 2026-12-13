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
from .faults import active_faults


@dataclass(frozen=True, kw_only=True)
class RctBinarySensorEntityDescription(BinarySensorEntityDescription):
    objects: tuple[str, ...]
    fast: bool = False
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
    """On while any fault bit is set."""

    def __init__(self, hub, description) -> None:
        super().__init__(hub, description)
        self._bits = dict.fromkeys(FAULT_OBJECTS, 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"faults": [f"{index}: {text}" for index, text in active_faults(list(self._bits.values()))]}

    def handle_value(self, name: str, value: Any) -> bool:
        value = int(value)
        if self._bits[name] == value and self._attr_is_on is not None:
            return False
        self._bits[name] = value
        self._attr_is_on = any(self._bits.values())
        return True
