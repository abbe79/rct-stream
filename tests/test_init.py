"""Integration tests: setup, entities, rounding, throttling, availability, unload.

The connection is replaced: values are fed into the hub directly (see test_client.py for the network part).
"""

import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from rctclient.frame import make_frame
from rctclient.types import Command

from custom_components.rct_stream.const import DOMAIN
from custom_components.rct_stream.hub import local_timestamp
from custom_components.rct_stream.protocol import EVENT_LOG, LogEntry, StreamParser, Value, object_info

SERIAL = "0065B4020000"


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, title="Inverter", unique_id=SERIAL, data={CONF_HOST: "192.0.2.1", CONF_PORT: 8899}
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def hub(hass: HomeAssistant, entry: MockConfigEntry):
    async def idle(self):
        await asyncio.Event().wait()

    with patch("custom_components.rct_stream.client.RctClient.run", idle):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry.runtime_data


def state(hass: HomeAssistant, key: str):
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor" if key != "fault" else "binary_sensor", DOMAIN, f"{SERIAL}_{key}"
    )
    assert entity_id, key
    return hass.states.get(entity_id)


async def test_entities_and_requests(hass: HomeAssistant, hub) -> None:
    assert state(hass, "battery_soc").state == STATE_UNAVAILABLE
    # only objects of enabled entities are wanted, fast ones with a short maximum age
    wanted = hub.client._wanted()
    assert {"battery.soc", "g_sync.p_acc_lp", "energy.e_load_total", "fault[3].flt"} <= wanted.keys()
    assert "g_sync.u_l_rms[0]" not in wanted
    assert {name for name, age in wanted.items() if age == 5} == {
        "g_sync.p_acc_lp",
        "dc_conv.dc_conv_struct[0].p_dc_lp",
        "dc_conv.dc_conv_struct[1].p_dc_lp",
        "g_sync.p_ac_load_sum_lp",
    }
    # values that change over days or months are read rarely
    assert {name for name, age in wanted.items() if age == 600} == {
        "battery.soh",
        "battery.cycles",
        "power_mng.bat_next_calib_date",
    }
    entry = er.async_get(hass).async_get(state(hass, "battery_soc").entity_id)
    assert entry.device_id
    assert er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{SERIAL}_grid_voltage_l1")
    assert (
        er.async_get(hass)
        .async_get(er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{SERIAL}_grid_voltage_l1"))
        .disabled
    )


async def test_conversion(hass: HomeAssistant, hub) -> None:
    hub._handle_values(
        [
            Value(0, "battery.soc", 0.20485518872737885),
            Value(0, "g_sync.p_acc_lp", -1234.5),
            Value(0, "dc_conv.dc_conv_struct[0].p_dc_lp", 5.6e-45),
            Value(0, "energy.e_grid_feed_total", -11749663.0),
            Value(0, "energy.e_load_total", 30798406.0),
            Value(0, "battery.temperature", 22.2222),
            Value(0, "battery.soh", 1.0),
            Value(0, "battery.cycles", 71),
        ]
    )
    await hass.async_block_till_done()
    assert state(hass, "battery_soc").state == "20.5"
    assert state(hass, "battery_power").state == "-1230"
    assert state(hass, "pv_power_a").state == "0"
    assert state(hass, "house_energy").state == "30798410"
    assert state(hass, "battery_temperature").state == "22.2"
    assert state(hass, "battery_soh").state == "100"
    assert state(hass, "battery_cycles").state == "71"


async def test_energy_counter_ignores_zero_and_steps_back(hass: HomeAssistant, hub) -> None:
    for value in (1000.0, 0.0, 990.0, 1010.0):
        hub._handle_values([Value(0, "energy.e_load_total", value)])
    await hass.async_block_till_done()
    assert state(hass, "house_energy").state == "1010"


async def feed_counter(hass: HomeAssistant, hub, *values: float) -> str:
    for value in values:
        hub._handle_values([Value(0, "energy.e_load_total", value)])
    await hass.async_block_till_done()
    return state(hass, "house_energy").state


async def test_energy_counter_recovers_from_an_outlier(hass: HomeAssistant, hub) -> None:
    """A single wrong, too high value must not freeze the counter until it is reached again."""
    assert await feed_counter(hass, hub, 1000.0, 9_000_000.0) == "9000000"
    assert await feed_counter(hass, hub, 1010.0, 1020.0) == "9000000"  # could still be outliers
    assert await feed_counter(hass, hub, 1030.0) == "1030"  # third lower value in a row: taken over
    assert await feed_counter(hass, hub, 1040.0) == "1040"


async def test_energy_counter_takes_over_a_reset(hass: HomeAssistant, hub) -> None:
    assert await feed_counter(hass, hub, 30_000_000.0, 50.0, 0.0, 60.0, 70.0) == "70"


async def test_energy_counter_steps_back_must_be_in_a_row(hass: HomeAssistant, hub) -> None:
    # two outliers, interrupted by a regular value: the count starts over
    assert await feed_counter(hass, hub, 1000.0, 500.0, 500.0, 1010.0, 500.0, 500.0) == "1010"


async def test_power_is_throttled(hass: HomeAssistant, hub, freezer) -> None:
    hub._handle_values([Value(0, "g_sync.p_acc_lp", 100.0)])
    await hass.async_block_till_done()
    assert state(hass, "battery_power").state == "100"
    hub._handle_values([Value(0, "g_sync.p_acc_lp", 200.0)])
    hub._handle_values([Value(0, "g_sync.p_acc_lp", 300.0)])
    await hass.async_block_till_done()
    assert state(hass, "battery_power").state == "100"
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert state(hass, "battery_power").state == "300"


async def test_unavailable_without_values(hass: HomeAssistant, hub, freezer) -> None:
    hub._handle_values([Value(0, "battery.soc", 0.5), Value(0, "energy.e_load_total", 1000.0)])
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert state(hass, "battery_soc").state == "50.0"
    freezer.tick(timedelta(seconds=70))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert state(hass, "battery_soc").state == STATE_UNAVAILABLE
    # energy counters keep their value
    assert state(hass, "house_energy").state == "1000"
    hub._handle_values([Value(0, "battery.soc", 0.5)])
    await hass.async_block_till_done()
    assert state(hass, "battery_soc").state == "50.0"


async def test_faults(hass: HomeAssistant, hub) -> None:
    hub._handle_values([Value(0, name, 0) for name in ("fault[0].flt", "fault[1].flt", "fault[2].flt", "fault[3].flt")])
    await hass.async_block_till_done()
    assert state(hass, "fault").state == "off"
    assert state(hass, "faults").state == "OK"
    hub._handle_values([Value(0, "fault[0].flt", 1 << 25), Value(0, "fault[3].flt", 1 << 1)])
    await hass.async_block_till_done()
    assert state(hass, "fault").state == "on"
    assert state(hass, "faults").state == "Insulation resistance too low or implausible"
    assert state(hass, "faults").attributes["faults"] == [
        "25: Insulation resistance too low or implausible",
        "97: Main PIC software does not start",
    ]
    assert state(hass, "fault").attributes["faults"] == state(hass, "faults").attributes["faults"]


async def test_faults_unknown_until_all_words_arrived(hass: HomeAssistant, hub) -> None:
    hub._handle_values([Value(0, "fault[0].flt", 0), Value(0, "fault[1].flt", 0)])
    await hass.async_block_till_done()
    # fault[2] and fault[3] could hold a fault: "no fault" would be a guess
    assert state(hass, "fault").state == "unknown"
    assert state(hass, "faults").state == "unknown"
    hub._handle_values([Value(0, "fault[2].flt", 1 << 0)])
    await hass.async_block_till_done()
    # a set bit is a fault even though fault[3] is still missing
    assert state(hass, "fault").state == "on"
    assert state(hass, "faults").state == "Residual current jump above 30 mA (DC + AC)"
    hub._handle_values([Value(0, "fault[2].flt", 0), Value(0, "fault[3].flt", 0)])
    await hass.async_block_till_done()
    assert state(hass, "fault").state == "off"
    assert state(hass, "faults").state == "OK"


async def test_error_in_one_entity_does_not_stop_the_others(hass: HomeAssistant, hub, caplog) -> None:
    def broken(name, value):
        raise ValueError("bug in an entity")

    unsubscribe = hub.subscribe(("battery.soc",), broken, 45)
    hub._handle_values([Value(0, "battery.soc", 0.5), Value(0, "battery.soh", 1.0)])
    await hass.async_block_till_done()
    unsubscribe()
    assert state(hass, "battery_soc").state == "50.0"
    assert state(hass, "battery_soh").state == "100"
    assert "Error handling battery.soc" in caplog.text


async def test_unload(hass: HomeAssistant, entry, hub) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_german_entity_ids(hass: HomeAssistant) -> None:
    """With a German installation and the device named "Wechselrichter", the IDs of the former MQTT sensors result."""
    hass.config.language = "de"
    entry = MockConfigEntry(
        domain=DOMAIN, title="Wechselrichter", unique_id=SERIAL, data={CONF_HOST: "192.0.2.1", CONF_PORT: 8899}
    )
    entry.add_to_hass(hass)

    async def idle(self):
        await asyncio.Event().wait()

    with patch("custom_components.rct_stream.client.RctClient.run", idle):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    registry = er.async_get(hass)
    ids = {key: registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}_{key}") for key in EXPECTED_GERMAN}
    assert ids == EXPECTED_GERMAN


EXPECTED_GERMAN = {
    "battery_soc": "sensor.wechselrichter_akku_ladestand",
    "battery_power": "sensor.wechselrichter_akku_leistung",
    "pv_power_a": "sensor.wechselrichter_pv_leistung_string_1",
    "pv_power_b": "sensor.wechselrichter_pv_leistung_string_2",
    "house_power": "sensor.wechselrichter_hausverbrauch",
    "pv_energy_a": "sensor.wechselrichter_pv_ertrag_string_1",
    "pv_energy_b": "sensor.wechselrichter_pv_ertrag_string_2",
    "battery_energy_charged": "sensor.wechselrichter_akku_geladen",
    "battery_energy_discharged": "sensor.wechselrichter_akku_entladen",
    "house_energy": "sensor.wechselrichter_hausverbrauch_gesamt",
    "battery_temperature": "sensor.wechselrichter_akku_temperatur",
    "battery_soh": "sensor.wechselrichter_akku_gesundheit",
    "battery_cycles": "sensor.wechselrichter_akku_zyklen",
}


async def test_next_battery_calibration(hass: HomeAssistant, hub) -> None:
    # the RCT app shows this as 2027-01-15 15:01 in Germany (CET): real UTC
    hub._handle_values([Value(0, "power_mng.bat_next_calib_date", 1800021660)])
    await hass.async_block_till_done()
    assert state(hass, "battery_next_calibration").state == "2027-01-15T14:01:00+00:00"
    hub._handle_values([Value(0, "power_mng.bat_next_calib_date", 0)])
    await hass.async_block_till_done()
    assert state(hass, "battery_next_calibration").state == "unknown"


async def test_renamed_entity_keeps_its_id(hass: HomeAssistant, entry) -> None:
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{SERIAL}_battery_calibration_soc_threshold",
        config_entry=entry,
        suggested_object_id="inverter_battery_calibration_early_start_threshold",
        original_name="Battery calibration early start threshold",
    )

    async def idle(self):
        await asyncio.Event().wait()

    with patch("custom_components.rct_stream.client.RctClient.run", idle):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        renamed = registry.async_get(old.entity_id)
        assert renamed.id == old.id
        assert renamed.entity_id == "sensor.inverter_battery_calibration_early_start_threshold"
        assert renamed.original_name == "Battery calibration start threshold"


