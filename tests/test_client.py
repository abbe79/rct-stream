"""Connection tests against the fake inverter (no Home Assistant needed)."""

import asyncio
import contextlib
import itertools
from unittest.mock import patch

import pytest
from rctclient.types import Command

from custom_components.rct_stream.client import MultipleInvertersError, RctClient, async_probe
from custom_components.rct_stream.protocol import EVENT_LOG, LogEntry

from .fake_inverter import FakeInverter, response

pytestmark = pytest.mark.usefixtures("socket_enabled")

VALUES = {
    "inverter_sn": "TEST000000000",
    "svnversion": "1.0",
    "android_description": "Roof",
    "battery.soc": 0.5,
    "g_sync.p_acc_lp": 100.0,
}


@pytest.fixture
async def inverter():
    fake = await FakeInverter(VALUES).start()
    yield fake
    await fake.stop()


async def wait_for(condition, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def running(client):
    task = asyncio.create_task(client.run())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_requests_and_values(inverter):
    received = {}
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: received.update({v.name: v.value for v in values}),
        wanted=lambda: {"battery.soc": 0.3},
        reconnect_delay=0.05,
        check_interval=0.05,
    )
    async with running(client):
        await wait_for(lambda: "battery.soc" in received and "inverter_sn" in received)
        assert client.connected
        await inverter.push("g_sync.p_acc_lp", -50.0)
        await wait_for(lambda: received.get("g_sync.p_acc_lp") == -50.0)
    assert inverter.requested(Command.READ_PERIODICALLY) == []
    assert set(inverter.requested(Command.READ)) == {
        "inverter_sn",
        "svnversion",
        "android_description",
        "wifi.sockb_protocol",
        "net.n_descendants",
        "battery.soc",
    }


async def test_reconnects_after_inverter_closes(inverter):
    states = []
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: None,
        on_connection=states.append,
        reconnect_delay=0.05,
    )
    async with running(client):
        await wait_for(lambda: client.connected)
        await inverter.disconnect_all()
        await wait_for(lambda: inverter.connections == 2 and client.connected)
    assert states[:3] == [True, False, True]
    # the device info is read again on every connection
    assert inverter.requested(Command.READ).count("inverter_sn") == 2


async def test_polls_only_missing_values(inverter):
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: None,
        wanted=lambda: {"g_sync.p_acc_lp": 0.2},
        reconnect_delay=0.05,
        check_interval=0.02,
    )
    async with running(client):
        await wait_for(lambda: inverter.requested(Command.READ).count("g_sync.p_acc_lp") >= 2)
        polls = inverter.requested(Command.READ).count("g_sync.p_acc_lp")
        # someone else's traffic brings the value often enough: no more polling
        for _ in range(10):
            await inverter.push("g_sync.p_acc_lp", 1.0)
            await asyncio.sleep(0.05)
        assert inverter.requested(Command.READ).count("g_sync.p_acc_lp") <= polls + 1


async def test_keepalive_when_others_keep_values_fresh(inverter):
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: None,
        wanted=lambda: {"g_sync.p_acc_lp": 0.2},
        reconnect_delay=0.05,
        check_interval=0.02,
        keepalive_interval=0.15,
    )
    async with running(client):
        await wait_for(lambda: client.connected)
        # someone else's traffic brings the wanted value: only the keepalive is sent
        for _ in range(25):
            await inverter.push("g_sync.p_acc_lp", 1.0)
            await asyncio.sleep(0.02)
    serials = inverter.requested(Command.READ).count("inverter_sn")
    assert 2 <= serials <= 6  # one on connect, then about every 0.15 s
    assert inverter.requested(Command.READ).count("g_sync.p_acc_lp") <= 1
    assert inverter.connections == 1


@pytest.mark.parametrize("wanted", [{"battery.soc": 0.6}, {"battery.soc": 0.6, "g_sync.u_l_rms[0]": 0.05}])
async def test_a_quiet_line_is_not_taken_for_a_dead_one(inverter, wanted):
    """Without other clients and fast sensors nothing arrives until the first request, after the read timeout.

    Neither may requests that stay unanswered (the second case) keep the client from checking the line.
    """
    values = []
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        values.extend,
        wanted=lambda: wanted,
        reconnect_delay=0.05,
        check_interval=0.02,
        read_timeout=0.4,
    )
    async with running(client):
        await wait_for(lambda: any(value.name == "battery.soc" for value in values))
    assert inverter.connections == 1


