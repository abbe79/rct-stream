"""Glue between the connection and the entities."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo

from .client import RctClient
from .const import DOMAIN, MANUFACTURER
from .protocol import Value

type ValueListener = Callable[[Any], None]


class RctHub:
    """Owns the client, dispatches values to the entities that subscribed to them."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.serial: str = entry.unique_id or entry.entry_id
        self.last_values: dict[str, Any] = {}
        self._listeners: dict[str, list[ValueListener]] = defaultdict(list)
        self._polled: dict[str, int] = defaultdict(int)  # name -> number of subscriptions wanting polling
        self.client = RctClient(
            entry.data[CONF_HOST],
            entry.data[CONF_PORT],
            self._handle_values,
            periodic=lambda: [name for name, listeners in self._listeners.items() if listeners],
            polled=lambda: [name for name, count in self._polled.items() if count],
        )

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.serial)},
            name=self.entry.title,
            manufacturer=MANUFACTURER,
            serial_number=self.serial,
        )

    @callback
    def subscribe(
        self, names: tuple[str, ...], listener: Callable[[str, Any], None], poll: bool = False
    ) -> CALLBACK_TYPE:
        """Call ``listener(name, value)`` for every new value of the objects. Returns the unsubscribe function."""
        bound = [(name, lambda value, name=name: listener(name, value)) for name in names]
        for name, func in bound:
            self._listeners[name].append(func)
            if poll:
                self._polled[name] += 1

        @callback
        def unsubscribe() -> None:
            for name, func in bound:
                self._listeners[name].remove(func)
                if poll:
                    self._polled[name] -= 1

        return unsubscribe

    @callback
    def _handle_values(self, values: list[Value]) -> None:
        for value in values:
            self.last_values[value.name] = value.value
            if value.name == "svnversion":
                self._update_firmware(str(value.value))
            for listener in tuple(self._listeners.get(value.name, ())):
                listener(value.value)

    @callback
    def _update_firmware(self, version: str) -> None:
        registry = dr.async_get(self.hass)
        device = registry.async_get_device(identifiers={(DOMAIN, self.serial)})
        if device and device.sw_version != version:
            registry.async_update_device(device.id, sw_version=version)
