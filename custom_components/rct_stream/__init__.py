"""RCT Power Stream: local push integration for RCT Power inverters."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .hub import RctHub

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]

type RctConfigEntry = ConfigEntry[RctHub]


async def async_setup_entry(hass: HomeAssistant, entry: RctConfigEntry) -> bool:
    """Set up the inverter: entities first, so the connection knows which objects to request."""
    hub = RctHub(hass, entry)
    entry.runtime_data = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Cancelled by Home Assistant when the entry is unloaded.
    entry.async_create_background_task(hass, hub.client.run(), f"rct_stream {entry.title}")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: RctConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
