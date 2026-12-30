"""Write access: option, number and select entities, limits, and what must never be written."""

import asyncio
import contextlib
import struct
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from rctclient.frame import make_frame
from rctclient.types import Command
from rctclient.utils import encode_value

from custom_components.rct_stream.const import CONF_ALLOW_WRITE, DOMAIN
from custom_components.rct_stream.number import NUMBERS
from custom_components.rct_stream.protocol import (
    CALIBRATION_DISCHARGE_POWER,
    MAX_LOAD_DISCHARGE_POWER,
    WRITABLE_OBJECTS,
    StreamParser,
    Value,
    object_info,
    write_frame,
)

SERIAL = "TEST000000000"
WRITE = "custom_components.rct_stream.client.RctClient.write"
READ = "custom_components.rct_stream.client.RctClient.read"


def make_entry(hass: HomeAssistant, allow_write: bool) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Inverter",
        unique_id=SERIAL,
        data={CONF_HOST: "192.0.2.1", CONF_PORT: 8899},
        options={CONF_ALLOW_WRITE: allow_write},
    )
    entry.add_to_hass(hass)
    return entry


STANDALONE = {"wifi.sockb_protocol": 0, "net.n_descendants": 0}


async def setup(hass: HomeAssistant, entry: MockConfigEntry, plant: dict[str, int] = STANDALONE):
    async def idle(self):
        await asyncio.Event().wait()

    with patch("custom_components.rct_stream.client.RctClient.run", idle):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    feed(entry.runtime_data, **plant)
    return entry.runtime_data


def entity_id(hass: HomeAssistant, domain: str, key: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{SERIAL}_{key}")


def feed(hub, **values) -> None:
    hub._handle_values([Value(object_info(name).object_id, name, value) for name, value in values.items()])


@contextlib.contextmanager
def answering(hub, values: dict):
    """The inverter answers a fresh read with ``values`` (objects missing there stay unanswered)."""
    read_names: list[str] = []

    async def read(self, names):
        read_names.extend(names)
        feed(hub, **{name: values[name] for name in names if name in values})

    with patch(READ, read):
        yield read_names


SETTINGS = {
    "power_mng.soc_min": 0.2,
    "power_mng.soc_max": 0.97,
    "power_mng.soc_charge": 0.05,
    "power_mng.soc_strategy": 4,
    "power_mng.soc_min_island": 0.1,
    "power_mng.soc_target_set": 0.5,
}


def applying(hub) -> AsyncMock:
    """The inverter applies a write: from then on it reports the new value, as a 32 bit float."""

    async def write(name, value):
        values = SETTINGS | {name: struct.unpack(">f", struct.pack(">f", value))[0]}
        hub.client.read = AsyncMock(side_effect=lambda names: feed(hub, **{n: values[n] for n in names}))

    return AsyncMock(side_effect=write)


def test_only_volatile_settings_can_be_written() -> None:
    for name in (
        "com_service",
        "pas.period",
        "power_mng.battery_power_extern",
        "p_rec_lim[0]",
        "p_rec_lim[1]",
        "battery.soc",
        CALIBRATION_DISCHARGE_POWER,
        "logger.error_log_time_stamp",
    ):
        with pytest.raises(ValueError):
            write_frame(name, 0)
    assert "com_service" not in WRITABLE_OBJECTS
    frame = write_frame("power_mng.soc_min", 0.2)
    assert frame[1] == Command.WRITE


async def test_no_entities_without_the_option(hass: HomeAssistant) -> None:
    await setup(hass, make_entry(hass, False))
    assert entity_id(hass, "number", "battery_soc_min") is None
    assert entity_id(hass, "select", "battery_soc_strategy") is None


async def test_options_flow_enables_write_access(hass: HomeAssistant) -> None:
    entry = make_entry(hass, False)
    await setup(hass, entry)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    with patch("custom_components.rct_stream.client.RctClient.run", AsyncMock()):
        result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_ALLOW_WRITE: True})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_ALLOW_WRITE] is True
    assert entity_id(hass, "number", "battery_soc_min")


