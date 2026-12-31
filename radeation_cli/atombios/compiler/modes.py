"""Add VBE display modes to an ATOMBIOS image. docs/atombios.md describes the tables."""
from __future__ import annotations

from collections.abc import Sequence
import re

from ...binary import BiosError, Image
from ...combios.compiler import modes as combios
from ...combios.compiler.modes import DVI_CLOCK, Mode
from .emulator import Report, compare, makes_panel_modes
from .source import TIMINGS, compile_source, write

DEPTHS = {8: 0x02, 15: 0x06, 16: 0x16, 32: 0x0a}  # Bits per pixel, and their number in the BIOS
DIGITS = {8: 3, 15: 4, 16: 5, 32: 6}  # The last digit of the VBE mode numbers
LARGEST = 2048, 1536  # The BIOS only clears 12 MB of the memory.
ROWS, LUT = 'StandardVESA_Timing', 'VESA_ToInternalModeLUT'
PLACES = {ROWS: '0xa', LUT: '0x1e'}  # In the directory
GROUPS = 0x1f0, 0x1a0, 0x1f8, 0x1a8, 0x1c0, 0x1c8  # VBE mode numbers without the last digit
TIMING_MODES = range(0xf0, 0xff)
# How the code finds a table and the number of its rows
SEARCH = (r'(?m)^  si = &atom_header\+0x20;\n  si = u16 ds:\[si\];\n  si = u16 ds:\[si\+(?P<table>%s)\];\n'
          r'(?:(?:  si \+= 4;\n)(?:  ah = dh;\n)?  (?:cx|di) = (?P<count>\w+);)?')
PANEL_LIMIT = 13500  # 10 kHz. Older BIOSes replace the resolution of a digital monitor if it needs more.
LIMIT = rf'(if \(ax <= ){PANEL_LIMIT:#x}\)'


def parse_mode(text: str) -> Mode:
    return combios.parse_mode(text, LARGEST)


def parse_depths(text: str) -> list[int]:
    return combios.parse_depths(text, DEPTHS)


def _known_depths(lut: list[dict[str, int]]) -> list[int]:
    return [depth for depth, code in DEPTHS.items() if any(row['depth'] == code for row in lut)]


def check_modes(old: bytes, new: bytes, modes: Sequence[Mode], depths: Sequence[int]) -> Report:
    return combios.check_modes(old, new, modes, depths or _known_depths(_Source(old).rows(LUT, 3)), compare)


class _Source(combios._Source):
    def __init__(self, data: bytes) -> None:
        self.text = write(data)

    def rows(self, name: str, size: int) -> list[dict[str, int]]:
        """Return the rows of a table with so many values in each."""
        _, _, *fields = re.findall(r'(?m)^  u\d+ (\w+) = (\w+);', self.part(name)['body'])  # The format and the revision come first.
        return [{field: int(value, 0) for field, value in fields[at:at + size]} for at in range(0, len(fields), size)]

    def count(self, name: str) -> int:
        """Return how many rows of a table the code uses."""
        found = [match['count'] for match in re.finditer(SEARCH % PLACES[name], self.text)]
        if not found or len(set(found)) > 1 or not found[0]:
            raise BiosError(f'The code that searches the {name} table is not recognized')
        return int(found[0], 0)

    def add(self, name: str, row: dict[str, tuple[int, int]]) -> None:
        """Add a row with the size and value of each field, after the last one that the code uses."""
        count, lines = self.count(name), self.part(name)['body'].splitlines(keepends=True)
        at = 3 + count * len(row)
        if at > len(lines):
            raise BiosError(f'The {name} table has fewer rows than the code uses')
        lines[at:at] = [f'  u{8 * size} {field} = {value:#x};\n' for field, (size, value) in row.items()]
        part = self.part(name)
        self.text = self.text[:part.start('body')] + ''.join(lines) + self.text[part.end('body'):]
        self.text = re.sub(SEARCH % PLACES[name], lambda match: match[0].replace(f' = {match["count"]};', f' = {count + 1:#x};'), self.text)


