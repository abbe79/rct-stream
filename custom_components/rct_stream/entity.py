"""Base entity: subscription to inverter objects, availability timeout."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.event import async_track_time_interval

from .const import MAX_AGE, MAX_AGE_FAST, MAX_AGE_RARE, UNAVAILABLE_AFTER
from .hub import RctHub


class RctEntity(Entity):
    """An entity fed by one or more inverter objects.

    The description must provide ``objects`` (tuple of object names), ``fast`` and ``rare`` (bool) and
    ``expires`` (bool).
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_available = False

    def __init__(self, hub: RctHub, description: EntityDescription) -> None:
        self.hub = hub
        self.entity_description = description
        self._attr_unique_id = f"{hub.serial}_{description.key}"
        self._attr_device_info = hub.device_info
        self._last_received = 0.0

    @property
    def max_age(self) -> float:
        """How old the values may get before they are read actively."""
        if self.entity_description.fast:  # type: ignore[attr-defined]
            return MAX_AGE_FAST
        return MAX_AGE_RARE if self.entity_description.rare else MAX_AGE  # type: ignore[attr-defined]

    @property
    def objects(self) -> tuple[str, ...]:
        return self.entity_description.objects  # type: ignore[attr-defined]

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.hub.subscribe(self.objects, self._receive, self.max_age))
        if self.entity_description.expires:  # type: ignore[attr-defined]
            self.async_on_remove(async_track_time_interval(self.hass, self._check_expired, timedelta(seconds=10)))
        # values that arrived before this entity was added (e.g. after enabling it)
        for name in self.objects:
            if name in self.hub.last_values:
                self._receive(name, self.hub.last_values[name])

    @callback
    def _receive(self, name: str, value: Any) -> None:
        self._last_received = time.monotonic()
        became_available = not self._attr_available
        self._attr_available = True
        if self.handle_value(name, value) or became_available:
            self.async_write_ha_state()

    def handle_value(self, name: str, value: Any) -> bool:
        """Process a raw value. Return True if the state must be written now."""
        raise NotImplementedError

    @callback
    def _check_expired(self, _now: Any = None) -> None:
        # rarely read values: unavailable only after several reads went unanswered
        timeout = max(UNAVAILABLE_AFTER, 3 * self.max_age)
        if self._attr_available and time.monotonic() - self._last_received > timeout:
            self._attr_available = False
            self.async_write_ha_state()