async def test_options_flow_removes_the_entities_with_write_access(hass: HomeAssistant) -> None:
    entry = make_entry(hass, True)
    await setup(hass, entry)
    assert entity_id(hass, "number", "battery_soc_min")
    assert entity_id(hass, "select", "battery_soc_strategy")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch("custom_components.rct_stream.client.RctClient.run", AsyncMock()):
        await hass.config_entries.options.async_configure(result["flow_id"], {CONF_ALLOW_WRITE: False})
        await hass.async_block_till_done()
    assert entry.options[CONF_ALLOW_WRITE] is False
    assert entity_id(hass, "number", "battery_soc_min") is None
    assert entity_id(hass, "select", "battery_soc_strategy") is None
    # the sensors stay
    assert entity_id(hass, "sensor", "battery_soc")


async def test_number_writes_the_raw_value(hass: HomeAssistant) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    soc_min = entity_id(hass, "number", "battery_soc_min")
    assert hass.states.get(soc_min).state == "20.0"
    with answering(hub, SETTINGS), patch(WRITE, applying(hub)) as write:
        await hass.services.async_call("number", "set_value", {"entity_id": soc_min, "value": 30}, blocking=True)
        write.assert_awaited_once_with("power_mng.soc_min", pytest.approx(0.3))
        # the shown value may be outdated (changed in the app meanwhile), so setting it again is written too
        write.reset_mock()
        await hass.services.async_call("number", "set_value", {"entity_id": soc_min, "value": 20}, blocking=True)
        write.assert_awaited_once_with("power_mng.soc_min", pytest.approx(0.2))


async def test_max_discharge_power(hass: HomeAssistant) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **{MAX_LOAD_DISCHARGE_POWER: 10000.0})
    await hass.async_block_till_done()
    power = entity_id(hass, "number", "battery_max_discharge_power")
    assert hass.states.get(power).state == "10000.0"
    with patch(WRITE, applying(hub)) as write:
        await hass.services.async_call("number", "set_value", {"entity_id": power, "value": 3000}, blocking=True)
    write.assert_awaited_once_with(MAX_LOAD_DISCHARGE_POWER, 3000.0)


async def test_nan_is_not_written(hass: HomeAssistant) -> None:
    """A template that yields "nan" passes the minimum and maximum check of the number entity."""
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **{MAX_LOAD_DISCHARGE_POWER: 10000.0})
    await hass.async_block_till_done()
    power = entity_id(hass, "number", "battery_max_discharge_power")
    with patch(WRITE, AsyncMock()) as write, pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call("number", "set_value", {"entity_id": power, "value": "nan"}, blocking=True)
    assert err.value.translation_key == "write_not_finite"
    write.assert_not_awaited()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_no_frame_for_a_value_that_is_no_number(value: float) -> None:
    with pytest.raises(ValueError):
        write_frame(MAX_LOAD_DISCHARGE_POWER, value)


def test_calibration_discharge_power_is_decoded_by_its_id() -> None:
    payload = encode_value(object_info(CALIBRATION_DISCHARGE_POWER).response_data_type, 4000.0)
    assert payload.hex() == "457a0000"  # as read from a real inverter
    values = StreamParser().feed(make_frame(Command.RESPONSE, 0xB53DA92D, payload))
    assert [(v.name, v.value) for v in values] == [(CALIBRATION_DISCHARGE_POWER, 4000.0)]


def test_extra_object_is_decoded_and_written_by_its_id() -> None:
    payload = encode_value(object_info(MAX_LOAD_DISCHARGE_POWER).response_data_type, 9000.0)
    values = StreamParser().feed(make_frame(Command.RESPONSE, 0x9AF45866, payload))
    assert [(v.name, v.value) for v in values] == [(MAX_LOAD_DISCHARGE_POWER, 9000.0)]
    assert write_frame(MAX_LOAD_DISCHARGE_POWER, 3000.0) == make_frame(
        Command.WRITE, 0x9AF45866, encode_value(object_info(MAX_LOAD_DISCHARGE_POWER).request_data_type, 3000.0)
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("battery_soc_min", 97),  # not below the maximum
        ("battery_soc_min", 5),  # not above the maintenance charge threshold
        ("battery_soc_max", 20),  # not above the minimum
        ("battery_maintenance_charge_soc", 20),  # not below the minimum
        ("battery_soc_min_island", 97),  # not below the maximum
        ("battery_soc_target_setpoint", 15),  # not below the minimum
        ("battery_soc_target_setpoint", 98),  # not above the maximum
    ],
)
async def test_number_limits(hass: HomeAssistant, key: str, value: float) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    with answering(hub, SETTINGS), patch(WRITE, AsyncMock()) as write, pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id(hass, "number", key), "value": value}, blocking=True
        )
    write.assert_not_awaited()


