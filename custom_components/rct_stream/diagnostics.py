"""Diagnostics: connection state, parser counters, last values."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.core import HomeAssistant

from . import RctConfigEntry

REDACTED = "**REDACTED**"
# Serial numbers (inverter, BMS, battery modules), the device name, all network settings (IP addresses, SSID,
# Wi-Fi password, servers) and the logs (the event log holds old and new values of changed settings). Any client
# may read them, so they can show up in the stream.
_REDACT = re.compile(r"(^|\.)(\w*_sn)(\[\d+\])?$|^android_description$|^wifi\.|^net\.|^logger\.")


def redact_values(values: dict[str, Any]) -> dict[str, str]:
    """The last values as text, private ones replaced."""
    return {name: REDACTED if _REDACT.search(name) else repr(value) for name, value in sorted(values.items())}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: RctConfigEntry) -> dict[str, Any]:
    hub = entry.runtime_data
    client = hub.client
    stats = client.parser.stats
    return {
        "connected": client.connected,
        "connections": client.connections,
        "requests_sent": client.requests_sent,
        # objects requested without an answer since (the inverter may not know them)
        "unanswered": dict(sorted(client.unanswered.items())),
        # serial numbers of other inverters seen in the stream (only how many, they are redacted)
        "foreign_inverters": len(hub.foreign_serials),
        # "master" or "slave" if the inverter is part of a plant with several inverters
        "plant_role": hub.plant_role,
        "parser": {
            "frames": stats.frames,
            "values": stats.values,
            "skipped": stats.skipped,
            "last_skip_reason": stats.last_skip_reason,
            "plant_responses": stats.plant_responses,
            "unknown_ids": [f"{oid:#010x}" for oid in sorted(stats.unknown_ids)],
        },
        "last_values": redact_values(hub.last_values),
    }
