"""Stream parser for the RCT Power serial protocol, built on rctclient.

This module must not import Home Assistant: the command line tool in ``tools/``
loads it directly from its file.
"""

from __future__ import annotations

import logging
import math
import struct
import time
from dataclasses import dataclass, field
from typing import Any

from rctclient.exceptions import FrameCRCMismatch, FrameLengthExceeded, InvalidCommand, RctClientException
from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY, ObjectInfo
from rctclient.types import Command, DataType, ObjectGroup
from rctclient.utils import decode_value, encode_value

_LOGGER = logging.getLogger(__name__)

# Objects the RCT Power app uses that neither rctclient nor the protocol specification know. Unless
# noted otherwise, their meaning was found by recording the app's traffic and changing the setting in the app,
# not taken from documentation.
# The names are made up: the prefix "rct_stream." marks them as not official.
MAX_LOAD_DISCHARGE_POWER = "rct_stream.max_load_discharge_power"
# Counterpart of "power_mng.calib_charge_power". The id comes from github.com/mastertryce/rct-power-control.
CALIBRATION_DISCHARGE_POWER = "rct_stream.calibration_discharge_power"
EXTRA_OBJECTS: dict[str, ObjectInfo] = {
    info.name: info
    for info in (
        # "Max. ins Last Batterie Entladeleistung [W]" in the app. The name suggests a cap on the battery power
        # covering the house load, but on a DC 10.0 the battery delivered over 6 kW with 3000 W set: effect unknown.
        # Not p_rec_lim[0] either: that one caps the whole AC output, PV included.
        ObjectInfo(
            ObjectGroup.POWER_MNG,
            0x9AF45866,
            0,
            MAX_LOAD_DISCHARGE_POWER,
            DataType.FLOAT,
            description="Max. battery discharge power to the house load according to the app, effect unknown",
            unit="W",
        ),
        ObjectInfo(
            ObjectGroup.POWER_MNG,
            0xB53DA92D,
            0,
            CALIBRATION_DISCHARGE_POWER,
            DataType.FLOAT,
            description="Battery discharge power at calibration",
            unit="W",
        ),
    )
}
_EXTRA_BY_ID: dict[int, ObjectInfo] = {info.object_id: info for info in EXTRA_OBJECTS.values()}


def object_info(name: str) -> ObjectInfo:
    """Registry entry for a name (rctclient or EXTRA_OBJECTS), raises KeyError for unknown names."""
    if (info := EXTRA_OBJECTS.get(name)) is not None:
        return info
    return REGISTRY.get_by_name(name)


def object_info_by_id(oid: int) -> ObjectInfo:
    """Registry entry for an object id (rctclient or EXTRA_OBJECTS), raises KeyError for unknown ids."""
    if (info := _EXTRA_BY_ID.get(oid)) is not None:
        return info
    return REGISTRY.get_by_id(oid)


# A frame that stays incomplete over this many reads is dropped (garbage length field).
MAX_INCOMPLETE_FEEDS = 100
START_TOKEN = b"+"


@dataclass(slots=True)
class Value:
    """A decoded response from the inverter."""

    object_id: int
    name: str
    value: Any


@dataclass(slots=True)
class ParserStats:
    """Counters for diagnostics and the periodic log summary."""

    frames: int = 0
    values: int = 0
    skipped: int = 0
    last_skip_reason: str = ""
    plant_responses: int = 0  # answers of plant requests, ignored (see StreamParser._decode)
    unknown_ids: set[int] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class LogEntry:
    """An entry of the inverter's event log, five raw 32 bit words.

    ``entry_type`` is a fault number (see faults.py). A fault has an entry for its start (``word2`` is 0) and
    one for its end (``word2`` is the end time), both with the start as ``timestamp``. A changed parameter
    (``PARAMETER_CHANGED``) has a single entry: object id, old and new raw value. Times are local time stored
    as if it were UTC, like ``flash_rtc.time_stamp``.
    """

    entry_type: int
    timestamp: int
    word2: int
    word3: int
    word4: int

    @property
    def last_time(self) -> int:
        """When the entry was written: the end of a fault, or else its start."""
        return self.timestamp if self.entry_type == PARAMETER_CHANGED else max(self.timestamp, self.word2)