def add_modes(data: bytes, modes: Sequence[Mode], depths: Sequence[int]) -> tuple[bytes, list[str]]:
    """Return an image with more VBE modes, and notes about them."""
    image = Image(data, strict=False)
    if makes_panel_modes(image):
        raise BiosError('This BIOS already makes VBE modes with the native resolution of the monitor, so it needs no others')
    source, notes = _Source(data), []
    revision = source.values(ROWS, 'revision')[0]
    lut, rows = source.rows(LUT, 3), source.rows(ROWS, len(TIMINGS[revision]))
    known = _known_depths(lut)
    if missing := [depth for depth in depths if depth not in known]:
        raise BiosError(f'This BIOS has no modes with {missing[0]} bpp')
    depths = depths or known
    used = {row['timing_mode'] for row in lut}
    resolutions = {(row['h_active'], row['v_active']) for row in rows if row['mode'] in used}
    firmware = next(table['offset'] for table in image.tables if table['name'] == 'FirmwareInfo')
    limit = int.from_bytes(data[firmware + 72:firmware + 74], 'little')
    for mode in modes:
        if (mode.width, mode.height) in resolutions:
            raise BiosError(f'This BIOS already has {mode}')
        resolutions.add((mode.width, mode.height))
        if mode.clock > limit:
            raise BiosError(f'{mode} at {mode.refresh} Hz needs {mode.clock / 100:g} MHz, and the card can do {limit / 100:g} MHz')
        taken = {row['vbe_mode'] for row in lut}
        numbers = next((numbers for group in GROUPS if not taken & set(numbers := [group + DIGITS[depth] for depth in depths])), None)
        timing = next((number for number in TIMING_MODES if number not in used | {row['mode'] for row in rows}), None)
        if numbers is None or timing is None:
            raise BiosError(f'This BIOS has no free mode number for {mode}')
        used.add(timing)
        source.add(ROWS, _timing_row(mode, timing, revision))
        for number, depth in zip(numbers, depths):
            lut.append(dict(vbe_mode=number))
            source.add(LUT, dict(vbe_mode=(2, number), depth=(1, DEPTHS[depth]), timing_mode=(1, timing)))
        notes.append(f'{mode} at {mode.rate:.2f} Hz, {mode.clock / 100:g} MHz: VBE modes '
                     + ', '.join(f'{number:#x} ({depth} bpp)' for number, depth in zip(numbers, depths)))
        if PANEL_LIMIT < mode.clock <= DVI_CLOCK and (new := re.sub(LIMIT, f'\\g<1>{DVI_CLOCK:#x})', source.text)) != source.text:
            source.text = new
            notes.append('The BIOS showed no resolution that needs more than 135 MHz on a digital monitor. The limit is now 165 MHz')
        if mode.clock > DVI_CLOCK:
            notes.append(f'{mode} needs more than the 165 MHz of single-link DVI and HDMI. Use dual-link DVI, DisplayPort or VGA')
    result, size = combios._compile(source.text, compile_source)
    if size:
        notes.append(f'The image grew to {size // 1024} KB. Check that the flash chip of the card has this size')
    return result, notes


def _timing_row(mode: Mode, number: int, revision: int) -> dict[str, tuple[int, int]]:
    values = dict(h_total=mode.h_total, h_active=mode.width, h_sync_start=mode.h_sync_start, h_sync_width=mode.h_sync_width,
                  v_total=mode.v_total, v_active=mode.height, v_sync_start=mode.v_sync_start, v_sync_width=mode.v_sync_width,
                  h_blank=mode.h_total - mode.width, v_blank=mode.v_total - mode.height, h_sync_offset=mode.h_sync_start - mode.width,
                  v_sync_offset=mode.v_sync_start - mode.height, pixel_clock=mode.clock, mode=number, refresh_rate=mode.refresh,
                  flags=2 * (mode.polarity[0] == '-') + 4 * (mode.polarity[1] == '-'))
    return {field: (size, values.get(field, 0)) for field, size in TIMINGS[revision]}
