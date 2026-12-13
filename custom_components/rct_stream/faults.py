"""Fault bits of the inverter.

The inverter reports faults as a 128 bit field in ``fault[0..3].flt`` (``fault[0]`` holds bits 0-31,
bit 0 of ``fault[0]`` is fault 0). The texts below are our own short descriptions of the fault list
in the RCT Power protocol documentation (v1.14, faults 0-126).
"""

from __future__ import annotations

from collections.abc import Sequence

# Fault index -> short English description.
FAULT_TEXTS: dict[int, str] = {
    0: "Processor trap",
    1: "Real-time clock cannot be configured",
    2: "Real-time clock 1 Hz signal missing",
    3: "Hardware stop: 3.3 V supply",
    4: "Hardware stop: PWM logic",
    5: "Hardware stop: DC link overvoltage",
    6: "DC link (positive) above limit",
    7: "DC link (negative) above limit",
    8: "Overcurrent in choke, phase L1",
    9: "Overcurrent in choke, phase L2",
    10: "Overcurrent in choke, phase L3",
    11: "Buffer capacitor voltage",
    12: "Quartz oscillator fault",
    13: "Grid undervoltage, phase L1",
    14: "Grid undervoltage, phase L2",
    15: "Grid undervoltage, phase L3",
    16: "Battery overcurrent",
    17: "Relay test failed",
    18: "Board overtemperature",
    19: "Processor core overtemperature",
    20: "Heat sink 1 overtemperature",
    21: "Heat sink 2 overtemperature",
    22: "I2C communication with power board failed",
    23: "Power board error",
    24: "PWM output ports defective",
    25: "Insulation resistance too low or implausible",
    26: "DC component of the AC current too high (1 A)",
    27: "DC component of the AC current too high, slow (47 mA)",
    28: "Current measurement channel possibly defective (offset too high)",
    29: "RS485 communication with relay box failed",
    30: "Phase-to-phase overvoltage",
    31: "IGBT L1 high side defective",
    32: "IGBT L1 low side defective",
    33: "IGBT L2 high side defective",
    34: "IGBT L2 low side defective",
    35: "IGBT L3 high side defective",
    36: "IGBT L3 low side defective",
    37: "Long-term overvoltage, phase L1",
    38: "Long-term overvoltage, phase L2",
    39: "Long-term overvoltage, phase L3",
    40: "Overvoltage phase L1, level 1",
    41: "Overvoltage phase L1, level 2",
    42: "Overvoltage phase L2, level 1",
    43: "Overvoltage phase L2, level 2",
    44: "Overvoltage phase L3, level 1",
    45: "Overvoltage phase L3, level 2",
    46: "Overfrequency, level 1",
    47: "Overfrequency, level 2",
    48: "Undervoltage phase L1, level 1",
    49: "Undervoltage phase L1, level 2",
    50: "Undervoltage phase L2, level 1",
    51: "Undervoltage phase L2, level 2",
    52: "Undervoltage phase L3, level 1",
    53: "Undervoltage phase L3, level 2",
    54: "Underfrequency, level 1",
    55: "Underfrequency, level 2",
    56: "Processor exception: NMI",
    57: "Processor exception: hard fault",
    58: "Processor exception: memory management",
    59: "Processor exception: bus fault",
    60: "Processor exception: usage fault",
    61: "Real-time clock power-on reset",
    62: "Real-time clock oscillator stopped",
    63: "Real-time clock supply voltage drop",
    64: "Residual current jump above 30 mA (DC + AC)",
    65: "Residual current jump above 60 mA (DC)",
    66: "Residual current jump above 150 mA (AC)",
    67: "Residual current above 300 mA",
    68: "5 V supply out of range",
    69: "-9 V supply out of range",
    70: "9 V supply out of range",
    71: "3.3 V supply out of range",
    72: "Residual current sensor calibration failed",
    73: "I2C failure",
    74: "Residual current sensor frequency generator failed",
    75: "Heat sink temperature too high",
    76: "DC link voltage above limit",
    77: "PV string A voltage above limit",
    78: "PV string B voltage above limit",
    79: "Grid connection conditions: voltage too low, phase L1",
    80: "Grid connection conditions: voltage too high, phase L1",
    81: "Grid connection conditions: frequency too low, phase L1",
    82: "Grid connection conditions: frequency too high, phase L1",
    83: "Grid connection conditions: voltage too low, phase L2",
    84: "Grid connection conditions: voltage too high, phase L2",
    85: "Battery current sensor defective",
    86: "Battery booster damaged",
    87: "Grid connection conditions: voltage too low, phase L3",
    88: "Grid connection conditions: voltage too high, phase L3",
    89: "Phase failure (voltage surge or offset on AC terminals)",
    90: "Inverter disconnected from the household grid",
    91: "9 V measurements of DSP and PIC differ too much",
    92: "1.5 V supply error",
    93: "2.5 V supply error",
    94: "1.5 V measurements differ",
    95: "2.5 V measurements differ",
    96: "Battery voltage out of the expected range",
    97: "Main PIC software does not start",
    98: "PIC bootloader active unexpectedly",
    99: "Phase angle error (not 120°)",
    100: "Battery overvoltage",
    101: "Choke current unstable",
    102: "Internal and external grid voltage measurements differ, phase L1",
    103: "Internal and external grid voltage measurements differ, phase L2",
    104: "Internal and external grid voltage measurements differ, phase L3",
    105: "External emergency stop active",
    106: "Battery empty, no energy left for standby",
    107: "CAN communication with battery timed out",
    108: "Timing problem",
    109: "Battery IGBT heat sink overtemperature",
    110: "Battery heat sink temperature too high",
    111: "Relay box internal error",
    112: "Relay box PE switch-off error",
    113: "Relay box PE switch-on error",
    114: "Battery internal error (BMS)",
    115: "Parameters changed",
    116: "Island mode failed three times",
    117: "Phase-to-phase undervoltage",
    118: "System reset detected",
    119: "Update detected",
    120: "Fault ride-through: overvoltage",
    121: "Fault ride-through: undervoltage",
    122: "IGBT L1 freewheeling diode defective",
    123: "IGBT L2 freewheeling diode defective",
    124: "IGBT L3 freewheeling diode defective",
    125: "Single-phase mode active but not allowed for this device",
    126: "Island detected",
}


def fault_text(index: int) -> str:
    return FAULT_TEXTS.get(index, f"Unknown fault {index}")


def active_faults(words: Sequence[int]) -> list[tuple[int, str]]:
    """Active faults as (index, text), lowest index first."""
    return [
        (word_index * 32 + bit, fault_text(word_index * 32 + bit))
        for word_index, word in enumerate(words)
        for bit in range(32)
        if int(word) >> bit & 1
    ]


class FaultWords:
    """The fault words received so far. Faults are only known once every word has arrived:
    until then a fault in a missing word would go unnoticed, so "no fault" must not be claimed."""

    def __init__(self, names: Sequence[str]) -> None:
        self._words: dict[str, int | None] = dict.fromkeys(names)

    def update(self, name: str, value: int) -> bool:
        """Store a word, return whether anything changed."""
        value = int(value)
        if self._words.get(name) == value:
            return False
        self._words[name] = value
        return True

    @property
    def complete(self) -> bool:
        return None not in self._words.values()

    def active(self) -> list[tuple[int, str]]:
        """Active faults as (index, text); missing words count as no fault."""
        return active_faults([word or 0 for word in self._words.values()])

    def attributes(self) -> dict[str, list[str]]:
        return {"faults": [f"{index}: {text}" for index, text in self.active()]}