@pytest.mark.parametrize(
    ("key", "value", "settings"),
    [
        ("battery_soc_min", 60, {}),  # above the target of 50 %
        ("battery_soc_max", 60, {"power_mng.soc_target_set": 0.9}),  # below the target
        ("battery_soc_max", 60, {"power_mng.soc_min_island": 0.6}),  # not above the island minimum
    ],
)
async def test_number_limits_in_the_other_direction(
    hass: HomeAssistant, key: str, value: float, settings: dict[str, float]
) -> None:
    """A setting cannot be moved past another one that is checked against it."""
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    with (
        answering(hub, SETTINGS | settings),
        patch(WRITE, AsyncMock()) as write,
        pytest.raises(ServiceValidationError),
    ):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id(hass, "number", key), "value": value}, blocking=True
        )
    write.assert_not_awaited()


def test_limits_are_listed_at_both_settings() -> None:
    opposite = {"below": "above", "above": "below", "at_most": "at_least", "at_least": "at_most"}
    limits = {(d.objects[0], other, side) for d in NUMBERS for other, side in d.limits}
    assert limits == {(other, obj, opposite[side]) for obj, other, side in limits}


async def test_number_refuses_while_a_limit_is_unknown(hass: HomeAssistant) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    # soc_max and soc_charge are known from before, but the inverter does not answer the fresh read of soc_max
    with (
        answering(hub, {"power_mng.soc_charge": 0.05}),
        patch("custom_components.rct_stream.hub.FRESH_READ_TIMEOUT", 0.05),
        patch(WRITE, AsyncMock()) as write,
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id(hass, "number", "battery_soc_min"), "value": 25},
            blocking=True,
        )
    assert err.value.translation_key == "write_limit_unknown"
    write.assert_not_awaited()


async def test_number_limits_are_read_fresh(hass: HomeAssistant) -> None:
    """The limits are read at the time of the write, not taken from values that may be old or never came."""
    hub = await setup(hass, make_entry(hass, True))
    # meanwhile soc_max was lowered to 50 % in the app; the stale 97 % in last_values must not count
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    soc_min = entity_id(hass, "number", "battery_soc_min")
    with (
        answering(hub, {**SETTINGS, "power_mng.soc_max": 0.5}) as read_names,
        patch(WRITE, AsyncMock()) as write,
        pytest.raises(ServiceValidationError),
    ):
        await hass.services.async_call("number", "set_value", {"entity_id": soc_min, "value": 60}, blocking=True)
    assert read_names == ["power_mng.soc_max", "power_mng.soc_charge", "power_mng.soc_target_set"]
    write.assert_not_awaited()
    assert hub._fresh == {}


async def test_number_limits_without_earlier_values(hass: HomeAssistant) -> None:
    """A limit object nobody subscribes to (e.g. its entity is disabled) is read for the write all the same."""
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **{"power_mng.soc_min": 0.2})
    await hass.async_block_till_done()
    assert "power_mng.soc_max" not in hub.last_values
    soc_min = entity_id(hass, "number", "battery_soc_min")
    with answering(hub, SETTINGS), patch(WRITE, applying(hub)) as write:
        await hass.services.async_call("number", "set_value", {"entity_id": soc_min, "value": 30}, blocking=True)
    write.assert_awaited_once_with("power_mng.soc_min", pytest.approx(0.3))


