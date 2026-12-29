"""Sensor descriptions: translations and conversions, without Home Assistant running."""

import json
import re
from pathlib import Path

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory

from custom_components.rct_stream.binary_sensor import BATTERY_BITS, FAULT, ISLAND_MODE
from custom_components.rct_stream.number import NUMBERS
from custom_components.rct_stream.select import SOC_STRATEGY
from custom_components.rct_stream.sensor import FAULTS_SENSOR, LAST_EVENT, SENSORS

COMPONENT = Path(__file__).parent.parent / "custom_components" / "rct_stream"
BY_KEY = {description.key: description for description in SENSORS}


@pytest.mark.parametrize("file", ["strings.json", "translations/en.json", "translations/de.json"])
def test_every_sensor_has_a_name(file: str) -> None:
    names = json.loads((COMPONENT / file).read_text())["entity"]["sensor"]
    missing = {d.translation_key for d in (*SENSORS, FAULTS_SENSOR, LAST_EVENT)} - names.keys()
    assert not missing


@pytest.mark.parametrize("file", ["strings.json", "translations/en.json", "translations/de.json"])
def test_every_binary_sensor_has_a_name(file: str) -> None:
    names = json.loads((COMPONENT / file).read_text())["entity"]["binary_sensor"]
    assert not {d.translation_key for d in (FAULT, ISLAND_MODE, *BATTERY_BITS)} - names.keys()


def test_battery_bits_are_disabled_by_default() -> None:
    assert BATTERY_BITS
    assert not any(d.entity_registry_enabled_default for d in BATTERY_BITS)
    assert all(d.mask for d in BATTERY_BITS)


def test_status_words_with_flags() -> None:
    assert BY_KEY["battery_status"].status_flags
    assert BY_KEY["battery_status_extra"].status_flags
    assert BY_KEY["battery_status_bits"].status_flags


def test_state_of_charge_is_a_battery() -> None:
    # the energy dashboard offers only sensors with device class battery as state of charge
    soc = BY_KEY["battery_soc"]
    assert soc.device_class == SensorDeviceClass.BATTERY
    assert soc.state_class == SensorStateClass.MEASUREMENT
    assert soc.native_unit_of_measurement == PERCENTAGE


def test_keys_are_unique() -> None:
    assert len(BY_KEY) == len(SENSORS)


@pytest.mark.parametrize(
    ("key", "raw", "expected"),
    [
        ("battery_soc_target", 0.9700000286102295, 97),
        ("battery_soc_min", 0.20000000298023224, 20),
        ("battery_efficiency", 0.9253159165382385, 92.5),
        ("power_reduction", 1.0, 100),
        ("grid_power_l1", 1159.0169677734375, 1160),
        ("grid_energy_export_today", -0.013204783201217651, 0),
        ("battery_cell_voltage_min", 3.3273000717163086, 3.3273),
        ("battery_capacity_measured", 18.901891708374023, 18.9),
        ("insulation_resistance", 802444.75, 802),
        ("battery_module_cycles_6", 75, 75),
        # values read from a real inverter during a calibration
        ("battery_calibration_soc_threshold", 0.7991200089454651, 79.9),
        ("battery_calibration_days_in_advance", 3, 3),
        ("battery_calibration_charge_power", 1000.0, 1000),
        ("battery_maintenance_charge_soc", 0.05000000074505806, 5),
        ("battery_maintenance_charge_power", 100.0, 100),
        ("battery_soc_target_high", 0.9700000286102295, 97),
        ("battery_soc_target_setpoint", 0.5, 50),
        ("battery_soc_min_island", 0.07000000029802322, 7),
        ("battery_status_bits", 8, 8),
        ("battery_status_extra", 65544, 65544),
        ("battery_soc_strategy", 4, "internal"),
        ("battery_soc_strategy", 9, None),
    ],
)
def test_conversion(key: str, raw: float, expected: float) -> None:
    assert BY_KEY[key].convert(raw) == expected


def test_new_extras_are_disabled_by_default() -> None:
    extras = [d for d in SENSORS if d.key.startswith(("grid_power_l", "battery_module_", "battery_cell_"))]
    assert len(extras) == 21
    assert not any(d.entity_registry_enabled_default for d in extras)


def test_measurements_show_all_their_digits() -> None:
    cell = BY_KEY["battery_cell_voltage_max"]
    assert cell.suggested_display_precision == 4
    assert BY_KEY["battery_voltage"].suggested_display_precision == 1
    assert BY_KEY["grid_frequency"].suggested_display_precision == 2


def test_calibration_and_charge_settings_are_disabled_diagnostics() -> None:
    keys = [
        "battery_soc_target_low",
        "battery_soc_target_high",
        "battery_soc_target_setpoint",
        "battery_soc_min_island",
        "battery_maintenance_charge_soc",
        "battery_maintenance_charge_power",
        "battery_soc_strategy",
        "battery_calibration_days_in_advance",
        "battery_calibration_soc_threshold",
        "battery_calibration_charge_power",
        "battery_calibration_discharge_power",
        "battery_status_bits",
        "battery_status",
        "battery_status_extra",
    ]
    for key in keys:
        description = BY_KEY[key]
        assert not description.entity_registry_enabled_default, key
        assert description.entity_category == EntityCategory.DIAGNOSTIC, key
    # settings change rarely; the status words show the phases of a calibration and are read more often
    assert BY_KEY["battery_calibration_charge_power"].rare
    assert BY_KEY["battery_soc_target_high"].rare
    assert not BY_KEY["battery_status_bits"].rare


@pytest.mark.parametrize("file", ["strings.json", "translations/en.json", "translations/de.json"])
def test_soc_strategy_states_are_translated(file: str) -> None:
    names = json.loads((COMPONENT / file).read_text())["entity"]["sensor"]
    assert set(names["battery_soc_strategy"]["state"]) == set(BY_KEY["battery_soc_strategy"].options)


ALL_DESCRIPTIONS = {
    "sensor": (*SENSORS, FAULTS_SENSOR, LAST_EVENT),
    "binary_sensor": (FAULT, ISLAND_MODE, *BATTERY_BITS),
    "number": NUMBERS,
    "select": (SOC_STRATEGY,),
}


def test_icons() -> None:
    icons = json.loads((COMPONENT / "icons.json").read_text())["entity"]
    for platform, descriptions in ALL_DESCRIPTIONS.items():
        keys = {d.translation_key for d in descriptions}
        assert not icons[platform].keys() - keys, "icon without entity"
        # without a device class Home Assistant falls back to the same generic icon for everything
        assert not {d.translation_key for d in descriptions if d.device_class is None} - icons[platform].keys()
        for icon in icons[platform].values():
            for name in (icon["default"], *icon.get("state", {}).values()):
                assert re.fullmatch(r"mdi:[a-z0-9-]+", name)


@pytest.mark.parametrize("file", ["strings.json", "translations/en.json", "translations/de.json"])
def test_names_are_short_and_unique(file: str) -> None:
    for platform, entities in json.loads((COMPONENT / file).read_text())["entity"].items():
        names = [entity["name"].format(index=1) for entity in entities.values()]
        assert len(set(names)) == len(names), platform
        # longer names are cut off in a dashboard card
        assert not [name for name in names if len(name) > 40], platform


@pytest.mark.parametrize("file", ["strings.json", "translations/en.json", "translations/de.json"])
def test_status_words_translate_zero(file: str) -> None:
    names = json.loads((COMPONENT / file).read_text())["entity"]["sensor"]
    for description in SENSORS:
        if description.status_flags:
            assert names[description.translation_key]["state"].keys() == {"0"}