async def test_battery_status_flags(hass: HomeAssistant, hub, entry) -> None:
    registry = er.async_get(hass)
    entity_ids = {
        key: registry.async_get_entity_id(platform, DOMAIN, f"{SERIAL}_{key}")
        for platform, key in [
            ("sensor", "battery_status_extra"),
            ("sensor", "battery_status"),
            ("sensor", "battery_status_bits"),
            ("binary_sensor", "battery_calibration"),
            ("binary_sensor", "battery_full"),
            ("binary_sensor", "battery_empty"),
            ("binary_sensor", "battery_balancing"),
        ]
    }
    for entity_id in entity_ids.values():
        registry.async_update_entity(entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    hub = entry.runtime_data
    assert "battery.status2" in hub.client._wanted()

    hub._handle_values([Value(0, "battery.status2", 264)])
    await hass.async_block_till_done()
    extra = hass.states.get(entity_ids["battery_status_extra"])
    assert extra.state == "264"
    assert extra.attributes["flags"] == ["calibration_high", "full"]
    assert hass.states.get(entity_ids["battery_calibration"]).state == "on"
    assert hass.states.get(entity_ids["battery_full"]).state == "on"
    assert hass.states.get(entity_ids["battery_balancing"]).state == "off"

    hub._handle_values([Value(0, "battery.status2", 1024), Value(0, "battery.bat_status", 1024)])  # discharging
    await hass.async_block_till_done()
    assert hass.states.get(entity_ids["battery_status_bits"]).attributes["flags"] == ["calibration_low"]
    assert hass.states.get(entity_ids["battery_calibration"]).state == "on"
    assert hass.states.get(entity_ids["battery_full"]).state == "off"
    assert hass.states.get(entity_ids["battery_status_extra"]).attributes["flags"] == ["calibration_low"]

    hub._handle_values([Value(0, "battery.status2", 65536)])  # adjusting at the start of a calibration
    await hass.async_block_till_done()
    assert hass.states.get(entity_ids["battery_calibration"]).state == "on"

    hub._handle_values([Value(0, "battery.status2", 512), Value(0, "battery.status", 512)])
    await hass.async_block_till_done()
    assert hass.states.get(entity_ids["battery_empty"]).state == "on"
    assert hass.states.get(entity_ids["battery_calibration"]).state == "off"
    assert hass.states.get(entity_ids["battery_status"]).attributes["flags"] == ["empty"]


async def test_operating_state_and_device(hass: HomeAssistant, hub) -> None:
    hub._handle_values([Value(0, "prim_sm.state", 13)])
    await hass.async_block_till_done()
    assert state(hass, "operating_state").state == "feed_in"
    hub._handle_values([Value(0, "prim_sm.state", 99)])
    await hass.async_block_till_done()
    assert state(hass, "operating_state").state == "unknown"
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, SERIAL), hub.entry.entry_id)
    assert device.model == "Power Storage DC 10.0"
    assert device.hw_version == "B"
    hub._handle_values([Value(0, "svnversion", "2.3.5689")])
    await hass.async_block_till_done()
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, SERIAL), hub.entry.entry_id)
    assert device.sw_version == "2.3.5689"


