"""Device details derived from inverter data (serial number layout, operating states)."""

from __future__ import annotations

# Serial number layout (RCT Power protocol documentation, "Serial Number"):
#   position 1: country code, 2: device code, 3-4: family, 5: revision, 6-7: model series,
#   8: supplier, 9-14 (or 9-12): running number. Example: 0065B40...
FAMILIES: dict[str, str] = {
    "33": "sunways NT (850 V)",
    "44": "sunways NT (900 V)",
    "55": "sunways AT",
    "77": "sunways PT",
    "64": "Power Storage AC",
    "65": "Power Storage DC",
    "66": "Power Inverter",
    "80": "Power Battery Master",
    "81": "Power Battery Stack",
    "90": "Power Sensor",
    "91": "Power Switch Board",
}

SERIES: dict[str, str] = {
    "01": "NT2500",
    "02": "NT3700",
    "03": "NT4200",
    "04": "NT5000",
    "06": "NT10000",
    "07": "NT11000",
    "08": "NT12000",
    "09": "NT3000",
    "13": "AT2700",
    "14": "AT3000",
    "15": "AT3600",
    "16": "AT4500",
    "17": "AT5000",
    "19": "Power Battery Stack 1.9",
    "24": "Power Inverter 4.0",
    "25": "Power Inverter 5.0",
    "26": "Power Inverter 6.0",
    "34": "Power Storage AC 4.0",
    "35": "Power Storage AC 5.0",
    "36": "Power Storage AC 6.0",
    "40": "Power Storage DC 10.0",
    "44": "Power Storage DC 4.0",
    "45": "Power Storage DC 5.0",
    "46": "Power Storage DC 6.0",
    "48": "Power Storage DC 8.0",
    "49": "Power Storage DC 9.0",
    "50": "Power Sensor 50",
    "51": "Power Sensor 100",
    "71": "Power Battery Master 71",
}


def model_from_serial(serial: str) -> str | None:
    """Model name, e.g. "Power Storage DC 10.0", or None if the serial number does not tell."""
    if len(serial) < 7 or not serial[:7].isalnum():
        return None
    family, series = serial[2:4], serial[5:7]
    if series in SERIES:
        return SERIES[series]
    return FAMILIES.get(family)


def hardware_revision(serial: str) -> str | None:
    """Revision letter (position 5), e.g. "B"."""
    return serial[4] if len(serial) >= 5 and serial[4].isalpha() else None


# prim_sm.state -> option of the operating state sensor (documentation, "Table of inverter states")
OPERATING_STATES: dict[int, str] = {
    0: "standby",
    1: "initialization",
    2: "standby",
    3: "efficiency",
    4: "insulation_check",
    5: "island_check",
    6: "power_check",
    7: "symmetry",
    8: "relay_test",
    9: "grid_passive",
    10: "prepare_battery_passive",
    11: "battery_passive",
    12: "hardware_check",
    13: "feed_in",
}
