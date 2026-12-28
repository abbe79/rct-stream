"""asyncio connection to the inverter: connect, request, read, decode, reconnect."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

from .const import (
    CHECK_INTERVAL,
    CONNECT_TIMEOUT,
    FREE_RETRIES,
    INFO_OBJECTS,
    KEEPALIVE_INTERVAL,
    MAX_AGE,
    MAX_RECONNECT_DELAY,
    MAX_RETRY_INTERVAL,
    PLANT_OBJECTS,
    PROBE_LISTEN,
    READ_TIMEOUT,
    RECONNECT_DELAY,
)
from .protocol import EVENT_LOG, StreamParser, Value, event_log_frame, read_frame, write_frame

_LOGGER = logging.getLogger(__name__)


def _system_local_time() -> float:
    now = time.time()
    return now + time.localtime(now).tm_gmtoff


class RctClient:
    """Keeps a connection to the inverter and hands every decoded value to ``on_values``.

    ``wanted()`` returns the objects to keep fresh as {name: maximum age in seconds}. It is evaluated
    on every check, so newly enabled entities are picked up at once.

    The inverter sends its responses to all connected clients, so values requested by other
    devices count as well. Only when an object got older than its maximum age, it is read once with
    READ. READ_PERIODICALLY is deliberately not used: its list holds at most 64 objects for the
    whole device, all clients share it, and in practice it is often full already (an object that
    did not make it into the list is answered once and never again, and a free slot taken here may
    be missing for another device later).

    An object that stays unanswered is asked again ``FREE_RETRIES`` times at its normal interval, then
    with the interval doubling each time, up to ``max_retry_interval``. Any value of it ends the backoff.

    The inverter closes connections that stayed silent from the client's side for about 5 minutes. When
    nothing was sent for ``keepalive_interval``, the serial number is read to keep the connection open.
    """

    def __init__(
        self,
        host: str,
        port: int,
        on_values: Callable[[list[Value]], None],
        *,
        wanted: Callable[[], Mapping[str, float]] = dict,
        on_connection: Callable[[bool], None] | None = None,
        reconnect_delay: float = RECONNECT_DELAY,
        max_reconnect_delay: float = MAX_RECONNECT_DELAY,
        read_timeout: float = READ_TIMEOUT,
        check_interval: float = CHECK_INTERVAL,
        max_retry_interval: float = MAX_RETRY_INTERVAL,
        keepalive_interval: float = KEEPALIVE_INTERVAL,
        initial_wait: float = MAX_AGE,
        local_time: Callable[[], float] = _system_local_time,
    ) -> None:
        self.host = host
        self.port = port
        self.parser = StreamParser()
        self.connected = False
        self.connections = 0
        self.requests_sent = 0
        self.last_seen: dict[str, float] = {}  # object name -> time.monotonic()
        self._last_requested: dict[str, float] = {}
        self.unanswered: dict[str, int] = {}  # object name -> requests without a value since
        self._on_values = on_values
        self._wanted = wanted
        self._on_connection = on_connection
        self._reconnect_delay = reconnect_delay
        self._max_reconnect_delay = max_reconnect_delay
        self._read_timeout = read_timeout
        self._check_interval = check_interval
        self._max_retry_interval = max_retry_interval
        self._keepalive_interval = keepalive_interval
        self._initial_wait = initial_wait
        self._local_time = local_time  # local time as if it were UTC, the way the inverter keeps it
        self._last_sent = 0.0  # time.monotonic() of the last write on the current connection
        # time.monotonic() of the last data received, or of the last request sent because nothing arrived
        self._quiet_since = 0.0
        self._writer: asyncio.StreamWriter | None = None  # while data arrives on the current connection

    async def run(self) -> None:
        """Connect and read forever, until cancelled."""
        delay = self._reconnect_delay
        failures = 0
        while True:
            error: Exception | None = None
            try:
                await self._session()
            except (OSError, TimeoutError) as ex:
                error = ex
            except Exception as ex:
                # Anything else (a bug, an unexpected exception from rctclient) must not end run():
                # the connection would be gone for good, without a word.
                error = ex
            finally:
                # Data arrived on this connection: it worked, however it ended.
                received = self.connected
                self._set_connected(False)
                self.parser.reset()
            unexpected = error is not None and not isinstance(error, (OSError, TimeoutError))
            # An unexpected error is likely to come back on the next connection (e.g. a frame the parser
            # cannot handle): back off and keep quiet as for a failed connect, even if data arrived.
            if received and not unexpected:
                if failures > 1:
                    _LOGGER.info("Connection to %s:%s works again", self.host, self.port)
                failures = 0
                delay = self._reconnect_delay
            else:
                delay = min(delay * 2, self._max_reconnect_delay)
            if error is None:
                _LOGGER.debug("Connection to %s:%s closed by the inverter", self.host, self.port)
            else:
                failures += 1
                # only the first failure in a row is worth a warning (an error if it is a bug)
                level = logging.DEBUG
                if failures == 1:
                    level = logging.ERROR if unexpected else logging.WARNING
                _LOGGER.log(
                    level,
                    "Connection to %s:%s failed: %s",
                    self.host,
                    self.port,
                    str(error) or type(error).__name__,
                    exc_info=error if unexpected else None,
                )
            await asyncio.sleep(delay)

    async def _session(self) -> None:
        """One connection, until the inverter closes it. ``connected`` is set once data arrived."""
        async with asyncio.timeout(CONNECT_TIMEOUT):
            reader, writer = await asyncio.open_connection(self.host, self.port)
        self.connections += 1
        # A new connection is a fresh chance: requests lost while the old one hung must not slow it down.
        self.unanswered.clear()
        poll_task: asyncio.Task | None = None
        poll_error: BaseException | None = None
        try:
            writer.write(b"".join(read_frame(name) for name in (*INFO_OBJECTS, *PLANT_OBJECTS)))
            await writer.drain()
            self._last_sent = self._quiet_since = time.monotonic()
            poll_task = asyncio.create_task(self._poll(writer), name="rct_stream poll")
            # Without its requests the connection would only live on the traffic of other clients: when the
            # poll task fails, closing the connection ends the read loop below, and its error is raised there.
            poll_task.add_done_callback(
                lambda task: None if task.cancelled() or not task.exception() else writer.close()
            )
            while True:
                async with asyncio.timeout(self._read_timeout):
                    data = await reader.read(4096)
                if not data:
                    break
                self._quiet_since = time.monotonic()
                if not self.connected:
                    self._writer = writer
                    self._set_connected(True)
                self._handle(data)
        finally:
            self._writer = None
            if poll_task:
                poll_task.cancel()
            writer.close()
            if poll_task:
                # not suppress(CancelledError) around "await poll_task": that would also swallow a cancel
                # of run() itself, which then reconnected forever (e.g. after an unload or reload)
                await asyncio.wait([poll_task])
                if not poll_task.cancelled():
                    poll_error = poll_task.exception()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        # only reached when the connection ended without an error of its own, which then comes first
        if poll_error is not None:
            raise poll_error

    async def write(self, name: str, value: Any) -> None:
        """Write one of the volatile settings in ``protocol.WRITABLE_OBJECTS`` and read it back at once.

        The new value reaches the entities through the stream like any other value. Raises
        ``ConnectionError`` while there is no working connection, ``ValueError`` for any other object.
        """
        frame = write_frame(name, value)
        writer = self._writer
        if writer is None or not self.connected:
            raise ConnectionError("not connected to the inverter")
        _LOGGER.info("Writing %s = %r", name, value)
        writer.write(frame + read_frame(name))
        await writer.drain()
        self._last_sent = time.monotonic()
        self.requests_sent += 2

    async def read(self, names: tuple[str, ...]) -> None:
        """Read ``names`` once, now; the values arrive through the stream like any other value.

        Raises ``ConnectionError`` while there is no working connection.
        """
        writer = self._writer
        if writer is None or not self.connected:
            raise ConnectionError("not connected to the inverter")
        writer.write(b"".join(read_frame(name) for name in names))
        await writer.drain()
        self._last_sent = time.monotonic()
        self.requests_sent += len(names)

    def _handle(self, data: bytes) -> None:
        values = self.parser.feed(data)
        if not values:
            return
        now = time.monotonic()
        for value in values:
            self.last_seen[value.name] = now
            if self.unanswered.pop(value.name, 0) > FREE_RETRIES:
                _LOGGER.debug("%s answered again, back to its normal interval", value.name)
        try:
            self._on_values(values)
        except Exception:
            # A bug in the consumer must not end run(): the connection would be gone for good.
            _LOGGER.exception("Error handling values from %s:%s", self.host, self.port)

    async def _poll(self, writer: asyncio.StreamWriter) -> None:
        # Give the traffic of the other clients a moment before asking for anything ourselves, but for rarely
        # read objects not their whole maximum age: ask for them after at most initial_wait.
        now = time.monotonic()
        self._last_requested = {
            name: now - max(0.0, max_age - self._initial_wait) for name, max_age in self._wanted().items()
        }
        while True:
            await asyncio.sleep(self._check_interval)
            now = time.monotonic()
            frames = self._due_requests(now)
            # Nothing arrived for half the read timeout: no other client is active and nothing of our own was
            # due, or it stays unanswered. Ask for something the inverter always answers, so that the read
            # timeout only ends connections that are really dead.
            quiet = now - self._quiet_since >= self._read_timeout / 2
            if quiet:
                self._quiet_since = now
            if quiet or (not frames and now - self._last_sent >= self._keepalive_interval):
                frames.append(read_frame(INFO_OBJECTS[0]))
                self.requests_sent += 1
            if frames:
                writer.write(b"".join(frames))
                await writer.drain()
                self._last_sent = now

    def _due_requests(self, now: float) -> list[bytes]:
        frames = []
        # slack, so a value arriving at a steady interval equal to its maximum age is not requested
        slack = min(0.5, self._check_interval / 2)
        for name, max_age in sorted(self._wanted().items()):
            if now - self.last_seen.get(name, float("-inf")) < max_age - slack:
                continue
            if now - self._last_requested.get(name, float("-inf")) < self._retry_interval(name, max_age):
                continue  # asked recently, the answer may still be on its way (or never comes)
            self._last_requested[name] = now
            self.unanswered[name] = self.unanswered.get(name, 0) + 1
            if self.unanswered[name] == FREE_RETRIES + 1:
                _LOGGER.debug("%s not answered %d times, asking ever more rarely", name, FREE_RETRIES)
            if name == EVENT_LOG:
                # an hour ahead: the clock of the inverter may be fast
                frames.append(event_log_frame(int(self._local_time()) + 3600))
            else:
                frames.append(read_frame(name))
        self.requests_sent += len(frames)
        return frames

    def _retry_interval(self, name: str, max_age: float) -> float:
        """How long to wait after the last request of ``name`` before asking again."""
        extra = self.unanswered.get(name, 0) - FREE_RETRIES
        if extra <= 0:
            return max_age
        # the exponent is capped, the counter of a never answered object grows without limit
        return min(max_age * 2 ** min(extra, 20), max(max_age, self._max_retry_interval))

    def _set_connected(self, connected: bool) -> None:
        if connected != self.connected:
            self.connected = connected
            if self._on_connection:
                try:
                    self._on_connection(connected)
                except Exception:
                    # like a bug in on_values: it must not end the session or run()
                    _LOGGER.exception("Error handling the connection state of %s:%s", self.host, self.port)


class MultipleInvertersError(ConnectionError):
    """Responses with more than one serial number arrived: it is unclear which inverter was asked."""

    def __init__(self, serials: set[str]) -> None:
        super().__init__(f"{len(serials)} different serial numbers received")
        self.serials = serials


async def async_probe(host: str, port: int) -> dict[str, str]:
    """Connect once and read the device info. Returns at least ``inverter_sn``.

    Responses carry no sender: in a plant with several inverters the stream may also hold the serial
    number of another inverter, and the first one is not necessarily that of the inverter asked. So the
    probe keeps listening for a moment after the first serial number and raises
    ``MultipleInvertersError`` if more than one arrived, instead of guessing.
    """
    info: dict[str, str] = {}
    serials: set[str] = set()
    parser = StreamParser()
    loop = asyncio.get_running_loop()
    async with asyncio.timeout(CONNECT_TIMEOUT):
        reader, writer = await asyncio.open_connection(host, port)
    try:
        writer.write(b"".join(read_frame(name) for name in INFO_OBJECTS))
        await writer.drain()
        deadline = loop.time() + CONNECT_TIMEOUT
        while (remaining := deadline - loop.time()) > 0:
            try:
                data = await asyncio.wait_for(reader.read(4096), remaining)
            except TimeoutError:
                break
            if not data:
                break
            for value in parser.feed(data):
                if value.name == "inverter_sn":
                    if not serials:
                        # the rest is nice to have, do not wait long for it (nor for further serial numbers)
                        deadline = min(deadline, loop.time() + PROBE_LISTEN)
                    serials.add(str(value.value))
                if value.name in INFO_OBJECTS and value.name not in info:
                    info[value.name] = str(value.value)
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
    if not serials:
        raise ConnectionError("no serial number received")
    if len(serials) > 1:
        raise MultipleInvertersError(serials)
    return info