async def test_foreign_inverter_raises_a_repair_issue(hass: HomeAssistant, hub, entry, caplog) -> None:
    from homeassistant.helpers import issue_registry as ir

    issue_id = f"foreign_inverter_{entry.entry_id}"
    hub._handle_values([Value(0, "inverter_sn", SERIAL)])
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert hub.foreign_serials == set()

    hub._handle_values([Value(0, "inverter_sn", "0065B4029999"), Value(0, "inverter_sn", "0065B4029999")])
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "foreign_inverter"
    assert issue.severity == ir.IssueSeverity.WARNING
    assert hub.foreign_serials == {"0065B4029999"}
    assert hub.last_values["inverter_sn"] == SERIAL  # the own serial is kept
    assert caplog.text.count("another inverter") == 1  # logged once per foreign serial


async def test_plant_issue_is_withdrawn_when_standalone(hass: HomeAssistant, hub, entry) -> None:
    from homeassistant.helpers import issue_registry as ir

    issue_id = f"inverter_plant_{entry.entry_id}"
    hub._handle_values([Value(0, "wifi.sockb_protocol", 1), Value(0, "net.n_descendants", 1)])
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    # no slaves left, but the network mode still says master: still a plant
    hub._handle_values([Value(0, "net.n_descendants", 0)])
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    hub._handle_values([Value(0, "wifi.sockb_protocol", 0)])
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert hub.plant_role is None