async def test_parallel_writes_are_checked_one_after_the_other(hass: HomeAssistant) -> None:
    """Minimum and maximum set at the same time must not both be checked against the old values."""
    hub = await setup(hass, make_entry(hass, True))
    inverter = SETTINGS | {"power_mng.soc_min": 0.1, "power_mng.soc_max": 0.95, "power_mng.soc_target_set": 0.6}
    feed(hub, **inverter)
    await hass.async_block_till_done()

    async def read(self, names):
        await asyncio.sleep(0.01)
        feed(hub, **{name: inverter[name] for name in names})

    async def write(self, name, value):
        await asyncio.sleep(0.01)
        inverter[name] = value

    def set_to_60(key: str):
        data = {"entity_id": entity_id(hass, "number", key), "value": 60}
        return hass.services.async_call("number", "set_value", data, blocking=True)

    with patch(READ, read), patch(WRITE, write):
        results = await asyncio.gather(
            set_to_60("battery_soc_min"), set_to_60("battery_soc_max"), return_exceptions=True
        )
    assert results[0] is None
    assert isinstance(results[1], ServiceValidationError)
    assert inverter["power_mng.soc_min"] == pytest.approx(0.6)
    assert inverter["power_mng.soc_max"] == 0.95


async def test_select_strategy(hass: HomeAssistant) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    select = entity_id(hass, "select", "battery_soc_strategy")
    assert hass.states.get(select).state == "internal"
    with patch(WRITE, applying(hub)) as write:
        await hass.services.async_call(
            "select", "select_option", {"entity_id": select, "option": "constant"}, blocking=True
        )
        write.assert_awaited_once_with("power_mng.soc_strategy", 1)
        # like a number: the shown option may be outdated
        write.reset_mock()
        await hass.services.async_call(
            "select", "select_option", {"entity_id": select, "option": "internal"}, blocking=True
        )
        write.assert_awaited_once_with("power_mng.soc_strategy", 4)
        write.reset_mock()
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                "select", "select_option", {"entity_id": select, "option": "external"}, blocking=True
            )
        write.assert_not_awaited()


async def test_no_write_in_a_plant(hass: HomeAssistant) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    feed(hub, **{"wifi.sockb_protocol": 1, "net.n_descendants": 1})
    await hass.async_block_till_done()
    with patch(WRITE, AsyncMock()) as write, pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id(hass, "number", "battery_soc_max"), "value": 90},
            blocking=True,
        )
    write.assert_not_awaited()


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (STANDALONE, None),
        ({"wifi.sockb_protocol": 1, "net.n_descendants": 1}, "write_plant"),
        ({"wifi.sockb_protocol": 0}, "write_plant_unknown"),  # one object stays unanswered
        ({"wifi.sockb_protocol": 7, "net.n_descendants": 0}, "write_plant_unknown"),  # unknown network mode
    ],
)
async def test_write_asks_for_an_unknown_plant_state(
    hass: HomeAssistant, answer: dict[str, int], error: str | None
) -> None:
    """Right after connecting, no plant role does not mean standalone yet."""
    hub = await setup(hass, make_entry(hass, True), plant={})
    feed(hub, **{MAX_LOAD_DISCHARGE_POWER: 10000.0})
    await hass.async_block_till_done()
    power = {"entity_id": entity_id(hass, "number", "battery_max_discharge_power"), "value": 3000}
    raises = pytest.raises(HomeAssistantError) if error else contextlib.nullcontext()
    with (
        answering(hub, answer) as read_names,
        patch("custom_components.rct_stream.hub.FRESH_READ_TIMEOUT", 0.05),
        patch(WRITE, applying(hub)) as write,
        raises as err,
    ):
        await hass.services.async_call("number", "set_value", power, blocking=True)
    assert read_names == ["wifi.sockb_protocol", "net.n_descendants"]
    if error:
        assert err.value.translation_key == error
        write.assert_not_awaited()
    else:
        write.assert_awaited_once()


async def test_no_write_after_the_plant_state_became_unknown(hass: HomeAssistant) -> None:
    """A standalone inverter that later reports an unknown network mode is not standalone any more."""
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **{MAX_LOAD_DISCHARGE_POWER: 10000.0})
    await hass.async_block_till_done()
    assert hub.plant_known
    unknown = {"wifi.sockb_protocol": 7, "net.n_descendants": 0}
    feed(hub, **unknown)
    assert not hub.plant_known
    power = {"entity_id": entity_id(hass, "number", "battery_max_discharge_power"), "value": 3000}
    with answering(hub, unknown), patch(WRITE, AsyncMock()) as write, pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call("number", "set_value", power, blocking=True)
    assert err.value.translation_key == "write_plant_unknown"
    write.assert_not_awaited()
    # back to a known state: writes work again
    with answering(hub, STANDALONE), patch(WRITE, applying(hub)) as write:
        await hass.services.async_call("number", "set_value", power, blocking=True)
    write.assert_awaited_once()


