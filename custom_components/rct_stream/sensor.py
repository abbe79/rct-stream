"""Sensors of the inverter."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.util import dt as dt_util

from . import RctConfigEntry
from .battery import battery_status_flags
from .const import FAULT_OBJECTS, STEP_BACK_CONFIRMATIONS, THROTTLE_INTERVAL
from .device import OPERATING_STATES
from .entity import RctEntity
from .faults import FaultWords, fault_text
from .hub import RctHub
from .protocol import CALIBRATION_DISCHARGE_POWER, EVENT_LOG, PARAMETER_CHANGED


def to_tens(value: float) -> int:
    """W and Wh are rounded to 10, which hides noise and saves database rows."""
    return int(round(value / 10) * 10)


def to_percent(value: float) -> int:
    return round(value * 100)


def to_percent_1(value: float) -> float:
    return round(value * 100, 1)


def to_datetime(value: int) -> datetime | None:
    """A Unix timestamp in real UTC (as the RCT app shows it; unlike the inverter clock flash_rtc.time_stamp)."""
    return datetime.fromtimestamp(value, UTC) if value else None


def rounded(digits: int) -> Callable[[float], float]:
    return lambda value: round(value, digits)


@dataclass(frozen=True, kw_only=True)
class RctSensorEntityDescription(SensorEntityDescription):
    """Describes one sensor fed by one inverter object."""

    objects: tuple[str, ...]
    convert: Callable[[Any], Any] = lambda value: value
    fast: bool = False  # keep at most MAX_AGE_FAST old instead of MAX_AGE (see client.RctClient)
    rare: bool = False  # keep at most MAX_AGE_RARE old: values that change over days or months
    throttle: bool = False  # write at most every THROTTLE_INTERVAL seconds
    expires: bool = True  # unavailable after UNAVAILABLE_AFTER without value
    monotonic: bool = False  # drop 0 and unconfirmed steps back (lifetime energy counters, see const)
    module_cells: bool = False  # cells of a battery module: every cell as attribute (see RctModuleCellsSensor)
    status_flags: bool = False  # battery status word: names of the set bits as attribute (see battery.py)


def _power(key: str, obj: str, *, enabled: bool = False, fast: bool = False) -> RctSensorEntityDescription:
    return RctSensorEntityDescription(
        key=key,
        translation_key=key,
        objects=(obj,),
        convert=to_tens,
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=enabled,
        fast=fast,
        throttle=True,
    )


def _energy(key: str, obj: str, *, enabled: bool = False, lifetime: bool = True) -> RctSensorEntityDescription:
    return RctSensorEntityDescription(
        key=key,
        translation_key=key,
        objects=(obj,),
        # some counters are negative (grid feed-in)
        convert=lambda value: to_tens(abs(value)),
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=enabled,
        expires=False,
        monotonic=lifetime,
    )


def _percent(
    key: str, obj: str, *, digits: int = 0, diagnostic: bool = False, rare: bool = False
) -> RctSensorEntityDescription:
    """A ratio 0..1 shown in %."""
    return RctSensorEntityDescription(
        key=key,
        translation_key=key,
        objects=(obj,),
        convert=to_percent if digits == 0 else lambda value: round(value * 100, digits),
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=digits,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
        entity_registry_enabled_default=False,
        rare=rare,
    )


def _setting_power(key: str, obj: str) -> RctSensorEntityDescription:
    """A power setting of the inverter, read rarely."""
    return RctSensorEntityDescription(
        key=key,
        translation_key=key,
        rare=True,
        objects=(obj,),
        convert=to_tens,
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    )


def _status_word(key: str, obj: str) -> RctSensorEntityDescription:
    """A raw status word of the battery, with the names of its set bits as attribute."""
    return RctSensorEntityDescription(
        key=key,
        translation_key=key,
        objects=(obj,),
        convert=int,
        status_flags=True,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    )


# power_mng.soc_strategy, "SOC target selection" in the protocol specification
SOC_STRATEGIES: dict[int, str] = {
    0: "current_soc",
    1: "constant",
    2: "external",
    3: "battery_voltage",
    4: "internal",
    5: "schedule",
}


def _measurement(
    key: str, obj: str, unit: str, device_class: SensorDeviceClass | None, digits: int
) -> RctSensorEntityDescription:
    return RctSensorEntityDescription(
        key=key,
        translation_key=key,
        objects=(obj,),
        convert=rounded(digits),
        native_unit_of_measurement=unit,
        device_class=device_class,
        state_class=SensorStateClass.MEASUREMENT,
        # without it the frontend may round the value further, e.g. cell voltages to 0.01 V
        suggested_display_precision=digits,
        entity_registry_enabled_default=False,
    )


SENSORS: tuple[RctSensorEntityDescription, ...] = (
    # --- enabled by default ---
    RctSensorEntityDescription(
        key="battery_soc",
        translation_key="battery_soc",
        objects=("battery.soc",),
        convert=to_percent_1,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        # device_class battery: the energy dashboard only offers such sensors as state of charge
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    # discharging positive, charging negative (as the inverter reports it)
    _power("battery_power", "g_sync.p_acc_lp", enabled=True, fast=True),
    _power("pv_power_a", "dc_conv.dc_conv_struct[0].p_dc_lp", enabled=True, fast=True),
    _power("pv_power_b", "dc_conv.dc_conv_struct[1].p_dc_lp", enabled=True, fast=True),
    _power("house_power", "g_sync.p_ac_load_sum_lp", enabled=True, fast=True),
    _energy("pv_energy_a", "energy.e_dc_total[0]", enabled=True),
    _energy("pv_energy_b", "energy.e_dc_total[1]", enabled=True),
    _energy("battery_energy_charged", "battery.stored_energy", enabled=True),
    _energy("battery_energy_discharged", "battery.used_energy", enabled=True),
    _energy("house_energy", "energy.e_load_total", enabled=True),
    RctSensorEntityDescription(
        key="battery_temperature",
        translation_key="battery_temperature",
        objects=("battery.temperature",),
        convert=rounded(1),
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    RctSensorEntityDescription(
        key="battery_soh",
        translation_key="battery_soh",
        rare=True,
        objects=("battery.soh",),
        convert=to_percent,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    RctSensorEntityDescription(
        key="battery_cycles",
        translation_key="battery_cycles",
        rare=True,
        objects=("battery.cycles",),
        convert=int,
        state_class=SensorStateClass.TOTAL_INCREASING,
        monotonic=True,  # a 0 or a glitch back would be counted as a reset by the statistics
        expires=False,
    ),
    RctSensorEntityDescription(
        key="operating_state",
        translation_key="operating_state",
        objects=("prim_sm.state",),
        convert=lambda value: OPERATING_STATES.get(int(value)),
        device_class=SensorDeviceClass.ENUM,
        options=sorted(set(OPERATING_STATES.values())),
    ),
    RctSensorEntityDescription(
        key="battery_next_calibration",
        translation_key="battery_next_calibration",
        rare=True,
        objects=("power_mng.bat_next_calib_date",),
        convert=to_datetime,
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
    # --- disabled by default ---
    RctSensorEntityDescription(
        key="battery_calibration_interval",
        translation_key="battery_calibration_interval",
        rare=True,
        objects=("power_mng.bat_calib_reqularity",),
        convert=int,
        native_unit_of_measurement=UnitOfTime.DAYS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    _power("grid_power", "g_sync.p_ac_grid_sum_lp"),
    _power("inverter_power", "g_sync.p_ac_sum_lp"),
    _power("house_power_l1", "g_sync.p_ac_load[0]"),
    _power("house_power_l2", "g_sync.p_ac_load[1]"),
    _power("house_power_l3", "g_sync.p_ac_load[2]"),
    _energy("inverter_energy", "energy.e_ac_total"),
    _energy("grid_energy_import", "energy.e_grid_load_total"),
    _energy("grid_energy_export", "energy.e_grid_feed_total"),
    _energy("pv_energy_a_today", "energy.e_dc_day[0]", lifetime=False),
    _energy("pv_energy_b_today", "energy.e_dc_day[1]", lifetime=False),
    _energy("house_energy_today", "energy.e_load_day", lifetime=False),
    _energy("inverter_energy_today", "energy.e_ac_day", lifetime=False),
    _energy("grid_energy_import_today", "energy.e_grid_load_day", lifetime=False),
    _energy("grid_energy_export_today", "energy.e_grid_feed_day", lifetime=False),
    # grid power per phase from the external current sensors
    _power("grid_power_l1", "g_sync.p_ac_sc[0]"),
    _power("grid_power_l2", "g_sync.p_ac_sc[1]"),
    _power("grid_power_l3", "g_sync.p_ac_sc[2]"),
    # set by an energy manager such as evcc (volatile, see README)
    _power("battery_power_external", "power_mng.battery_power_extern"),
    _percent("power_reduction", "buf_v_control.power_reduction"),
    _percent("battery_soc_target", "battery.soc_target"),
    _percent("battery_soc_min", "power_mng.soc_min", diagnostic=True),
    _percent("battery_soc_max", "power_mng.soc_max", diagnostic=True),
    # lower and upper target of the battery management; battery_soc_target is the one in use
    _percent("battery_soc_target_low", "battery.soc_target_low", diagnostic=True, rare=True),
    _percent("battery_soc_target_high", "battery.soc_target_high", diagnostic=True, rare=True),
    # "Force SOC target" in the specification; it shows a value (e.g. 50 %) also when nothing is forced
    _percent("battery_soc_target_setpoint", "power_mng.soc_target_set", diagnostic=True, rare=True),
    _percent("battery_soc_min_island", "power_mng.soc_min_island", diagnostic=True, rare=True),
    # below this state of charge the inverter charges the battery from the grid with the power below
    _percent("battery_maintenance_charge_soc", "power_mng.soc_charge", diagnostic=True, rare=True),
    _setting_power("battery_maintenance_charge_power", "power_mng.soc_charge_power"),
    RctSensorEntityDescription(
        key="battery_soc_strategy",
        translation_key="battery_soc_strategy",
        rare=True,
        objects=("power_mng.soc_strategy",),
        convert=lambda value: SOC_STRATEGIES.get(int(value)),
        device_class=SensorDeviceClass.ENUM,
        options=sorted(SOC_STRATEGIES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    RctSensorEntityDescription(
        key="battery_calibration_days_in_advance",
        translation_key="battery_calibration_days_in_advance",
        rare=True,
        objects=("power_mng.bat_calib_days_in_advance",),
        convert=int,
        native_unit_of_measurement=UnitOfTime.DAYS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    # within the days in advance a calibration starts early once the battery reaches this state of charge
    _percent(
        "battery_calibration_soc_threshold",
        "bat_mng_struct.bat_calib_soc_threshold",
        digits=1,
        diagnostic=True,
        rare=True,
    ),
    _setting_power("battery_calibration_charge_power", "power_mng.calib_charge_power"),
    _setting_power("battery_calibration_discharge_power", CALIBRATION_DISCHARGE_POWER),
    # raw status words: they show the phases of a calibration ("charging (adjust)", "charging (calibrate)")
    # openWB lists bat_status as a connection state (0 to 3), but during a calibration it showed the same
    # bits as battery.status2 (8 while charging to full, 1024 while discharging to empty)
    _status_word("battery_status_bits", "battery.bat_status"),
    _status_word("battery_status", "battery.status"),
    _status_word("battery_status_extra", "battery.status2"),
    _percent("battery_efficiency", "battery.efficiency", digits=1, diagnostic=True, rare=True),
    _measurement("battery_voltage", "battery.voltage", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE, 1),
    _measurement("battery_current", "battery.current", UnitOfElectricCurrent.AMPERE, SensorDeviceClass.CURRENT, 2),
    _measurement(
        "battery_max_charge_current",
        "battery.maximum_charge_current",
        UnitOfElectricCurrent.AMPERE,
        SensorDeviceClass.CURRENT,
        1,
    ),
    _measurement(
        "battery_max_discharge_current",
        "battery.maximum_discharge_current",
        UnitOfElectricCurrent.AMPERE,
        SensorDeviceClass.CURRENT,
        1,
    ),
    _measurement(
        "pv_voltage_a", "dc_conv.dc_conv_struct[0].u_sg_lp", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE, 1
    ),
    _measurement(
        "pv_voltage_b", "dc_conv.dc_conv_struct[1].u_sg_lp", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE, 1
    ),
    _measurement("grid_voltage_l1", "g_sync.u_l_rms[0]", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE, 1),
    _measurement("grid_voltage_l2", "g_sync.u_l_rms[1]", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE, 1),
    _measurement("grid_voltage_l3", "g_sync.u_l_rms[2]", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE, 1),
    _measurement("grid_frequency", "grid_pll[0].f", UnitOfFrequency.HERTZ, SensorDeviceClass.FREQUENCY, 2),
    _measurement("heat_sink_temperature", "db.temp1", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE, 1),
    _measurement(
        "battery_actuator_temperature", "db.temp2", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE, 1
    ),
    _measurement(
        "battery_cell_voltage_min",
        "battery.min_cell_voltage",
        UnitOfElectricPotential.VOLT,
        SensorDeviceClass.VOLTAGE,
        4,  # the BMS reports 0.1 mV steps
    ),
    _measurement(
        "battery_cell_voltage_max",
        "battery.max_cell_voltage",
        UnitOfElectricPotential.VOLT,
        SensorDeviceClass.VOLTAGE,
        4,  # the BMS reports 0.1 mV steps
    ),
    _measurement(
        "battery_cell_temperature_min",
        "battery.min_cell_temperature",
        UnitOfTemperature.CELSIUS,
        SensorDeviceClass.TEMPERATURE,
        1,
    ),
    _measurement(
        "battery_cell_temperature_max",
        "battery.max_cell_temperature",
        UnitOfTemperature.CELSIUS,
        SensorDeviceClass.TEMPERATURE,
        1,
    ),
    RctSensorEntityDescription(
        key="battery_capacity_measured",
        translation_key="battery_capacity_measured",
        rare=True,
        objects=("power_mng.amp_hours_measured",),
        convert=rounded(1),
        native_unit_of_measurement="Ah",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    RctSensorEntityDescription(
        key="insulation_resistance",
        translation_key="insulation_resistance",
        rare=True,
        objects=("iso_struct.Riso",),
        convert=lambda value: round(value / 1000),
        native_unit_of_measurement="kΩ",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    *(
        RctSensorEntityDescription(
            key=f"battery_module_cycles_{index + 1}",
            translation_key="battery_module_cycles",
            rare=True,
            translation_placeholders={"index": str(index + 1)},
            objects=(f"battery.stack_cycles[{index}]",),
            convert=int,
            state_class=SensorStateClass.TOTAL_INCREASING,
            monotonic=True,  # also keeps empty slots (always 0) at unknown
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            expires=False,
        )
        for index in range(7)  # the inverter has slots for up to 7 battery modules
    ),
    *(
        RctSensorEntityDescription(
            key=f"battery_module_cell_spread_{index + 1}",
            translation_key="battery_module_cell_spread",
            rare=True,
            translation_placeholders={"index": str(index + 1)},
            objects=(f"battery.cells[{index}]",),
            module_cells=True,
            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=0,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        )
        for index in range(7)
    ),
    *(
        RctSensorEntityDescription(
            key=f"fault_bits_{index + 1}",
            translation_key="fault_bits",
            translation_placeholders={"index": str(index + 1)},
            objects=(obj,),
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        )
        for index, obj in enumerate(FAULT_OBJECTS)
    ),
)

LAST_EVENT = RctSensorEntityDescription(
    key="last_event",
    translation_key="last_event",
    rare=True,
    objects=(EVENT_LOG,),
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
)

FAULTS_SENSOR = RctSensorEntityDescription(key="faults", translation_key="faults", objects=FAULT_OBJECTS)


async def async_setup_entry(
    hass: HomeAssistant, entry: RctConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    hub = entry.runtime_data
    entities: list[SensorEntity] = [_sensor(hub, description) for description in SENSORS]
    entities.append(RctFaultsSensor(hub))
    entities.append(RctLastEventSensor(hub))
    async_add_entities(entities)


def _sensor(hub: RctHub, description: RctSensorEntityDescription) -> RctSensor:
    if description.monotonic:
        return RctCounterSensor(hub, description)
    if description.module_cells:
        return RctModuleCellsSensor(hub, description)
    if description.status_flags:
        return RctStatusWordSensor(hub, description)
    return RctSensor(hub, description)


class RctSensor(RctEntity, SensorEntity):
    """A sensor fed by one inverter object."""

    entity_description: RctSensorEntityDescription

    def __init__(self, hub: RctHub, description: RctSensorEntityDescription) -> None:
        super().__init__(hub, description)
        self._last_write = float("-inf")
        self._pending_write: CALLBACK_TYPE | None = None
        self._steps_back = 0  # lower values in a row (monotonic counters)

    async def async_will_remove_from_hass(self) -> None:
        if self._pending_write:
            self._pending_write()
            self._pending_write = None

    def handle_value(self, name: str, value: Any) -> bool:
        description = self.entity_description
        try:
            new = description.convert(value)
        except TypeError, ValueError, OverflowError:
            # e.g. round() of a NaN (ValueError) or of an infinite float (OverflowError)
            return False
        old = self._attr_native_value
        if description.monotonic and not self._accept_counter(new, old):
            return False
        if new == old:
            return False
        self._attr_native_value = new
        if not description.throttle or old is None:
            return self._wrote()
        if self._pending_write:
            return False  # the scheduled write will publish the latest value
        wait = self._last_write + THROTTLE_INTERVAL - time.monotonic()
        if wait <= 0:
            return self._wrote()
        self._pending_write = async_call_later(self.hass, wait, self._delayed_write)
        return False

    def _accept_counter(self, new: float, old: float | None) -> bool:
        """Whether a lifetime counter takes ``new``.

        The statistics count every step back as a meter reset, so a 0 is never taken and a lower value
        only once it came ``STEP_BACK_CONFIRMATIONS`` times in a row: then the counter was really reset
        (or the last value was the outlier), and holding on to the old value would freeze the sensor.
        """
        if new <= 0:
            return False
        if old is not None and new < old:
            self._steps_back += 1
            if self._steps_back < STEP_BACK_CONFIRMATIONS:
                return False
        self._steps_back = 0
        return True

    def _wrote(self) -> bool:
        self._last_write = time.monotonic()
        return True

    @callback
    def _delayed_write(self, _now: Any) -> None:
        self._pending_write = None
        self._last_write = time.monotonic()
        self.async_write_ha_state()


class RctCounterSensor(RctSensor, RestoreSensor):
    """A lifetime counter that starts from its last state after a restart.

    Without it, the first value after a restart would be taken unchecked: a single outlier too low would
    count as a meter reset in the statistics, and the next real value as a huge consumption.
    """

    async def async_added_to_hass(self) -> None:
        # before the values that already arrived are handed over in RctEntity.async_added_to_hass
        if (data := await self.async_get_last_sensor_data()) is not None and data.native_value is not None:
            try:
                restored = self.entity_description.convert(float(data.native_value))
            except TypeError, ValueError, OverflowError:
                restored = None
            if restored is not None and restored > 0:
                self._attr_native_value = restored
        await super().async_added_to_hass()


class RctStatusWordSensor(RctSensor):
    """A battery status word: the raw value as state, the names of the set bits as attribute."""

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self._attr_native_value is None:
            return None
        return {"flags": battery_status_flags(self._attr_native_value)}


class RctModuleCellsSensor(RctSensor):
    """The cells of one battery module: highest minus lowest cell voltage, the single cells as attributes.

    One answer holds all 24 cells of a module. A slot without a module stays unknown.
    """

    # they change with every reading: keep them out of the database, the state holds the history
    _unrecorded_attributes = frozenset({"cell_voltages", "cell_temperatures"})

    def handle_value(self, name: str, value: Any) -> bool:
        try:
            voltages = [cell.voltage_mv for cell in value]
            # one signed byte, which rctclient decodes as unsigned
            temperatures = [(cell.temperature_c + 128) % 256 - 128 for cell in value]
        except TypeError, AttributeError:
            return False
        if not voltages or min(voltages) <= 0:
            return False  # an empty slot
        attributes = {"cell_voltages": voltages, "cell_temperatures": temperatures}
        if attributes == getattr(self, "_attr_extra_state_attributes", None):
            return False
        self._attr_native_value = max(voltages) - min(voltages)
        self._attr_extra_state_attributes = attributes
        return True


class RctFaultsSensor(RctEntity, SensorEntity):
    """Active faults in plain text: state is the first fault or "OK", attribute lists all of them.

    Unknown until all fault words have arrived.
    """

    def __init__(self, hub: RctHub) -> None:
        super().__init__(hub, FAULTS_SENSOR)
        self._words = FaultWords(FAULT_OBJECTS)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._words.attributes()

    def handle_value(self, name: str, value: Any) -> bool:
        if not self._words.update(name, value):
            return False
        faults = self._words.active()
        if faults:
            self._attr_native_value = faults[0][1]  # a set bit is a fault, whatever the other words say
        else:
            self._attr_native_value = "OK" if self._words.complete else None
        return True


def _log_time(timestamp: int) -> datetime:
    """A time of the event log: local time stored as if it were UTC."""
    return datetime.fromtimestamp(timestamp, UTC).replace(tzinfo=dt_util.get_default_time_zone())


class RctLastEventSensor(RctEntity, RestoreEntity, SensorEntity):
    """The latest event in the inverter's log: a fault or a reset.

    Changed settings are left out: an energy manager such as evcc moves the minimum state of charge several
    times a day, which would hide everything else. An answer holds the newest 115 entries, and they may all be
    changed settings, so the last event is restored after a restart. An event without end is not necessarily
    still active (a reset leaves it open): that is what the fault sensors are for.
    """

    def __init__(self, hub: RctHub) -> None:
        super().__init__(hub, LAST_EVENT)
        self._attr_extra_state_attributes = {}
        self._newest: datetime | None = None

    async def async_added_to_hass(self) -> None:
        # before a value that already arrived is handed over in RctEntity.async_added_to_hass
        stored: dict[str, Any] = {}
        if (extra := await self.async_get_last_extra_data()) is not None:
            stored = extra.as_dict()
        elif (state := await self.async_get_last_state()) is not None and state.state not in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            stored = {"event": state.state, **state.attributes}  # saved by a version without extra data
        attributes = {key: stored[key] for key in ("number", "start", "end") if key in stored}
        newest = dt_util.parse_datetime(str(attributes.get("end") or attributes.get("start")))
        if newest is not None and stored.get("event"):
            self._attr_native_value = stored["event"]
            self._attr_extra_state_attributes = attributes
            self._newest = newest
        await super().async_added_to_hass()

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """The event for the next start: the state is saved without it while the sensor is unavailable."""
        return RestoredExtraData({"event": self._attr_native_value, **self._attr_extra_state_attributes})

    def handle_value(self, name: str, value: Any) -> bool:
        events = [entry for entry in value if entry.entry_type != PARAMETER_CHANGED]
        if not events:
            return False
        # the first of several entries with the same time: the log starts with the newest
        entry = max(events, key=lambda event: event.last_time)
        newest = _log_time(entry.last_time)
        if self._newest is not None and newest < self._newest:
            return False  # another client, e.g. the RCT app, looked at an older part of the log
        text = fault_text(entry.entry_type)
        attributes = {
            "number": entry.entry_type,
            "start": _log_time(entry.timestamp).isoformat(),
            "end": _log_time(entry.word2).isoformat() if entry.word2 else None,
        }
        self._newest = newest
        if text == self._attr_native_value and attributes == self._attr_extra_state_attributes:
            return False
        self._attr_native_value = text
        self._attr_extra_state_attributes = attributes
        return True