async def test_slave_is_not_taken_for_standalone(hass: HomeAssistant, hub, entry) -> None:
    """A slave has no slaves of its own: n_descendants 0 alone must not withdraw the issue."""
    from homeassistant.helpers import issue_registry as ir

    hub._handle_values([Value(0, "wifi.sockb_protocol", 2), Value(0, "net.n_descendants", 0)])
    assert hub.plant_role == "slave"
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"inverter_plant_{entry.entry_id}") is not None


async def test_unload_and_remove_withdraw_the_issues(hass: HomeAssistant, hub, entry) -> None:
    from homeassistant.helpers import issue_registry as ir

    hub._handle_values([Value(0, "inverter_sn", "0065B4029999"), Value(0, "wifi.sockb_protocol", 1)])
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"foreign_inverter_{entry.entry_id}") is not None
    assert issues.async_get_issue(DOMAIN, f"inverter_plant_{entry.entry_id}") is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert issues.async_get_issue(DOMAIN, f"foreign_inverter_{entry.entry_id}") is None
    assert issues.async_get_issue(DOMAIN, f"inverter_plant_{entry.entry_id}") is None

    # an issue left over from elsewhere is withdrawn when the entry is deleted, also when not loaded
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"inverter_plant_{entry.entry_id}",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="inverter_plant_master",
        translation_placeholders={"name": entry.title},
    )
    assert await hass.config_entries.async_remove(entry.entry_id)
    assert issues.async_get_issue(DOMAIN, f"inverter_plant_{entry.entry_id}") is None


