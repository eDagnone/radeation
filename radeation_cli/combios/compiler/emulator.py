"""Compare how two COMBIOS images behave in the emulator."""
from __future__ import annotations

from functools import partial

from ...compiler import emulator
from ...compiler.emulator import Card, Report, check_image, compare_cards
from ..decompile import decompile
from ..scripts import discover


def compare(old: bytes, new: bytes) -> Report:
    """Start both images, set every mode, and report each difference."""
    discover(old)  # It raises an error for another kind of file.
    buffer = next((table['offset'] for table in decompile(new)['tables'] if table['name'] == 'panel_timing_buffer'), None) \
        if emulator.Uc is not None and not check_image(old, new) else None
    return compare_cards(old, new, partial(Card, buffer=buffer))
