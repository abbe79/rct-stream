"""Fault bit decoding."""

from custom_components.rct_stream.faults import FAULT_TEXTS, active_faults


def test_texts_cover_all_documented_faults():
    assert sorted(FAULT_TEXTS) == list(range(127))
    assert all(0 < len(text) <= 80 for text in FAULT_TEXTS.values())


def test_bit_positions():
    assert active_faults([0, 0, 0, 0]) == []
    assert [index for index, _ in active_faults([1, 0, 0, 0])] == [0]
    assert [index for index, _ in active_faults([1 << 31, 1, 0, 1 << 30])] == [31, 32, 126]


def test_undocumented_bit():
    assert active_faults([0, 0, 0, 1 << 31]) == [(127, "Unknown fault 127")]