PARAMETER_CHANGED = 115
_LOG_ENTRY = struct.Struct(">5I")


def decode_event_log(data: bytes) -> list[LogEntry]:
    """Entries of an answer to ``event_log_frame``: the time asked for, then 20 bytes per entry.

    rctclient's decoder is not used: it keeps one entry per timestamp, so it loses the start or the end of a
    fault, and it checks the length with ``assert``.
    """
    if len(data) < 4 or (len(data) - 4) % _LOG_ENTRY.size:
        raise ValueError(f"event log of {len(data)} bytes")
    return [LogEntry(*words) for words in _LOG_ENTRY.iter_unpack(data[4:])]


class StreamParser:
    """Turns raw bytes from the inverter into decoded values.

    The inverter sends responses to every connected client, so the stream also contains answers to
    requests of other clients (and occasionally their requests). Only responses are decoded.
    """

    def __init__(self) -> None:
        self.stats = ParserStats()
        self._frame = ReceiveFrame()
        self._pending = bytearray()  # bytes consumed by the current, incomplete frame
        self._incomplete_feeds = 0

    def reset(self) -> None:
        """Drop a partially received frame, e.g. after a reconnect."""
        self._frame = ReceiveFrame()
        self._pending.clear()
        self._incomplete_feeds = 0

    def feed(self, data: bytes) -> list[Value]:
        """Consume bytes and return the values of all frames completed by them."""
        values: list[Value] = []
        while data:
            before = self._frame.consumed_bytes
            try:
                consumed = self._frame.consume(data)
            except (FrameCRCMismatch, FrameLengthExceeded, InvalidCommand) as ex:
                data = self._resync(data, ex.consumed_bytes, str(ex) or type(ex).__name__)
                continue
            except struct.error as ex:
                # Not expected with a fresh ReceiveFrame per frame (it happens when a frame object is
                # reused after an error), kept as a safety net so a parser bug cannot stop the stream.
                data = self._resync(data, self._frame.consumed_bytes - before, f"broken header: {ex}")
                continue
            self._pending += data[:consumed]
            data = data[consumed:]
            if self._frame.complete():
                self.stats.frames += 1
                if (value := self._decode(self._frame)) is not None:
                    values.append(value)
                self._frame = ReceiveFrame()
                self._pending.clear()
                self._incomplete_feeds = 0

        if START_TOKEN in self._pending:
            # A frame split across two reads is normal, but not across a hundred.
            self._incomplete_feeds += 1
            if self._incomplete_feeds > MAX_INCOMPLETE_FEEDS:
                # e.g. a stray start token taken for a frame with a huge length: the bytes it swallowed may
                # hold complete frames, so they are parsed again from after that start token (like _resync)
                self._skip("frame incomplete after many reads")
                swallowed = bytes(self._pending)
                self.reset()
                values += self.feed(swallowed[swallowed.find(START_TOKEN) + 1 :])
        else:
            # only bytes before a start token so far, nothing worth keeping
            self._pending.clear()
        return values

    def _resync(self, data: bytes, consumed: int, reason: str) -> bytes:
        """Drop the broken frame and continue right after its start token.

        The bytes the broken frame swallowed may contain complete frames (e.g. when a stray start
        token was taken for the beginning of a frame), so they are parsed again.
        """
        self._skip(reason)
        broken = bytes(self._pending) + data[:consumed]
        rest = data[consumed:]
        self._frame = ReceiveFrame()
        self._pending.clear()
        start = broken.find(START_TOKEN)
        if start >= 0:
            return broken[start + 1 :] + rest
        # cannot happen with a frame that started at a start token, but never loop without progress
        return rest if consumed else data[1:]

    def _skip(self, reason: str) -> None:
        self.stats.skipped += 1
        self.stats.last_skip_reason = reason
        _LOGGER.debug("Skipping frame: %s", reason)

    def _decode(self, frame: ReceiveFrame) -> Value | None:
        if not Command.is_response(frame.command):
            # requests of other clients (READ, WRITE, READ_PERIODICALLY) carry no reading
            return None
        if Command.is_plant(frame.command):
            # The answer to a PLANT_READ, e.g. of the RCT app asking a slave through the master: it may come
            # from another inverter of the plant, and its value must not pass for one of the inverter asked.
            self.stats.plant_responses += 1
            return None
        try:
            info = object_info_by_id(frame.id)
            if info.response_data_type == DataType.EVENT_TABLE:
                value = decode_event_log(frame.data)
            else:
                value = decode_value(info.response_data_type, frame.data)
        except (RctClientException, KeyError, struct.error, ValueError, AssertionError) as ex:
            # AssertionError: rctclient checks the length of history and event tables with assert
            if frame.id not in self.stats.unknown_ids:
                self.stats.unknown_ids.add(frame.id)
                _LOGGER.debug("Cannot decode id %#010x (%r), ignoring it from now on", frame.id, ex)
            return None
        self.stats.values += 1
        return Value(frame.id, info.name, value)