async def test_not_connected(hass: HomeAssistant) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id(hass, "number", "battery_soc_max"), "value": 90},
            blocking=True,
        )
    assert err.value.translation_key == "write_not_connected"


@pytest.mark.parametrize(("key", "value"), [("battery_soc_target_setpoint", 20), ("battery_soc_target_setpoint", 97)])
async def test_target_may_equal_its_limits(hass: HomeAssistant, key: str, value: float) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    with answering(hub, SETTINGS), patch(WRITE, applying(hub)) as write:
        await hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id(hass, "number", key), "value": value}, blocking=True
        )
    write.assert_awaited_once_with("power_mng.soc_target_set", pytest.approx(value / 100))


PAUSES = "custom_components.rct_stream.hub.WRITE_CHECK_PAUSES"


async def change(hass: HomeAssistant, domain: str, key: str, value: float | str) -> None:
    service, field = {"number": ("set_value", "value"), "select": ("select_option", "option")}[domain]
    data = {"entity_id": entity_id(hass, domain, key), field: value}
    await hass.services.async_call(domain, service, data, blocking=True)


@pytest.mark.parametrize(
    ("domain", "key", "value", "wanted", "actual"),
    [
        ("number", "battery_soc_max", 96, "96 %", "97 %"),  # one step apart
        ("select", "battery_soc_strategy", "constant", "constant", "internal"),
    ],
)
async def test_a_value_that_is_not_applied_raises(
    hass: HomeAssistant, domain: str, key: str, value: float | str, wanted: str, actual: str
) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    with (
        answering(hub, SETTINGS),
        patch(PAUSES, (0, 0)),
        patch(WRITE, AsyncMock()) as write,
        pytest.raises(HomeAssistantError) as err,
    ):
        await change(hass, domain, key, value)
    assert err.value.translation_key == "write_not_applied"
    assert err.value.translation_placeholders == {"wanted": wanted, "actual": actual}
    write.assert_awaited_once()  # never written again on its own


@pytest.mark.parametrize(
    ("answers", "error"),
    [
        ([4, 4, 1], None),  # the old value at first, then the new one
        ([4, None], "write_unconfirmed"),  # no answer
        ([4, ConnectionError], "write_unconfirmed"),  # it may have been applied before the connection was lost
    ],
)
async def test_late_and_missing_answers(hass: HomeAssistant, answers: list, error: str | None) -> None:
    hub = await setup(hass, make_entry(hass, True))
    feed(hub, **SETTINGS)
    await hass.async_block_till_done()
    remaining = iter(answers)

    async def read(self, names):
        if (answer := next(remaining)) is ConnectionError:
            raise ConnectionError
        if answer is not None:
            feed(hub, **{names[0]: answer})

    with (
        patch(PAUSES, (0, 0, 0)),
        patch("custom_components.rct_stream.hub.FRESH_READ_TIMEOUT", 0.05),
        patch(WRITE, AsyncMock()),
        patch(READ, read),
        pytest.raises(HomeAssistantError) if error else contextlib.nullcontext() as err,
    ):
        await change(hass, "select", "battery_soc_strategy", "constant")
    assert next(remaining, None) is None
    if error:
        assert err.value.translation_key == error


async def test_parallel_strategies_do_not_look_like_failures(hass: HomeAssistant) -> None:
    hub = await setup(hass, make_entry(hass, True))
    inverter = dict(SETTINGS)
    feed(hub, **inverter)
    await hass.async_block_till_done()

    async def write(self, name, value):
        inverter[name] = value
        await asyncio.sleep(0.01)

    with answering(hub, inverter), patch(PAUSES, (0, 0)), patch(WRITE, write):
        await asyncio.gather(
            *(change(hass, "select", "battery_soc_strategy", option) for option in ("constant", "internal"))
        )
