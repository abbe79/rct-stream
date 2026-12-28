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
from .battery import BIT_ADJUST, BIT_BALANCING, BIT_CALIBRATION_HIGH, BIT_CALIBRATION_LOW, BIT_EMPTY, BIT_FULL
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
    mask: int = 0  # status bits: on while any of these bits is set


FAULT = RctBinarySensorEntityDescription(
    key="fault",
    translation_key="fault",
    device_class=BinarySensorDeviceClass.PROBLEM,
    objects=FAULT_OBJECTS,
)


# Bit 0 of prim_sm.island_flag ("grid-separated" in the protocol specification, which explains neither values
# nor bits). On the grid a real inverter shows 2; rctmon documents 1 as island mode, rct-panel uses bit 0 too.
# Not verified in real island operation yet: hence the raw value as attribute.
ISLAND_MODE = RctBinarySensorEntityDescription(
    key="island_mode",
    translation_key="island_mode",
    objects=("prim_sm.island_flag",),
    mask=1,
    entity_registry_enabled_default=False,
)


def _battery_bit(key: str, mask: int) -> RctBinarySensorEntityDescription:
    """A bit of battery.status2, the status the battery management system reports (see battery.py)."""
    return RctBinarySensorEntityDescription(
        key=key,
        translation_key=key,
        objects=("battery.status2",),
        mask=mask,
        entity_registry_enabled_default=False,
    )


BATTERY_BITS: tuple[RctBinarySensorEntityDescription, ...] = (
    # adjusting, charging to full and discharging to empty: the phases of a calibration
    _battery_bit("battery_calibration", BIT_ADJUST | BIT_CALIBRATION_HIGH | BIT_CALIBRATION_LOW),
    _battery_bit("battery_full", BIT_FULL),
    _battery_bit("battery_empty", BIT_EMPTY),
    _battery_bit("battery_balancing", BIT_BALANCING),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: RctConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    hub = entry.runtime_data
    async_add_entities(
        [
            RctFaultBinarySensor(hub, FAULT),
            RctIslandBinarySensor(hub, ISLAND_MODE),
            *(RctBitBinarySensor(hub, description) for description in BATTERY_BITS),
        ]
    )


class RctBitBinarySensor(RctEntity, BinarySensorEntity):
    """On while any bit of the description's mask is set in its status word."""

    entity_description: RctBinarySensorEntityDescription

    def handle_value(self, name: str, value: Any) -> bool:
        try:
            new = bool(int(value) & self.entity_description.mask)
        except TypeError, ValueError, OverflowError:
            return False
        if new == self._attr_is_on:
            return False
        self._attr_is_on = new
        return True


class RctIslandBinarySensor(RctBitBinarySensor):
    """Island mode, with the raw value as attribute: it may tell more than the one bit (see ISLAND_MODE)."""

    def handle_value(self, name: str, value: Any) -> bool:
        changed = super().handle_value(name, value)
        attributes = {"raw_value": value}
        if attributes == getattr(self, "_attr_extra_state_attributes", None):
            return changed
        self._attr_extra_state_attributes = attributes
        return True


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
