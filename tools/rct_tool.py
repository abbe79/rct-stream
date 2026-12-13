#!/usr/bin/env python3
"""Command line helper for rct_stream, works without Home Assistant.

    uv run tools/rct_tool.py record --host INVERTER --out FILE.dump   # record the raw stream
    uv run tools/rct_tool.py replay FILE.dump [--name battery.soc]    # print decoded values
    uv run tools/rct_tool.py stats FILE.dump                          # objects, counts, intervals

``record`` only listens by default. With ``--request NAME`` it also sends READ_PERIODICALLY for
NAME, which stays active on the inverter for all clients. Recordings contain serial numbers:
do not publish them.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import datetime
import importlib.util
import logging
import statistics
import sys
from pathlib import Path

# Load protocol.py from the integration without importing the package (which needs Home Assistant).
_PROTOCOL = Path(__file__).resolve().parent.parent / "custom_components" / "rct_stream" / "protocol.py"
_spec = importlib.util.spec_from_file_location("rct_stream_protocol", _PROTOCOL)
protocol = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = protocol
_spec.loader.exec_module(protocol)


async def record(host: str, port: int, out: str, requests: list[str], seconds: float | None) -> None:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 10)
    for name in requests:
        writer.write(protocol.read_periodically_frame(name))
    await writer.drain()
    parser = protocol.StreamParser()
    loop = asyncio.get_running_loop()
    end = None if seconds is None else loop.time() + seconds
    with open(out, "ab") as file:
        try:
            while end is None or loop.time() < end:
                data = await asyncio.wait_for(reader.read(4096), 35)
                if not data:
                    logging.info("connection closed by inverter")
                    break
                file.write(protocol.dump_record(data))
                file.flush()
                for value in parser.feed(data):
                    logging.debug("%s = %s", value.name, value.value)
        finally:
            writer.close()
            await writer.wait_closed()


def replay(path: str, names: set[str]) -> None:
    parser = protocol.StreamParser()
    for timestamp, data in protocol.read_dump(path):
        for value in parser.feed(data):
            if not names or value.name in names:
                print(f"{datetime.datetime.fromtimestamp(timestamp):%Y-%m-%d %H:%M:%S}  {value.name:50s} {value.value}")
    print_parser_stats(parser)


def stats(path: str) -> None:
    records = protocol.read_dump(path)
    if not records:
        print("empty recording")
        return
    parser = protocol.StreamParser()
    times: dict[str, list[float]] = collections.defaultdict(list)
    last = {}
    for timestamp, data in records:
        for value in parser.feed(data):
            times[value.name].append(timestamp)
            last[value.name] = value.value
    start, end = records[0][0], records[-1][0]
    gaps = [b[0] - a[0] for a, b in zip(records, records[1:], strict=False)]
    first, last_read = (datetime.datetime.fromtimestamp(t) for t in (start, end))
    print(f"{len(records)} reads from {first} to {last_read}")
    print(f"longest gap between reads: {max(gaps, default=0):.1f}s")
    print_parser_stats(parser)
    print(f"\n{'object':50s} {'count':>8s} {'median interval':>16s}  last value")
    for name, stamps in sorted(times.items(), key=lambda item: -len(item[1])):
        deltas = [b - a for a, b in zip(stamps, stamps[1:], strict=False) if b - a < 600]
        median = statistics.median(deltas) if deltas else 0
        print(f"{name:50s} {len(stamps):8d} {median:15.1f}s  {str(last[name])[:40]}")


def print_parser_stats(parser) -> None:
    s = parser.stats
    print(f"frames: {s.frames}, decoded values: {s.values}, skipped broken frames: {s.skipped}")
    if s.unknown_ids:
        print("undecodable ids: " + ", ".join(f"{oid:#010x}" for oid in sorted(s.unknown_ids)))


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    sub = args.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record", help="record the raw stream of the inverter to a file")
    rec.add_argument("--host", required=True)
    rec.add_argument("--port", type=int, default=8899)
    rec.add_argument("--out", required=True, metavar="FILE")
    rec.add_argument(
        "--request",
        action="append",
        default=[],
        metavar="NAME",
        help="send READ_PERIODICALLY for this object (affects all clients of the inverter)",
    )
    rec.add_argument("--seconds", type=float, help="stop after this many seconds (default: until disconnected)")
    rep = sub.add_parser("replay", help="print the values of a recording")
    rep.add_argument("file")
    rep.add_argument("--name", action="append", default=[], help="only this object (repeatable)")
    sta = sub.add_parser("stats", help="summarize a recording")
    sta.add_argument("file")
    ns = args.parse_args()
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=ns.log_level)

    if ns.command == "record":
        asyncio.run(record(ns.host, ns.port, ns.out, ns.request, ns.seconds))
    elif ns.command == "replay":
        replay(ns.file, set(ns.name))
    else:
        stats(ns.file)


if __name__ == "__main__":
    main()
