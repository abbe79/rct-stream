"""The battery state of charge strategy, changeable with the option "allow write access" (volatile, see number.py)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RctConfigEntry
from .const import CONF_ALLOW_WRITE, DOMAIN
from .entity import RctEntity
from .sensor import SOC_STRATEGIES

# "external" hands the battery power to power_mng.battery_power_extern, which this integration does not
# write: a value left behind there would keep (dis)charging the battery. It is shown, but cannot be chosen.
NOT_SELECTABLE: frozenset[str] = frozenset({"external"})


@dataclass(frozen=True, kw_only=True)
class RctSelectEntityDescription(SelectEntityDescription):
    objects: tuple[str, ...]
    fast: bool = False
    rare: bool = True
    expires: bool = True


SOC_STRATEGY = RctSelectEntityDescription(
    key="battery_soc_strategy",
    translation_key="battery_soc_strategy",
    objects=("power_mng.soc_strategy",),
    options=sorted(SOC_STRATEGIES.values()),
    entity_category=EntityCategory.CONFIG,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: RctConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    if not entry.options.get(CONF_ALLOW_WRITE, False):
        return
    async_add_entities([RctSocStrategySelect(entry.runtime_data, SOC_STRATEGY)])


class RctSocStrategySelect(RctEntity, SelectEntity):
    """How the inverter picks the state of charge target."""

    entity_description: RctSelectEntityDescription

    def handle_value(self, name: str, value: Any) -> bool:
        try:
            new = SOC_STRATEGIES.get(int(value))
        except TypeError, ValueError, OverflowError:
            return False
        if new == self._attr_current_option:
            return False
        self._attr_current_option = new
        return True

    async def async_select_option(self, option: str) -> None:
        if option in NOT_SELECTABLE:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="write_strategy_not_selectable",
                translation_placeholders={"option": option},
            )
        # also written if it equals the shown option: that one may be minutes old, and changed in the app meanwhile
        value = next(number for number, name in SOC_STRATEGIES.items() if name == option)
        async with self.hub.write_lock:
            await self.hub.async_write(
                self.entity_description.objects[0], value, lambda raw: SOC_STRATEGIES.get(raw, str(raw))
            )
