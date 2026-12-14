"""Glue between the connection and the entities."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo

from .client import RctClient
from .const import DOMAIN, MANUFACTURER
from .device import hardware_revision, model_from_serial
from .protocol import Value

_LOGGER = logging.getLogger(__name__)

type ValueListener = Callable[[Any], None]


class RctHub:
    """Owns the client, dispatches values to the entities that subscribed to them."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.serial: str = entry.unique_id or entry.entry_id
        self.last_values: dict[str, Any] = {}
        # serial numbers of other inverters whose responses showed up in the stream (multi-inverter plants)
        self.foreign_serials: set[str] = set()
        self.plant_role: str | None = None  # "master" or "slave" if the inverter says it is part of a plant
        self._listeners: dict[str, list[ValueListener]] = defaultdict(list)
        self._max_ages: dict[str, list[float]] = defaultdict(list)  # name -> max. age wanted by each subscriber
        self.client = RctClient(
            entry.data[CONF_HOST],
            entry.data[CONF_PORT],
            self._handle_values,
            wanted=lambda: {name: min(ages) for name, ages in self._max_ages.items() if ages},
        )

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.serial)},
            name=self.entry.title,
            manufacturer=MANUFACTURER,
            model=model_from_serial(self.serial),
            hw_version=hardware_revision(self.serial),
            serial_number=self.serial,
        )

    @callback
    def subscribe(self, names: tuple[str, ...], listener: Callable[[str, Any], None], max_age: float) -> CALLBACK_TYPE:
        """Call ``listener(name, value)`` for every new value; keep the objects younger than ``max_age``."""
        bound = [(name, lambda value, name=name: listener(name, value)) for name in names]
        for name, func in bound:
            self._listeners[name].append(func)
            self._max_ages[name].append(max_age)

        @callback
        def unsubscribe() -> None:
            for name, func in bound:
                self._listeners[name].remove(func)
                self._max_ages[name].remove(max_age)

        return unsubscribe

    @callback
    def _handle_values(self, values: list[Value]) -> None:
        for value in values:
            if value.name == "inverter_sn" and self._is_foreign(str(value.value)):
                continue
            self.last_values[value.name] = value.value
            if value.name == "svnversion":
                self._update_firmware(str(value.value))
            elif value.name in ("wifi.sockb_protocol", "net.n_descendants"):
                self._check_plant(value.name, value.value)
            for listener in tuple(self._listeners.get(value.name, ())):
                try:
                    listener(value.value)
                except Exception:
                    # one broken entity must not cost the others their values (or stop the connection)
                    _LOGGER.exception("Error handling %s = %r", value.name, value.value)

    @callback
    def _is_foreign(self, serial: str) -> bool:
        """Note a serial number of another inverter: its responses may get mixed into the values.

        A normal response carries no sender, so the values cannot be told apart. The user gets a repair
        issue (not persistent: it shows up again after a restart only if the other inverter is still there).
        """
        if not self.entry.unique_id or serial == self.serial:
            return False
        if serial not in self.foreign_serials:
            self.foreign_serials.add(serial)
            _LOGGER.warning(
                "Responses of another inverter showed up on the connection to %s; values may be mixed up",
                self.entry.title,
            )
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"foreign_inverter_{self.entry.entry_id}",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="foreign_inverter",
                translation_placeholders={"name": self.entry.title},
            )
        return True

    @callback
    def _check_plant(self, name: str, value: Any) -> None:
        """Raise a repair issue if the inverter is the master or a slave of a plant with several inverters."""
        try:
            number = int(value)
        except TypeError, ValueError:
            return
        if name == "wifi.sockb_protocol":
            role = {1: "master", 2: "slave"}.get(number)
        else:
            role = "master" if number > 0 else None
        if role is None or self.plant_role == role:
            return
        self.plant_role = role
        _LOGGER.warning(
            "%s is the %s of a plant with several inverters; values may be mixed up", self.entry.title, role
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"inverter_plant_{self.entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"inverter_plant_{role}",
            translation_placeholders={"name": self.entry.title},
        )

    @callback
    def _update_firmware(self, version: str) -> None:
        registry = dr.async_get(self.hass)
        device = registry.async_get_device_by_identifier((DOMAIN, self.serial), self.entry.entry_id)
        if device and device.sw_version != version:
            registry.async_update_device(device.id, sw_version=version)
