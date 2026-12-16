"""Bits of the battery status words."""

import pytest

from custom_components.rct_stream.battery import battery_status_flags


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, []),
        (8, ["calibration_high"]),  # charging to full in a calibration ("Laden (kalibrieren)")
        (264, ["calibration_high", "full"]),
        (65544, ["calibration_high", "bit_16"]),  # first, slow part of a calibration ("Laden (justieren)")
        (1024 | 2048, ["calibration_low", "balancing"]),
        (-(1 << 31), ["bit_31"]),  # int32 with the sign bit set
    ],
)
def test_flags(value: int, expected: list[str]) -> None:
    assert battery_status_flags(value) == expected
