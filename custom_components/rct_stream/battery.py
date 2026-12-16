"""Bits of the battery status words."""

from __future__ import annotations

# Bits of battery.status (set by the inverter), battery.status2 (reported by the battery management system)
# and battery.bat_status. The protocol specification does not describe them; the names follow the RCT
# module of openWB and match what the words show during a calibration (bit 3 while charging to full, bit 8
# once full, bit 10 while discharging to empty).
# Bit 16 is set during the slow first part of a calibration ("Laden (justieren)" in the RCT app) and has
# no name there, so it shows up as "bit_16". These names are not official RCT names.
BATTERY_STATUS_FLAGS: dict[int, str] = {
    0: "disconnected",
    1: "relay_test",
    2: "ready",
    3: "calibration_high",
    4: "standby",
    5: "shut_down",
    6: "precharge",
    7: "startup",
    8: "full",
    9: "empty",
    10: "calibration_low",
    11: "balancing",
    12: "error",
    13: "update",
}

BIT_CALIBRATION_HIGH = 1 << 3
BIT_ADJUST = 1 << 16  # slow first part of a calibration, observed only, not in the table above
BIT_FULL = 1 << 8
BIT_EMPTY = 1 << 9
BIT_CALIBRATION_LOW = 1 << 10
BIT_BALANCING = 1 << 11


def battery_status_flags(value: int) -> list[str]:
    """Names of the bits set in a status word, unknown bits as ``bit_<n>``."""
    value &= 0xFFFFFFFF  # a negative int32 sets bit 31
    return [BATTERY_STATUS_FLAGS.get(bit, f"bit_{bit}") for bit in range(32) if value >> bit & 1]
