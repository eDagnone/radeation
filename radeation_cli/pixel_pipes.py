"""Experimental: disable or enable each group of 4 pixel pipes on some X800 to X1950 cards.

The GPU reads the start of the ROM at reset. Two bits there hold the number of pipe groups to turn off, and the GPU chooses
which. GB_PIPE_SELECT then holds the groups in use. To choose others, an edit adds a command table that writes this register.
docs/pixel-pipes.md lists the evidence.
"""
from __future__ import annotations

import re
from typing import NamedTuple

from .binary import Image
from .gcn_fields import Fields

KEY = 'unlocking/pixel_pipes'  # Each set bit is a disabled group.

# The offset of the number of groups to turn off, and the groups that the chip has. The number counts down from 4 groups, also on
# a chip with fewer. Chips whose BIOSes never turn off groups are left out.
_CHIPS = {'R430': (0x7a, 4), 'R480': (0x7a, 4), 'R520': (0x7c, 4), 'R580': (0x7c, 4), 'RV560': (0x7c, 3)}
_NAME = re.compile(rb'\0(' + '|'.join(_CHIPS).encode() + rb')\0PCI_EXPRESS\0')
# The low byte of GB_PIPE_SELECT for the groups in use: the logical number of each group, 2 bits each.
# Values posted by owners show all but those of 0b1010, 0b1100 and single groups.
_NUMBERS = {0b1111: 0xe4, 0b0111: 0x24, 0b1011: 0x84, 0b1101: 0x46, 0b1110: 0x48, 0b0011: 0x44, 0b0101: 0x50, 0b1001: 0x40,
            0b0110: 0x50, 0b1010: 0x40, 0b1100: 0x40}
# The groups that the GPU uses if the fuses turned off none, for each number of them.
_DEFAULT = {4: 0b1111, 3: 0b0111, 2: 0b0101, 1: 0b0001}

# ASIC_RegistersInit sets bit 18 of GB_PIPE_SELECT, and the GPU then chooses the groups. An edit calls the added table instead. It
# sets this bit first and then writes its own choice without it, as the BIOSes of X700 cards do.
_BIT = bytes.fromhex('0da50b1004')
_CALL = bytes.fromhex('37000052')  # SET_ATI_PORT 0, which changes nothing here, and CALL_TABLE
_SLOT = 9  # A command that none of these BIOSes have


def _table(groups: int) -> bytes:
    """Return the command table that selects these groups."""
    count = groups.bit_count()
    select = groups << 8 | _NUMBERS.get(groups, 0)
    return bytes.fromhex(
        '2a00 0101 04 00') + _BIT + bytes.fromhex(
        '0300000b10'  # WS[0] = GB_PIPE_SELECT
        '09050000f00300'  # Keep the number of groups (bits 12 and 13) and the groups that fuses turned off (14 to 17).
        f'3e050000{count - 1 << 4:02x}0000'
        '492900'  # Leave the GPU's choice if fuses changed it.
        f'5c0d0b1000f0{select.to_bytes(2, "little").hex()}5b')


class _Found(NamedTuple):
    """The disabled groups of a BIOS, and the offsets of what an edit changes."""
    disabled: int
    total: int
    number: int  # Number of groups to turn off
    code: int  # Code that writes GB_PIPE_SELECT
    table: int  # Added command table, or free space for it
    entry: int  # Directory entry of this command


def _find(data: bytes) -> _Found | None:
    match = _NAME.search(data, 0x80, 0x100)
    if not match:
        return None
    number, total = _CHIPS[match[1].decode()]
    count, every = 4 - (data[number] & 3), (1 << total) - 1
    image = Image(data, strict=False)
    start, code = image.command(2)
    directory = image.u16(image.header + 30)
    entry = directory + 4 + 2 * _SLOT
    if image.invalid_tables or entry + 2 > directory + image.u16(directory):
        return None
    table = image.u16(entry)
    old = _CALL + bytes([_SLOT]) if table else _BIT
    if code.count(old) != 1:
        return None
    if table:
        groups = data[table + 40] if table + 42 <= image.image_size else 0
        if not 0 < groups <= every or groups.bit_count() != count or data[table:table + 42] != _table(groups):
            return None
    else:
        table = max(item['offset'] + item['size'] for item in image.tables)
        table += table & 1
        if count > total or table + 42 > image.image_size or data[table:table + 42].strip(b'\xff'):
            return None
        groups = _DEFAULT[count]
    return _Found(every & ~groups, total, number, start + code.index(old), table, entry)


def append_field(data: bytes, fields: Fields) -> None:
    if found := _find(data):
        field = fields.add(KEY, 'Pixel pipes (experimental)', 'Disabled pixel pipes', found.number, 1, bits=found.total,
                           description='Each set bit is a group of 4 pixel pipes that the BIOS turns off.')
        field.update(value=found.disabled, maximum=(1 << found.total) - 2)


def write(data: bytes, result: bytearray, disabled: int) -> None:
    """Disable these groups."""
    found = _find(data)
    groups = (1 << found.total) - 1 & ~disabled
    count = groups.bit_count()
    result[found.number] = result[found.number] & 0xfc | 4 - count
    # Owners confirmed which groups the GPU uses if 3 or 4 stay on. Then the number is enough.
    simple = count > 2 and groups == _DEFAULT[count]
    for at, new in ((found.code, _BIT if simple else _CALL + bytes([_SLOT])),
                    (found.table, b'\xff' * 42 if simple else _table(groups)),
                    (found.entry, (0 if simple else found.table).to_bytes(2, 'little'))):
        result[at:at + len(new)] = new
