"""A minimal fake inverter for tests: answers READ and READ_PERIODICALLY with the configured values, applies WRITE."""

from __future__ import annotations

import asyncio
import contextlib
import struct
from typing import Any

from rctclient.exceptions import RctClientException
from rctclient.frame import ReceiveFrame, make_frame
from rctclient.types import Command
from rctclient.utils import decode_value, encode_value

from custom_components.rct_stream.protocol import EVENT_LOG, object_info, object_info_by_id


def response(name: str, value: Any) -> bytes:
    """A RESPONSE frame as the inverter would send it."""
    info = object_info(name)
    return make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, value))


def request(command: Command, name: str) -> bytes:
    return make_frame(command, object_info(name).object_id)


def event_log_response(*entries: tuple[int, int, int, int, int], until: int = 0) -> bytes:
    """The answer to an event log query, entries as raw words."""
    payload = struct.pack(">I", until) + b"".join(struct.pack(">5I", *entry) for entry in entries)
    return make_frame(Command.LONG_RESPONSE, object_info(EVENT_LOG).object_id, payload)


class FakeInverter:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = dict(values)
        self.requests: list[tuple[Command, str]] = []
        self.event_log: list[tuple[int, int, int, int, int]] = []
        self.event_log_queries: list[int] = []
        self.connections = 0
        self._writers: list[asyncio.StreamWriter] = []
        self._server: asyncio.Server | None = None
        self.port = 0

    async def start(self) -> FakeInverter:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        await self.disconnect_all()
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def disconnect_all(self) -> None:
        for writer in list(self._writers):
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        self._writers.clear()

    async def push(self, name: str, value: Any) -> None:
        """Send a value to all connections (like a response to someone else's request)."""
        self.values[name] = value
        for writer in self._writers:
            writer.write(response(name, value))
            await writer.drain()

    def requested(self, command: Command) -> list[str]:
        return [name for cmd, name in self.requests if cmd == command]

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.append(writer)
        frame = ReceiveFrame()
        try:
            while data := await reader.read(4096):
                while data:
                    try:
                        consumed = frame.consume(data)
                    except RctClientException:
                        frame = ReceiveFrame()
                        data = data[1:]
                        continue
                    data = data[consumed:]
                    if frame.complete():
                        info = object_info_by_id(frame.id)
                        name = info.name
                        self.requests.append((frame.command, name))
                        if frame.command == Command.WRITE and name == EVENT_LOG:
                            until = decode_value(info.request_data_type, frame.data)
                            self.event_log_queries.append(until)
                            writer.write(event_log_response(*self.event_log, until=until))
                            await writer.drain()
                        elif frame.command == Command.WRITE:
                            self.values[name] = decode_value(info.request_data_type, frame.data)
                        if name in self.values:
                            writer.write(response(name, self.values[name]))
                            await writer.drain()
                        frame = ReceiveFrame()
        except ConnectionError, OSError:
            pass
        finally:
            if writer in self._writers:
                self._writers.remove(writer)
            writer.close()
