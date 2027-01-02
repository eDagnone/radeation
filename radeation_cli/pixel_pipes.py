"""Experimental: how many pixel pipes the BIOS turns off on some X800 to X1950 cards.

The GPU reads the start of the ROM at reset. Two bits there hold the number of pipe groups to turn off.
docs/pixel-pipes.md lists the evidence.
"""
from __future__ import annotations

from collections.abc import Mapping
import re

from .gcn_fields import Fields

KEY = 'experimental/pixel_pipes'

# The offset of the value, and the pixel pipes that the chip has. Chips without a limit to remove are left out.
_CHIPS = {'R430': (0x7a, 16), 'R480': (0x7a, 16), 'R520': (0x7c, 16), 'R580': (0x7c, 16), 'RV560': (0x7c, 12)}
_NAME = re.compile(rb'\0(' + '|'.join(_CHIPS).encode() + rb')\0PCI_EXPRESS\0')


def chip(data: bytes) -> str | None:
    """Return the chip name in the BIOS if its pixel pipes can be changed."""
    match = _NAME.search(data, 0x80, 0x100)
    return match[1].decode() if match else None


def pipes(value: int) -> int:
    """Return the number of pipes that a value leaves on. It counts down from 16, also on a chip with fewer."""
    return 16 - 4 * value


def append_field(data: bytes, fields: Fields) -> None:
    name = chip(data)
    if name is None:
        return
    offset, total = _CHIPS[name]
    field = fields.add(KEY, 'Pixel pipes (experimental)', 'Pixel pipes', offset, 1, bits=2,
                       description=f'The BIOS turns off the other pipes. The chip has {total}.')
    field['allowed_values'] = [value for value in range(4) if pipes(value) <= total]
    field['choices'] = [dict(value=value, label=f'{pipes(value)} pipes') for value in field['allowed_values']]


def offers(field: Mapping) -> list[int]:
    """Return the value of a BIOS, then those that leave more pipes on. field must hold the source value."""
    return [value for value in reversed(field['allowed_values']) if value <= field['value']]