async def test_a_dead_line_is_still_dropped(inverter):
    """The inverter accepts the connection and answers once, then nothing any more."""
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: None,
        reconnect_delay=0.05,
        check_interval=0.02,
        read_timeout=0.3,
    )
    async with running(client):
        await wait_for(lambda: client.connected)
        inverter.values.clear()
        await wait_for(lambda: inverter.connections >= 2)


async def test_no_keepalive_while_polling(inverter):
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: None,
        wanted=lambda: {"g_sync.p_acc_lp": 0.05},
        reconnect_delay=0.05,
        check_interval=0.02,
        keepalive_interval=0.15,
    )
    async with running(client):
        await asyncio.sleep(0.5)
    assert inverter.requested(Command.READ).count("inverter_sn") == 1
    assert inverter.requested(Command.READ).count("g_sync.p_acc_lp") >= 3


async def test_rare_objects_are_asked_soon_after_connecting(inverter):
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: None,
        wanted=lambda: {"battery.soc": 30.0},
        reconnect_delay=0.05,
        check_interval=0.02,
        initial_wait=0.1,
    )
    async with running(client):
        # not after its maximum age of 30 s, but after the initial wait
        await wait_for(lambda: "battery.soc" in inverter.requested(Command.READ), timeout=1.0)


async def test_backoff_when_unreachable():
    client = RctClient("127.0.0.1", 1, lambda values: None, reconnect_delay=0.01, max_reconnect_delay=0.04)
    async with running(client):
        await asyncio.sleep(0.3)
        assert not client.connected


async def test_probe(inverter):
    info = await async_probe("127.0.0.1", inverter.port)
    assert info == {"inverter_sn": "TEST000000000", "svnversion": "1.0", "android_description": "Roof"}


async def test_probe_unreachable():
    with pytest.raises(OSError):
        await async_probe("127.0.0.1", 1)


async def test_error_in_consumer_keeps_the_connection(inverter, caplog):
    calls = []

    def broken(values):
        calls.append(values)
        raise ValueError("bug in an entity")

    client = RctClient("127.0.0.1", inverter.port, broken, reconnect_delay=0.05, check_interval=0.05)
    task = asyncio.create_task(client.run())
    try:
        await wait_for(lambda: calls)
        await inverter.push("g_sync.p_acc_lp", -50.0)
        await wait_for(lambda: len(calls) >= 2)
        assert not task.done()
        assert client.connected
        assert "Error handling values" in caplog.text
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def test_unanswered_object_is_asked_ever_more_rarely():
    client = RctClient("192.0.2.1", 8899, lambda values: None, wanted=lambda: {"g_sync.p_acc_lp": 5.0})
    asked = [t for t in range(0, 600) if client._due_requests(float(t))]
    # three retries at the normal interval, then 10, 20, 40, 80, 160 s, then every 300 s
    assert asked[:9] == [0, 5, 10, 15, 25, 45, 85, 165, 325]
    assert all(later - earlier == 300 for earlier, later in itertools.pairwise(asked[8:]))
    assert client.unanswered == {"g_sync.p_acc_lp": len(asked)}


def test_a_value_ends_the_backoff():
    client = RctClient("192.0.2.1", 8899, lambda values: None, wanted=lambda: {"g_sync.p_acc_lp": 5.0})
    for t in range(0, 100):
        client._due_requests(float(t))
    assert client.unanswered["g_sync.p_acc_lp"] > 3
    # a value arrives, e.g. requested by another client; it gets stale at the normal rate again
    with patch("time.monotonic", return_value=100.0):
        client._handle(response("g_sync.p_acc_lp", 1.0))
    assert client.unanswered == {}
    asked = [t for t in range(100, 160) if client._due_requests(float(t))]
    # normal interval again; still no answer to our own requests, so the backoff starts over
    assert asked == [105, 110, 115, 120, 130, 150]


