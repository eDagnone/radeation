"""The CRT controller and the clock selection of the EGA Wonder family, in the video parameter records of IBM's EGA.

Unlike that of a VGA, this CRT controller counts to other totals and has vertical values of 9 bits. Blanking and the
horizontal sync pulse end at the first count with the same 5 bits. This can be in the next line or frame, whose count
starts at 0. vga_modes.py finds the records and has the fields that VGA cards share.
"""
from ..binary import BiosError

SEQUENCER, MAP_MASK, MISC, CRTC = 5, 6, 9, 10  # Offsets in a record. Those of VGA cards have the same layout.
MINIMUM_LINE_RATE = 15  # kHz. CGA monitors and televisions use 15.7 kHz.
SYNC_WRAP = 7  # Characters of the next line that the horizontal sync pulse reaches in ATI's modes
TOTAL_BASE = 2  # The total registers store 2 less.


def horizontal_total(entry) -> int:
    return entry[CRTC] + TOTAL_BASE


def vertical(entry, register: int, bit8: int) -> int:
    return entry[CRTC + register] | (entry[CRTC + 7] >> bit8 & 1) << 8


def set_vertical(entry: bytearray, value: int, register: int, bit8: int) -> None:
    entry[CRTC + register] = value & 255
    entry[CRTC + 7] = entry[CRTC + 7] & ~(1 << bit8) | (value >> 8 & 1) << bit8


def _rows(entry) -> tuple[int, int]:
    """Return the number of lines of the text rows, and the number that the CRT controller counts."""
    return (entry[1] + 1) * entry[2], vertical(entry, 0x12, 1) + 1


def interlaced(entry) -> bool:
    """In interlaced modes, the CRT controller counts the lines of one field: half of those of the text rows."""
    rows, active = _rows(entry)
    return not entry[CRTC + 0x17] & 4 and rows == 2 * active


def lines(entry) -> int:
    """Return the number of lines for each that the CRT controller counts."""
    rows, active = _rows(entry)
    # Some double-scanned modes already have the doubled number of lines.
    doubled = entry[CRTC + 0x17] & 0x10 and rows == active
    return 2 if entry[CRTC + 0x17] & 4 or interlaced(entry) or doubled else 1


def has_clock(entry) -> bool:
    return not entry[SEQUENCER] & 0x60  # No BIOS uses these bits.


def selection(entry) -> int:
    """Return the index of the clock in EGA_CLOCKS."""
    return entry[MAP_MASK] >> 3 & 16 | entry[SEQUENCER] >> 4 & 8 | entry[SEQUENCER] >> 2 & 4 | entry[MISC] >> 2 & 3


def options(entry, frequencies) -> dict[int, bytes]:
    """Map the index of each selectable clock to the record that selects it."""
    result = {}
    for index, frequency in enumerate(frequencies):
        # On the later cards, fast modes have bit 4. Only those with 40 columns use 25.175 MHz without it.
        if frequency and not (index == 2 and frequencies[6] and not entry[SEQUENCER] & 8):
            record = bytearray(entry)
            record[MAP_MASK] = entry[MAP_MASK] & 127 | (index & 16) << 3
            record[SEQUENCER] = entry[SEQUENCER] & 0x6f | (index & 8) << 4 | (index & 4) << 2
            record[MISC] = entry[MISC] & ~0x0c | (index & 3) << 2
            result[index] = bytes(record)
    return result


def _length(start: int, end: int, total: int) -> int:
    """Return the distance from a start to the first later count whose 5 bits match the end."""
    length = (end - start & 31) or 32
    return length if start + length < total else total - start + (end & 31)


def _end(start: int, length: int, total: int) -> int:
    return (start + length - (total if start + length >= total else 0)) & 31


def sync_width(entry) -> int:
    """Return the length of the horizontal sync pulse in characters."""
    return _length(entry[CRTC + 4], entry[CRTC + 5], horizontal_total(entry))


def set_horizontal_sync(entry: bytearray, start: int, width: int, path: str) -> None:
    entry[CRTC + 4] = start
    entry[CRTC + 5] = entry[CRTC + 5] & ~31 | _end(start, width, horizontal_total(entry))
    if sync_width(entry) != width:
        raise BiosError(f'{path}.h_sync_width: The CRT controller cannot end a pulse of this width there')


def set_totals(entry: bytearray, horizontal: int, vertical_total: int, path: str) -> None:
    """Write the totals. Keep the distance from the end of blanking to the end of the line or frame, if 5 bits allow it.

    Otherwise, blanking ends at the last possible count before that point.
    """
    for key, start, register, old, total in (
            ('h_total', entry[CRTC + 2], 3, horizontal_total(entry), horizontal),
            ('v_total', vertical(entry, 0x15, 3), 0x16, vertical(entry, 6, 0) + TOTAL_BASE, vertical_total)):
        if total == old:
            continue
        if start >= total:
            raise BiosError(f'{path}.{key}: The blanking must start within the total')
        length = max(_length(start, entry[CRTC + register], old) + total - old, 1)
        while _length(start, _end(start, length, total), total) != length:
            length -= 1
        entry[CRTC + register] = entry[CRTC + register] & ~31 | _end(start, length, total)
    entry[CRTC] = horizontal - TOTAL_BASE
    set_vertical(entry, vertical_total - TOTAL_BASE, 6, 0)
