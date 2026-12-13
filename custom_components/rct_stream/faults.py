"""Fault bits of the inverter.

The inverter reports faults as a 128 bit field in ``fault[0..3].flt`` (``fault[0]`` holds bits 0-31,
bit 0 of ``fault[0]`` is fault 0).
"""

from __future__ import annotations

from collections.abc import Sequence

# Fault index -> short English description.
# TODO: fill in from the protocol specification (own wording, the specification is not ours to copy).
FAULT_TEXTS: dict[int, str] = {}


def fault_text(index: int) -> str:
    return FAULT_TEXTS.get(index, f"Fault {index}")


def active_faults(words: Sequence[int]) -> list[tuple[int, str]]:
    """Active faults as (index, text), lowest index first."""
    return [
        (word_index * 32 + bit, fault_text(word_index * 32 + bit))
        for word_index, word in enumerate(words)
        for bit in range(32)
        if int(word) >> bit & 1
    ]