def test_answered_objects_never_back_off():
    client = RctClient("192.0.2.1", 8899, lambda values: None, wanted=lambda: {"g_sync.p_acc_lp": 5.0})
    asked = []
    for t in range(0, 100):
        if client._due_requests(float(t)):
            asked.append(t)
            with patch("time.monotonic", return_value=float(t) + 0.2):
                client._handle(response("g_sync.p_acc_lp", 1.0))  # the inverter answers at once
    assert asked == list(range(0, 100, 5))
    assert client.unanswered == {}


async def test_reconnect_ends_the_backoff(inverter):
    """Requests lost on a hanging connection must not delay the values on the next one."""
    client = RctClient("127.0.0.1", inverter.port, lambda values: None, reconnect_delay=0.05, check_interval=0.05)
    client.unanswered["g_sync.p_acc_lp"] = 10
    task = asyncio.create_task(client.run())
    try:
        await wait_for(lambda: client.connected)
        assert client.unanswered == {}
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_probe_refuses_when_another_inverter_answers(inverter):
    """In a plant the stream may carry the serial number of another inverter: do not guess which is ours."""

    async def foreign_serial():
        await wait_for(lambda: inverter._writers)
        # a response to someone else's request, from another inverter (without changing the fake's own serial)
        inverter._writers[0].write(response("inverter_sn", "0065B4029999"))
        await inverter._writers[0].drain()

    with patch("custom_components.rct_stream.client.PROBE_LISTEN", 0.5):
        task = asyncio.create_task(foreign_serial())
        with pytest.raises(MultipleInvertersError) as err:
            await async_probe("127.0.0.1", inverter.port)
        await task
    assert err.value.serials == {"TEST000000000", "0065B4029999"}


async def test_probe_tolerates_the_own_serial_twice(inverter):
    async def own_serial_again():
        await wait_for(lambda: inverter._writers)
        await inverter.push("inverter_sn", "TEST000000000")

    with patch("custom_components.rct_stream.client.PROBE_LISTEN", 0.5):
        task = asyncio.create_task(own_serial_again())
        info = await async_probe("127.0.0.1", inverter.port)
        await task
    assert info["inverter_sn"] == "TEST000000000"


async def test_a_lost_working_connection_is_retried_at_once(inverter, caplog):
    """A connection that worked must not count as a failed attempt when it ends with an error later."""
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: None,
        reconnect_delay=0.05,
        max_reconnect_delay=5.0,
        read_timeout=0.2,  # the inverter answers the device info, then stays silent: a read timeout
        check_interval=10.0,
    )
    async with running(client):
        # with the delay doubling after every drop (0.1, 0.2, 0.4, 0.8 s) this takes more than 2 s
        await wait_for(lambda: inverter.connections >= 5, timeout=2.0)
    # every drop follows a working phase: each one is reported, none is hidden as a repeated failure
    assert caplog.text.count("failed: TimeoutError") >= 4


async def test_an_unexpected_error_does_not_end_the_reconnects(inverter, caplog):
    client = RctClient("127.0.0.1", inverter.port, lambda values: None, reconnect_delay=0.05)
    feed = client.parser.feed
    calls = []

    def broken_once(data):
        calls.append(data)
        if len(calls) == 1:
            raise RuntimeError("unexpected")
        return feed(data)

    client.parser.feed = broken_once
    async with running(client):
        await wait_for(lambda: inverter.connections >= 2 and client.connected)
    assert "RuntimeError: unexpected" in caplog.text
    assert any(record.levelname == "ERROR" for record in caplog.records)


async def test_an_error_in_the_connection_callback_keeps_the_connection(inverter, caplog):
    def broken(connected):
        raise ValueError("bug in the hub")

    client = RctClient("127.0.0.1", inverter.port, lambda values: None, on_connection=broken, reconnect_delay=0.05)
    async with running(client):
        await wait_for(lambda: client.connected)
        await asyncio.sleep(0.1)
        assert client.connected
        assert inverter.connections == 1
    assert "Error handling the connection state" in caplog.text


