"""Battery settings that can be changed (only with the option "allow write access").

All of them are volatile: the inverter keeps a written value in RAM and returns to the value stored in its
flash after a restart. The integration never stores anything in flash (see protocol.WRITABLE_OBJECTS).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberEntityDescription, NumberMode
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RctConfigEntry
from .const import CONF_ALLOW_WRITE, DOMAIN
from .entity import RctEntity
from .protocol import MAX_LOAD_DISCHARGE_POWER

SOC_MIN = "power_mng.soc_min"
SOC_MAX = "power_mng.soc_max"
SOC_CHARGE = "power_mng.soc_charge"
SOC_MIN_ISLAND = "power_mng.soc_min_island"
SOC_TARGET = "power_mng.soc_target_set"


@dataclass(frozen=True, kw_only=True)
class RctNumberEntityDescription(NumberEntityDescription):
    """A setting held in one inverter object; ``scale`` converts the raw value to the shown one."""

    objects: tuple[str, ...]
    scale: float = 1.0
    fast: bool = False
    rare: bool = True  # settings change rarely; a write reads its object back at once
    expires: bool = True
    # (object, side): the new value must stay "below", "above", "at_most" or "at_least" that object's current value
    limits: tuple[tuple[str, str], ...] = ()


def _soc(
    key: str, obj: str, minimum: float, maximum: float, limits: tuple[tuple[str, str], ...] = ()
) -> RctNumberEntityDescription:
    return RctNumberEntityDescription(
        key=key,
        translation_key=key,
        objects=(obj,),
        scale=100,
        native_min_value=minimum,
        native_max_value=maximum,
        native_step=1,
        native_unit_of_measurement=PERCENTAGE,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        limits=limits,
    )


# Every limit between two settings is listed at both of them, so that neither can be moved past the other.
NUMBERS: tuple[RctNumberEntityDescription, ...] = (
    # the battery is not discharged below soc_min (in grid mode); below soc_charge it is charged from the grid
    _soc(
        "battery_soc_min",
        SOC_MIN,
        5,
        95,
        limits=((SOC_MAX, "below"), (SOC_CHARGE, "above"), (SOC_TARGET, "at_most")),
    ),
    _soc(
        "battery_soc_max",
        SOC_MAX,
        50,
        100,
        limits=((SOC_MIN, "above"), (SOC_MIN_ISLAND, "above"), (SOC_TARGET, "at_least")),
    ),
    # in island mode the battery is discharged down to soc_min_island: it must leave room below the maximum
    _soc("battery_soc_min_island", SOC_MIN_ISLAND, 5, 100, limits=((SOC_MAX, "below"),)),
    _soc("battery_maintenance_charge_soc", SOC_CHARGE, 0, 50, limits=((SOC_MIN, "below"),)),
    # the fixed target with the strategy "constant"
    _soc(
        "battery_soc_target_setpoint",
        SOC_TARGET,
        5,
        100,
        limits=((SOC_MIN, "at_least"), (SOC_MAX, "at_most")),
    ),
    RctNumberEntityDescription(
        key="battery_maintenance_charge_power",
        translation_key="battery_maintenance_charge_power",
        objects=("power_mng.soc_charge_power",),
        native_min_value=0,
        native_max_value=10000,
        native_step=50,
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=NumberDeviceClass.POWER,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
    ),
    # "Max. ins Last Batterie Entladeleistung" in the RCT Power app (an object unknown to rctclient, see
    # protocol.EXTRA_OBJECTS). It did not limit the battery power in a load test, so the name promises no limit.
    RctNumberEntityDescription(
        key="battery_max_discharge_power",
        translation_key="battery_max_discharge_power",
        objects=(MAX_LOAD_DISCHARGE_POWER,),
        native_min_value=0,
        native_max_value=10000,
        native_step=100,
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=NumberDeviceClass.POWER,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: RctConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    if not entry.options.get(CONF_ALLOW_WRITE, False):
        return
    hub = entry.runtime_data
    async_add_entities(RctNumber(hub, description) for description in NUMBERS)


class RctNumber(RctEntity, NumberEntity):
    """A volatile setting of the inverter."""

    entity_description: RctNumberEntityDescription

    def handle_value(self, name: str, value: Any) -> bool:
        try:
            new = round(float(value) * self.entity_description.scale, 1)
        except TypeError, ValueError, OverflowError:
            return False
        if new == self._attr_native_value:
            return False
        self._attr_native_value = new
        return True

    async def async_set_native_value(self, value: float) -> None:
        description = self.entity_description
        async with self.hub.write_lock:
            # the settings this one is checked against, read fresh: they may have been changed in the app meanwhile
            current = (
                await self.hub.async_read_fresh(tuple(obj for obj, _ in description.limits))
                if description.limits
                else {}
            )
            for obj, side in description.limits:
                limit = round(float(current[obj]) * self._scale_of(obj), 1)
                if not _within(value, side, limit):
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key=f"write_must_be_{side}",
                        translation_placeholders={"limit": f"{limit:g}"},
                    )
            # also written if it equals the shown value: that one may be minutes old, and changed in the app meanwhile
            await self.hub.async_write(description.objects[0], float(value) / description.scale, self._show)

    def _show(self, raw: float) -> str:
        return f"{raw * self.entity_description.scale:g} {self.entity_description.native_unit_of_measurement}"

    @staticmethod
    def _scale_of(obj: str) -> float:
        return next(d.scale for d in NUMBERS if d.objects[0] == obj)


def _within(value: float, side: str, limit: float) -> bool:
    match side:
        case "below":
            return value < limit
        case "above":
            return value > limit
        case "at_most":
            return value <= limit
        case "at_least":
            return value >= limit
    raise ValueError(f"unknown limit side {side}")