async def test_infinite_value_is_ignored_quietly(hass: HomeAssistant, hub, caplog) -> None:
    hub._handle_values([Value(0, "g_sync.p_acc_lp", 100.0)])
    await hass.async_block_till_done()
    hub._handle_values([Value(0, "g_sync.p_acc_lp", float("inf")), Value(0, "g_sync.p_acc_lp", float("nan"))])
    await hass.async_block_till_done()
    assert state(hass, "battery_power").state == "100"
    assert "Error handling" not in caplog.text


async def test_cycle_counter_ignores_zero_and_glitches(hass: HomeAssistant, hub) -> None:
    seen = []
    for value in (71, 0, 70, 72):
        hub._handle_values([Value(0, "battery.cycles", value)])
        await hass.async_block_till_done()
        seen.append(state(hass, "battery_cycles").state)
    # the statistics would count a 0 or a step back as a reset of the counter
    assert seen == ["71", "71", "71", "72"]


@pytest.mark.parametrize(
    ("name", "value", "role"),
    [("wifi.sockb_protocol", 1, "master"), ("wifi.sockb_protocol", 2, "slave"), ("net.n_descendants", 1, "master")],
)
async def test_plant_raises_a_repair_issue(hass: HomeAssistant, hub, entry, name, value, role) -> None:
    from homeassistant.helpers import issue_registry as ir

    issue_id = f"inverter_plant_{entry.entry_id}"
    hub._handle_values([Value(0, "wifi.sockb_protocol", 0), Value(0, "net.n_descendants", 0)])
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert hub.plant_role is None

    hub._handle_values([Value(0, name, value)])
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == f"inverter_plant_{role}"
    assert hub.plant_role == role