def object_id(name: str) -> int:
    """Object id for a registry name, raises KeyError for unknown names."""
    return object_info(name).object_id


def read_frame(name: str) -> bytes:
    """READ request for one object."""
    return make_frame(command=Command.READ, id=object_id(name))


# The only objects this integration may ever write. All of them are volatile settings: the inverter keeps
# them in RAM and falls back to the values in its flash after a restart. The integration never writes
# com_service (5 would store the RAM values in flash) or pas.period, and never anything else.
WRITABLE_OBJECTS: frozenset[str] = frozenset(
    {
        "power_mng.soc_min",
        "power_mng.soc_max",
        "power_mng.soc_min_island",
        "power_mng.soc_charge",
        "power_mng.soc_charge_power",
        "power_mng.soc_strategy",
        "power_mng.soc_target_set",
        MAX_LOAD_DISCHARGE_POWER,
    }
)


def write_frame(name: str, value: Any) -> bytes:
    """WRITE request for one of the WRITABLE_OBJECTS, raises ValueError for any other object and for NaN."""
    if name not in WRITABLE_OBJECTS:
        raise ValueError(f"{name} must not be written")
    if not math.isfinite(value):
        raise ValueError(f"{value} must not be written to {name}")
    info = object_info(name)
    return make_frame(command=Command.WRITE, id=info.object_id, payload=encode_value(info.request_data_type, value))


EVENT_LOG = "logger.error_log_time_stamp"


def event_log_frame(until: int) -> bytes:
    """Request for the newest entries of the event log up to ``until`` (local time as if it were UTC).

    The protocol has no READ for it: the time is sent with a WRITE and the answer is the log. It is a query,
    not a setting, and the only WRITE that is sent without the option "allow write access". The object is
    fixed here and not in WRITABLE_OBJECTS, so ``write_frame`` refuses it.
    """
    return make_frame(command=Command.WRITE, id=object_id(EVENT_LOG), payload=encode_value(DataType.INT32, until))


def read_periodically_frame(name: str) -> bytes:
    """READ_PERIODICALLY request: the inverter answers at once and then every ``pas.period`` seconds."""
    return make_frame(command=Command.READ_PERIODICALLY, id=object_id(name))


# --- recordings -------------------------------------------------------------------------------------
# A dump file is a sequence of records: time (float64), length (uint32), data, all big-endian.
# The format is shared with the former rct2mqtt script.

DUMP_HEADER = struct.Struct(">dI")


def dump_record(data: bytes, timestamp: float | None = None) -> bytes:
    """One record of a dump file."""
    return DUMP_HEADER.pack(time.time() if timestamp is None else timestamp, len(data)) + data


def read_dump(path: str) -> list[tuple[float, bytes]]:
    """All records of a dump file as (timestamp, data)."""
    records = []
    with open(path, "rb") as file:
        while len(header := file.read(DUMP_HEADER.size)) == DUMP_HEADER.size:
            timestamp, length = DUMP_HEADER.unpack(header)
            records.append((timestamp, file.read(length)))
    return records
