"""Glue between the connection and the entities."""

from __future__ import annotations

import asyncio
import logging
import math
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.util import dt as dt_util

from .client import RctClient
from .const import DOMAIN, FRESH_READ_TIMEOUT, MANUFACTURER, PLANT_OBJECTS, WRITE_CHECK_PAUSES
from .device import hardware_revision, model_from_serial
from .protocol import Value

_LOGGER = logging.getLogger(__name__)


def foreign_issue_id(entry: ConfigEntry) -> str:
    return f"foreign_inverter_{entry.entry_id}"


def plant_issue_id(entry: ConfigEntry) -> str:
    return f"inverter_plant_{entry.entry_id}"


@callback
def async_delete_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Withdraw the repair issues of an entry (they are raised again if the cause is still there)."""
    ir.async_delete_issue(hass, DOMAIN, foreign_issue_id(entry))
    ir.async_delete_issue(hass, DOMAIN, plant_issue_id(entry))


def local_timestamp() -> float:
    """Now in Home Assistant's time zone, as if it were UTC (the inverter keeps its clock that way)."""
    return dt_util.now().replace(tzinfo=UTC).timestamp()


type ValueListener = Callable[[Any], None]


class RctHub:
    """Owns the client, dispatches values to the entities that subscribed to them."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.serial: str = entry.unique_id or entry.entry_id
        self.last_values: dict[str, Any] = {}
        # serial numbers of other inverters whose responses showed up in the stream (multi-inverter plants)
        self.foreign_serials: set[str] = set()
        self.plant_role: str | None = None  # "master" or "slave" if the inverter says it is part of a plant
        self.plant_known = False  # whether plant_role None means standalone rather than "not known yet"
        self._plant_values: dict[str, int] = {}  # last values of the PLANT_OBJECTS
        self._listeners: dict[str, list[ValueListener]] = defaultdict(list)
        self._max_ages: dict[str, list[float]] = defaultdict(list)  # name -> max. age wanted by each subscriber
        self._fresh: dict[str, list[asyncio.Future[Any]]] = defaultdict(list)  # name -> waiting for its next value
        # held from reading the limits of a setting until it is written: two writes at the same time would
        # both be checked against the old values, and could contradict each other afterwards
        self.write_lock = asyncio.Lock()
        self.client = RctClient(
            entry.data[CONF_HOST],
            entry.data[CONF_PORT],
            self._handle_values,
            wanted=lambda: {name: min(ages) for name, ages in self._max_ages.items() if ages},
            local_time=local_timestamp,
        )

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.serial)},
            name=self.entry.title,
            manufacturer=MANUFACTURER,
            model=model_from_serial(self.serial),
            hw_version=hardware_revision(self.serial),
            serial_number=self.serial,
        )

    @callback
    def subscribe(self, names: tuple[str, ...], listener: Callable[[str, Any], None], max_age: float) -> CALLBACK_TYPE:
        """Call ``listener(name, value)`` for every new value; keep the objects younger than ``max_age``."""
        bound = [(name, lambda value, name=name: listener(name, value)) for name in names]
        for name, func in bound:
            self._listeners[name].append(func)
            self._max_ages[name].append(max_age)

        @callback
        def unsubscribe() -> None:
            for name, func in bound:
                self._listeners[name].remove(func)
                self._max_ages[name].remove(max_age)

        return unsubscribe

    async def async_read_fresh(self, names: tuple[str, ...]) -> dict[str, Any]:
        """Read ``names`` now and return their new values, e.g. the settings a write is checked against.

        ``last_values`` is no help there: a value is only kept fresh while an enabled entity subscribes to it,
        and even then it may be minutes old. Refused like a write in a plant, where the answer may come from
        another inverter.
        """
        await self._async_ensure_write_allowed()
        return await self._async_read_now(names, "write_limit_unknown")

    async def _async_read_now(self, names: tuple[str, ...], unanswered: str) -> dict[str, Any]:
        """Read ``names`` and wait for their values; ``unanswered`` is the error message without an answer."""
        loop = asyncio.get_running_loop()
        futures = {name: loop.create_future() for name in names}
        for name, future in futures.items():
            self._fresh[name].append(future)
        try:
            try:
                await self.client.read(names)
            except (ConnectionError, OSError) as ex:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="write_not_connected") from ex
            try:
                async with asyncio.timeout(FRESH_READ_TIMEOUT):
                    return {name: await future for name, future in futures.items()}
            except TimeoutError as ex:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key=unanswered) from ex
        finally:
            for name, future in futures.items():
                if future in self._fresh[name]:
                    self._fresh[name].remove(future)
                if not self._fresh[name]:
                    del self._fresh[name]

    async def _async_ensure_write_allowed(self) -> None:
        """Raise unless the inverter is known to be standalone.

        The client asks for the PLANT_OBJECTS once per connection. Right after connecting, or if an answer
        got lost, they are asked for again here.
        """
        self._check_no_plant()
        if self.plant_known:
            return
        await self._async_read_now(PLANT_OBJECTS, "write_plant_unknown")
        self._check_no_plant()
        if not self.plant_known:  # answered, but with a network mode that is not known
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="write_plant_unknown")

    def _check_no_plant(self) -> None:
        if self.foreign_serials or self.plant_role:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="write_plant")

    async def async_write(self, name: str, value: float, show: Callable[[Any], str]) -> None:
        """Write a volatile setting (see ``protocol.WRITABLE_OBJECTS``); the read back value updates the entities.

        Raises if the inverter does not report the new value; ``show`` formats a raw value for that message.
        Hold ``write_lock``: another write of the same setting meanwhile would look like a failure of this one.

        Refused while responses of another inverter show up in the stream: the write may reach the
        inverter that was asked, but the values the entities check it against may be someone else's.
        Also refused while it is unknown whether the inverter is part of a plant.
        """
        if not math.isfinite(value):  # NaN passes the minimum and maximum check of the number entity
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="write_not_finite")
        await self._async_ensure_write_allowed()
        try:
            await self.client.write(name, value)
        except (ConnectionError, OSError) as ex:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="write_not_connected") from ex
        for pause in WRITE_CHECK_PAUSES:
            await asyncio.sleep(pause)
            try:
                actual = (await self._async_read_now((name,), "write_unconfirmed"))[name]
            except HomeAssistantError as ex:  # also if the connection was lost: the value may have been applied
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="write_unconfirmed") from ex
            # the inverter keeps 32 bit floats, 0.2 comes back as 0.200000003
            if math.isclose(actual, value, rel_tol=1e-4, abs_tol=1e-4):
                return
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="write_not_applied",
            translation_placeholders={"wanted": show(value), "actual": show(actual)},
        )

    @callback
    def _handle_values(self, values: list[Value]) -> None:
        for value in values:
            if value.name == "inverter_sn" and self._is_foreign(str(value.value)):
                continue
            self.last_values[value.name] = value.value
            for future in self._fresh.pop(value.name, ()):
                if not future.done():
                    future.set_result(value.value)
            if value.name == "svnversion":
                self._update_firmware(str(value.value))
            elif value.name in PLANT_OBJECTS:
                self._check_plant(value.name, value.value)
            for listener in tuple(self._listeners.get(value.name, ())):
                try:
                    listener(value.value)
                except Exception:
                    # one broken entity must not cost the others their values (or stop the connection)
                    _LOGGER.exception("Error handling %s = %r", value.name, value.value)

    @callback
    def _is_foreign(self, serial: str) -> bool:
        """Note a serial number of another inverter: its responses may get mixed into the values.

        A normal response carries no sender, so the values cannot be told apart. The user gets a repair
        issue (not persistent: it shows up again after a restart only if the other inverter is still there).
        """
        if not self.entry.unique_id or serial == self.serial:
            return False
        if serial not in self.foreign_serials:
            self.foreign_serials.add(serial)
            _LOGGER.warning(
                "Responses of another inverter showed up on the connection to %s; values may be mixed up",
                self.entry.title,
            )
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                foreign_issue_id(self.entry),
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="foreign_inverter",
                translation_placeholders={"name": self.entry.title},
            )
        return True

    @callback
    def _check_plant(self, name: str, value: Any) -> None:
        """Keep a repair issue while the inverter is the master or a slave of a plant with several inverters.

        Network mode (``wifi.sockb_protocol``: 0 standalone, 1 master, 2 slave) and number of slaves
        (``net.n_descendants``) are judged together: a slave has no slaves either, so only both together
        tell a standalone inverter, and only then the issue is withdrawn.
        """
        try:
            self._plant_values[name] = int(value)
        except TypeError, ValueError, OverflowError:
            return
        mode = self._plant_values.get("wifi.sockb_protocol")
        slaves = self._plant_values.get("net.n_descendants")
        if mode == 2:
            role = "slave"
        elif mode == 1 or (slaves or 0) > 0:
            role = "master"
        elif mode == 0 and slaves == 0:
            role = None  # standalone
        else:
            # an answer is still missing, or the network mode is not known (any more): no writes until it is
            self.plant_known = False
            return
        self.plant_known = True
        if self.plant_role == role:
            return
        self.plant_role = role
        if role is None:
            _LOGGER.info("%s is no longer part of a plant with several inverters", self.entry.title)
            ir.async_delete_issue(self.hass, DOMAIN, plant_issue_id(self.entry))
            return
        _LOGGER.warning(
            "%s is the %s of a plant with several inverters; values may be mixed up", self.entry.title, role
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            plant_issue_id(self.entry),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"inverter_plant_{role}",
            translation_placeholders={"name": self.entry.title},
        )

    @callback
    def _update_firmware(self, version: str) -> None:
        registry = dr.async_get(self.hass)
        device = registry.async_get_device_by_identifier((DOMAIN, self.serial), self.entry.entry_id)
        if device and device.sw_version != version:
            registry.async_update_device(device.id, sw_version=version)
