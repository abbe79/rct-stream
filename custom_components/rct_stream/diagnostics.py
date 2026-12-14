"""Diagnostics: connection state, parser counters, last values."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import RctConfigEntry

TO_REDACT = {"inverter_sn", "battery.bms_sn", "battery_placeholder[0].bms_sn", "android_description"}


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
        "parser": {
            "frames": stats.frames,
            "values": stats.values,
            "skipped": stats.skipped,
            "last_skip_reason": stats.last_skip_reason,
            "unknown_ids": [f"{oid:#010x}" for oid in sorted(stats.unknown_ids)],
        },
        "last_values": async_redact_data({k: repr(v) for k, v in hub.last_values.items()}, TO_REDACT),
    }
