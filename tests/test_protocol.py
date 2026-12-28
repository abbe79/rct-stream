"""Stream parser tests (no Home Assistant needed)."""

from rctclient.frame import make_frame
from rctclient.types import Command, FrameType
from rctclient.utils import encode_value

from custom_components.rct_stream.protocol import EVENT_LOG, LogEntry, StreamParser, dump_record, object_info, read_dump

from .fake_inverter import event_log_response, request, response

SAMPLE_VALUES = {
    "inverter_sn": "TEST000000000",
    "battery.soc": 0.5,
    "g_sync.p_acc_lp": -1234.5,
    "dc_conv.dc_conv_struct[0].p_dc_lp": 2345.6,
    "dc_conv.dc_conv_struct[1].p_dc_lp": 1234.5,
    "g_sync.p_ac_load_sum_lp": 678.9,
    "energy.e_dc_total[0]": 16836812.0,
    "battery.cycles": 71,
    "fault[0].flt": 0,
} | {f"g_sync.u_l_rms[{i}]": 230.0 + i for i in range(3)}

SAMPLE = b"".join(response(name, value) for name, value in SAMPLE_VALUES.items())


def parse(chunks):
    parser = StreamParser()
    values = [value for chunk in chunks for value in parser.feed(chunk)]
    return values, parser


def test_clean_stream():
    values, parser = parse([SAMPLE])
    assert parser.stats.skipped == 0
    assert [v.name for v in values] == list(SAMPLE_VALUES)
    decoded = {v.name: v.value for v in values}
    assert decoded["inverter_sn"] == "TEST000000000"
    assert decoded["battery.cycles"] == 71
    assert abs(decoded["g_sync.p_acc_lp"] - -1234.5) < 0.01


def test_frames_split_across_reads():
    values, parser = parse([SAMPLE[i : i + 7] for i in range(0, len(SAMPLE), 7)])
    assert parser.stats.skipped == 0
    assert len(values) == len(SAMPLE_VALUES)


def test_corrupt_frame_costs_one_frame():
    corrupt = bytearray(SAMPLE)
    corrupt[len(response("inverter_sn", "TEST000000000")) + 8] ^= 0xFF  # payload of the second frame
    values, parser = parse([bytes(corrupt)])
    assert parser.stats.skipped == 1
    assert len(values) == len(SAMPLE_VALUES) - 1
    assert "battery.soc" not in {v.name for v in values}


def test_garbage_between_frames():
    values, parser = parse([b"\x00\x01+\xff\x02" + SAMPLE + b"++--+"])
    assert len(values) == len(SAMPLE_VALUES)


def test_stray_start_token_with_a_huge_length_costs_no_frames():
    """A "+" taken for a long frame swallows the following frames until it gives up: they are parsed again."""
    stream = b"+" + bytes([Command.LONG_RESPONSE]) + b"\x7f\xf0" + SAMPLE * 6
    values, parser = parse([stream[i : i + 7] for i in range(0, len(stream), 7)])
    assert parser.stats.last_skip_reason == "frame incomplete after many reads"
    assert len(values) == len(SAMPLE_VALUES) * 6


def test_requests_of_other_clients_are_ignored():
    stream = request(Command.READ, "battery.soc") + request(Command.READ_PERIODICALLY, "battery.soc") + SAMPLE
    values, parser = parse([stream])
    assert len(values) == len(SAMPLE_VALUES)
    assert parser.stats.frames == len(SAMPLE_VALUES) + 2


def test_plant_responses_are_ignored():
    """An answer to a PLANT_READ may come from another inverter of the plant: its value is not taken."""
    info = object_info("battery.soc")
    payload = encode_value(info.response_data_type, 0.9)
    plant = make_frame(Command.PLANT_RESPONSE, info.object_id, payload, address=0x12345678, frame_type=FrameType.PLANT)
    values, parser = parse([plant + SAMPLE])
    assert len(values) == len(SAMPLE_VALUES)
    assert {v.name: v.value for v in values}["battery.soc"] == 0.5
    assert parser.stats.plant_responses == 1


def test_reset_drops_partial_frame():
    parser = StreamParser()
    assert parser.feed(SAMPLE[:10]) == []
    parser.reset()
    assert len(parser.feed(SAMPLE)) == len(SAMPLE_VALUES)
    assert parser.stats.skipped == 0


def test_dump_roundtrip(tmp_path):
    path = tmp_path / "test.dump"
    path.write_bytes(dump_record(SAMPLE[:50], 1.0) + dump_record(SAMPLE[50:], 2.0))
    records = read_dump(str(path))
    assert [t for t, _ in records] == [1.0, 2.0]
    assert b"".join(data for _, data in records) == SAMPLE


def test_event_log_keeps_start_and_end_of_a_fault():
    end = (100, 0x6A60F377, 0x6A60F38D, 0x441F4D40, 0)
    start = (100, 0x6A60F377, 0, 0x441F4D40, 0)
    values, parser = parse([event_log_response(end, start, until=1), SAMPLE])
    assert values[0].name == EVENT_LOG
    assert values[0].value == [LogEntry(*end), LogEntry(*start)]
    assert [entry.last_time for entry in values[0].value] == [0x6A60F38D, 0x6A60F377]
    assert len(values) == 1 + len(SAMPLE_VALUES)


def test_broken_history_table_is_skipped():
    """The history asked for by another client, with a payload of a wrong length."""
    info = object_info("logger.day_egrid_load_log_ts")
    values, parser = parse([make_frame(Command.LONG_RESPONSE, info.object_id, b"\0" * 8), SAMPLE])
    assert len(values) == len(SAMPLE_VALUES)
    assert parser.stats.unknown_ids == {info.object_id}


def test_broken_event_log_is_skipped():
    frame = make_frame(Command.LONG_RESPONSE, object_info(EVENT_LOG).object_id, b"\0" * 10)
    values, parser = parse([frame, SAMPLE])
    assert len(values) == len(SAMPLE_VALUES)
    assert parser.stats.unknown_ids == {object_info(EVENT_LOG).object_id}
