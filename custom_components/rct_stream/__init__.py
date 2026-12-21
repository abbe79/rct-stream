"""RCT Power Stream: local push integration for RCT Power inverters."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import CONF_ALLOW_WRITE
from .hub import RctHub, async_delete_issues

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SELECT, Platform.SENSOR]
# only set up with the option "allow write access"
WRITE_PLATFORMS: tuple[Platform, ...] = (Platform.NUMBER, Platform.SELECT)

type RctConfigEntry = ConfigEntry[RctHub]


async def async_setup_entry(hass: HomeAssistant, entry: RctConfigEntry) -> bool:
    """Set up the inverter: entities first, so the connection knows which objects to request."""
    hub = RctHub(hass, entry)
    entry.runtime_data = hub
    if not entry.options.get(CONF_ALLOW_WRITE, False):
        _remove_write_entities(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Cancelled by Home Assistant when the entry is unloaded.
    entry.async_create_background_task(hass, hub.client.run(), f"rct_stream {entry.title}")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: RctConfigEntry) -> bool:
    """Unload a config entry; its repair issues go with it (a reload raises them again if still valid)."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        async_delete_issues(hass, entry)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: RctConfigEntry) -> None:
    """The entry is deleted: no repair issue may point to it any longer (also if it was not loaded)."""
    async_delete_issues(hass, entry)


@callback
def _remove_write_entities(hass: HomeAssistant, entry: RctConfigEntry) -> None:
    """Without write access, the settings entities of an earlier setup go too.

    Otherwise they would stay in the registry as "no longer provided", with nothing left to show or set.
    """
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.domain in WRITE_PLATFORMS:
            registry.async_remove(entity.entity_id)