@pytest.mark.parametrize(
    ("key", "obj", "restored", "outlier", "unit"),
    [
        ("house_energy", "energy.e_load_total", 30_798_410, 1200.0, "Wh"),
        ("battery_cycles", "battery.cycles", 71, 3, None),
    ],
)
async def test_counter_checks_the_first_value_after_a_restart(
    hass: HomeAssistant, entry, key, obj, restored, outlier, unit
) -> None:
    """After a restart a lower first value is an outlier like any other, not a reset of the counter."""
    entity_id = f"sensor.inverter_{key}"
    er.async_get(hass).async_get_or_create("sensor", DOMAIN, f"{SERIAL}_{key}", suggested_object_id=f"inverter_{key}")
    mock_restore_cache_with_extra_data(
        hass,
        [(State(entity_id, str(restored)), {"native_value": restored, "native_unit_of_measurement": unit})],
    )

    async def idle(self):
        await asyncio.Event().wait()

    with patch("custom_components.rct_stream.client.RctClient.run", idle):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    hub = entry.runtime_data
    hub._handle_values([Value(0, obj, outlier)])
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == str(restored)
    hub._handle_values([Value(0, obj, restored + 10)])
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == str(restored + 10)


async def enable(hass: HomeAssistant, entry: MockConfigEntry, platform: str, key: str) -> str:
    """Enable a disabled entity, reload the entry and return the entity id."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{SERIAL}_{key}")
    assert entity_id, key
    registry.async_update_entity(entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    return entity_id


async def test_island_mode(hass: HomeAssistant, hub, entry) -> None:
    entity_id = await enable(hass, entry, "binary_sensor", "island_mode")
    hub = entry.runtime_data
    # 2 is what a real inverter shows on the grid; from 1 to 3 only the attribute changes
    for value, expected in ((2, "off"), (1, "on"), (3, "on"), (2, "off"), (0, "off")):
        hub._handle_values([Value(0, "prim_sm.island_flag", value)])
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state.state == expected
        assert state.attributes["raw_value"] == value


def cells_response(module: int, cells: list[tuple[int, int]]) -> list[Value]:
    """What the parser makes of the answer for a battery module, cells as (temperature byte, mV)."""
    payload = b"".join(bytes([temperature]) + mv.to_bytes(2, "little") + b"\0" for temperature, mv in cells)
    name = f"battery.cells[{module}]"
    values = StreamParser().feed(make_frame(Command.RESPONSE, object_info(name).object_id, payload))
    assert [value.name for value in values] == [name]
    return values


async def test_battery_module_cells(hass: HomeAssistant, hub, entry) -> None:
    entity_id = await enable(hass, entry, "sensor", "battery_module_cell_spread_2")
    hub = entry.runtime_data
    assert hub.client._wanted()["battery.cells[1]"] == 600

    hub._handle_values(cells_response(1, [(0, 0)] * 24))  # a slot without a module
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unknown"

    cells = [(21, 3300)] * 22 + [(255, 3291), (22, 3306)]  # 255 is -1 °C
    hub._handle_values(cells_response(1, cells))
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "15"
    assert state.attributes["unit_of_measurement"] == "mV"
    assert state.attributes["cell_voltages"] == [mv for _, mv in cells]
    assert state.attributes["cell_temperatures"] == [21] * 22 + [-1, 22]

    # same spread, another cell: the attributes are updated all the same
    cells = [(21, 3310)] * 22 + [(21, 3301), (22, 3316)]
    hub._handle_values(cells_response(1, cells))
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "15"
    assert state.attributes["cell_voltages"][0] == 3310


SOC_MIN_CHANGE = LogEntry(115, 0x6AC00000, 0xCE266F0F, 0x3D8F5C29, 0x3F7851EC)
CHARGE_POWER_CHANGE = LogEntry(115, 0x6B286227, 0x1D2994EA, 0x42C80000, 0x43480000)
OVERVOLTAGE = LogEntry(100, 0x6A60F377, 0, 0x441F4D40, 0)
OVERVOLTAGE_END = LogEntry(100, 0x6A60F377, 0x6A60F38D, 0x441F4D40, 0)


async def test_last_event(hass: HomeAssistant, hub, entry) -> None:
    assert EVENT_LOG not in hub.client._wanted()  # no query unless the sensor is enabled
    await hass.config.async_set_time_zone("Europe/Berlin")
    entity_id = await enable(hass, entry, "sensor", "last_event")
    hub = entry.runtime_data
    assert hub.client._wanted()[EVENT_LOG] == 600

    async def feed(*entries: LogEntry):
        hub._handle_values([Value(0, EVENT_LOG, list(entries))])
        await hass.async_block_till_done()
        return hass.states.get(entity_id)

    assert (await feed(SOC_MIN_CHANGE)).state == "unknown"

    state = await feed(SOC_MIN_CHANGE, OVERVOLTAGE)
    assert state.state == "Battery overvoltage"
    assert state.attributes["end"] is None

    state = await feed(SOC_MIN_CHANGE, OVERVOLTAGE_END, OVERVOLTAGE)
    assert state.state == "Battery overvoltage"
    assert state.attributes["number"] == 100
    # the inverter stores local time, here summer time
    assert state.attributes["start"] == "2026-07-22T16:44:39+02:00"
    assert state.attributes["end"] == "2026-07-22T16:45:01+02:00"

    # changed settings are no events, whichever they are
    state = await feed(CHARGE_POWER_CHANGE, SOC_MIN_CHANGE, OVERVOLTAGE_END, OVERVOLTAGE)
    assert state.state == "Battery overvoltage"

    unknown = LogEntry(129, 0x6B300000, 0, 0, 0)
    assert (await feed(unknown)).state == "Unknown fault 129"

    # another client looks at an older part of the log
    assert (await feed(OVERVOLTAGE_END, OVERVOLTAGE)).state == "Unknown fault 129"


@pytest.mark.parametrize("saved", ["attributes", "extra data"])
async def test_last_event_survives_a_restart(hass: HomeAssistant, entry, saved: str) -> None:
    """While unavailable, the state holds no event: it comes from the extra data. Older versions saved none."""
    # registered, and thus enabled, by an earlier run
    entity_id = (
        er.async_get(hass)
        .async_get_or_create("sensor", DOMAIN, f"{SERIAL}_last_event", config_entry=entry, disabled_by=None)
        .entity_id
    )
    old = {"number": 100, "start": "2026-07-22T16:44:39+02:00", "end": "2026-07-22T16:45:01+02:00"}
    if saved == "attributes":
        mock_restore_cache(hass, [State(entity_id, "Battery overvoltage", old)])
    else:
        extra = {"event": "Battery overvoltage", **old}
        mock_restore_cache_with_extra_data(hass, [(State(entity_id, "unavailable"), extra)])

    async def idle(self):
        await asyncio.Event().wait()

    with patch("custom_components.rct_stream.client.RctClient.run", idle):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entry.runtime_data._handle_values([Value(0, EVENT_LOG, [SOC_MIN_CHANGE])])
        await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "Battery overvoltage"
    assert state.attributes["end"] == old["end"]
    # and it is saved again for the next restart, whatever the state is then
    sensor = hass.data["entity_components"]["sensor"].get_entity(entity_id)
    assert sensor.extra_restore_state_data.as_dict() == {"event": "Battery overvoltage", **old}


async def test_local_timestamp(hass: HomeAssistant, freezer) -> None:
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to("2026-07-22T14:44:39+00:00")
    assert local_timestamp() == 0x6A60F377