async def test_a_repeated_unexpected_error_backs_off(inverter, caplog):
    """A bug that hits every connection must not reconnect at full speed and log a traceback each time."""
    client = RctClient("127.0.0.1", inverter.port, lambda values: None, reconnect_delay=0.05, max_reconnect_delay=5.0)

    def broken(data):
        raise RuntimeError("unexpected")

    client.parser.feed = broken
    async with running(client):
        # the delay doubles (0.1, 0.2, 0.4 s): the 4th connection comes after about 0.7 s, not 0.15 s
        await wait_for(lambda: inverter.connections >= 2)
        started = asyncio.get_running_loop().time()
        await wait_for(lambda: inverter.connections >= 4)
        assert asyncio.get_running_loop().time() - started >= 0.5
    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert len(errors) == 1


async def test_a_cancel_while_a_connection_ends_stops_the_client(inverter):
    """A cancel (unload, reload) that comes while the poll task is being stopped must not be swallowed."""
    client = RctClient("127.0.0.1", inverter.port, lambda values: None, reconnect_delay=0.05)
    stopping = asyncio.Event()

    async def slow_to_stop(writer):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopping.set()
            await asyncio.sleep(0.2)
            raise

    client._poll = slow_to_stop
    task = asyncio.create_task(client.run())
    try:
        await wait_for(lambda: client.connected)
        await inverter.disconnect_all()
        async with asyncio.timeout(2):
            await stopping.wait()
        task.cancel()
        done, _ = await asyncio.wait([task], timeout=2)
        assert task in done
        assert task.cancelled()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.3)  # the slow poll task ends on its own


async def test_write_sends_write_then_read(inverter):
    received = {}
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: received.update({v.name: v.value for v in values}),
        reconnect_delay=0.05,
        check_interval=0.05,
    )
    with pytest.raises(ConnectionError):
        await client.write("power_mng.soc_min", 0.2)
    async with running(client):
        await wait_for(lambda: client.connected)
        await client.write("power_mng.soc_min", 0.25)
        await wait_for(lambda: "power_mng.soc_min" in received)
    assert received["power_mng.soc_min"] == pytest.approx(0.25)
    commands = [(cmd, name) for cmd, name in inverter.requests if name == "power_mng.soc_min"]
    assert commands == [(Command.WRITE, "power_mng.soc_min"), (Command.READ, "power_mng.soc_min")]
    with pytest.raises(ValueError):
        await client.write("com_service", 5)


async def test_an_error_in_the_poll_task_ends_the_connection_and_is_logged(inverter, caplog):
    """A failed poll task must not leave the connection running without requests, nor vanish without a word."""
    calls = []

    def wanted():
        calls.append(None)
        if len(calls) == 1:
            raise RuntimeError("bug in wanted")
        return {}

    client = RctClient(
        "127.0.0.1", inverter.port, lambda values: None, wanted=wanted, reconnect_delay=0.05, check_interval=0.05
    )
    async with running(client):
        await wait_for(lambda: inverter.connections >= 2 and client.connected)
    assert "RuntimeError: bug in wanted" in caplog.text
    assert any(record.levelname == "ERROR" for record in caplog.records)


async def test_read_now(inverter):
    client = RctClient("127.0.0.1", inverter.port, lambda values: None, reconnect_delay=0.05, check_interval=10.0)
    with pytest.raises(ConnectionError):
        await client.read(("battery.soc",))
    async with running(client):
        await wait_for(lambda: client.connected)
        await client.read(("battery.soc",))
        await wait_for(lambda: "battery.soc" in inverter.requested(Command.READ), timeout=1.0)


async def test_event_log_is_queried_with_a_time(inverter):
    inverter.event_log = [(118, 1000, 1010, 0, 0)]
    received = {}
    client = RctClient(
        "127.0.0.1",
        inverter.port,
        lambda values: received.update({v.name: v.value for v in values}),
        wanted=lambda: {EVENT_LOG: 0.1},
        check_interval=0.05,
        local_time=lambda: 5000.7,
    )
    async with running(client):
        await wait_for(lambda: EVENT_LOG in received)
    assert received[EVENT_LOG] == [LogEntry(118, 1000, 1010, 0, 0)]
    assert set(inverter.event_log_queries) == {8600}  # an hour ahead
    assert set(inverter.requested(Command.WRITE)) == {EVENT_LOG}
    assert EVENT_LOG not in inverter.requested(Command.READ)
