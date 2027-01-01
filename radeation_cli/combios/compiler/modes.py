"""Add VBE display modes to a COMBIOS image. docs/combios.md describes the tables."""
from __future__ import annotations

from collections.abc import Sequence
import re

from ...binary import BiosError
from ...compiler import modes as common
from ...compiler.emulator import Report
from ...compiler.modes import DVI_CLOCK, Mode, Source, compile_larger
from .emulator import compare
from .source import compile_source, write

DEPTHS = {8: 2, 15: 3, 16: 4, 24: 5, 32: 6}  # Bits per pixel, and their number in the BIOS
LARGEST = 2040, 1536


def parse_mode(text: str) -> Mode:
    return common.parse_mode(text, LARGEST)


def parse_depths(text: str) -> list[int]:
    return common.parse_depths(text, DEPTHS)


def check_modes(old: bytes, new: bytes, modes: Sequence[Mode], depths: Sequence[int] = tuple(DEPTHS)) -> Report:
    return common.check_modes(old, new, modes, depths, compare)


class _Source(Source):
    def __init__(self, data: bytes) -> None:
        super().__init__(write(data))
        # Some images have a second list that programs do not get. The first one in the image has the short name.
        name = re.search(r'(?m)^  u32 mode_list = &(\w+);', self.text)
        if name and name[1] != 'mode_list':
            self.text = re.sub(r'(?<=&)mode_list\b|\bmode_list(?= @)', 'other_mode_list', self.text)
            self.text = re.sub(rf'\b{name[1]}\b', 'mode_list', self.text)
        self.rows = [dict(zip(('vbe_mode', 'controls', 'depth', 'crtc_mode', 'last_row', 'columns', 'character_height'), row))
                     for row in self._rows()]

    def _rows(self) -> list[tuple[int, ...]]:
        lines = re.findall(r'(?m)^  u\d+ \w+ = (\w+);', self.part('vbe_modes')['body'])
        if len(lines) % 7 != 1 or lines[-1] != '0xffff':
            raise BiosError('The vbe_modes table has an unknown layout')
        return [tuple(int(value, 0) for value in lines[at:at + 7]) for at in range(0, len(lines) - 1, 7)]

    def insert(self, name: str, text: str, last: str = '') -> None:
        """Put text at the end of a part, or before its last line."""
        part = self.part(name)
        if not part['body'].endswith(last):
            raise BiosError(f'The {name} table has an unknown end')
        at = part.end('body') - len(last)
        self.text = self.text[:at] + text + self.text[at:]


def add_modes(data: bytes, modes: Sequence[Mode], depths: Sequence[int] = tuple(DEPTHS)) -> tuple[bytes, list[str]]:
    """Return an image with more VBE modes, and notes about them."""
    source, notes = _Source(data), []
    heights = dict(zip(source.values('crtc', 'mode'), source.values('crtc', 'v_active')))
    resolutions = {(row['columns'] * 8, heights.get(row['crtc_mode'], -1) + 1) for row in source.rows}
    limit = max(source.values('pll_info', 'pixel_pll_maximum'))
    for mode in modes:
        if (mode.width, mode.height) in resolutions:
            raise BiosError(f'This BIOS already has {mode}')
        resolutions.add((mode.width, mode.height))
        if mode.clock > limit:
            raise BiosError(f'{mode} at {mode.refresh} Hz needs {mode.clock / 100:g} MHz, and the card can do {limit / 100:g} MHz')
        numbers = _add(source, mode, depths)
        notes.append(f'{mode} at {mode.rate:.2f} Hz, {mode.clock / 100:g} MHz: VBE modes '
                     + ', '.join(f'{number:#x} ({depth} bpp)' for number, depth in zip(numbers, depths)))
        if mode.clock > DVI_CLOCK:
            notes.append(f'{mode} needs more than the 165 MHz of single-link DVI. Use a VGA monitor')
    _resize(source, len(modes))
    result, layout = compile_larger(source.text, compile_source)
    return result, notes + layout


def _add(source: _Source, mode: Mode, depths: Sequence[int]) -> list[int]:
    listed = source.part('mode_list')
    if not re.fullmatch(r'(  bytes data = [0-9a-f ]+;\n)+', listed['body']):
        raise BiosError('The mode_list table has an unknown layout')
    old = b''.join(bytes.fromhex(line) for line in re.findall(r'= ([0-9a-f ]+);', listed['body']))
    if old[-2:] != b'\xff\xff' or len(old) % 2:
        raise BiosError('The mode_list table has an unknown layout')
    used = {row['vbe_mode'] for row in source.rows} | {int.from_bytes(old[at:at + 2], 'little') for at in range(0, len(old), 2)}
    group = next((group for group in (0x1d0, 0x1e0, 0x1f0, 0x150, 0x160) if not used & set(range(group, group + 16))), None)
    # Bit 7 makes the BIOS use the timing at any refresh rate setting.
    timings = set(source.values('crtc', 'mode')) | {row['crtc_mode'] for row in source.rows}
    number = next((number for number in range(0xeb, 0xf0) if number not in timings
                   and not re.search(rf'[=<>] {number:#x}\)', source.text)), None)
    if group is None or number is None:
        raise BiosError(f'This BIOS has no free mode number for {mode}')
    examples = {row['depth']: row for row in source.rows if row['crtc_mode'] == 0x83}  # 1280x1024
    if not {DEPTHS[depth] for depth in depths} <= examples.keys():
        raise BiosError('This BIOS has no 1280x1024 mode with each color depth')
    character = next((size for size in (16, 14, 8) if not mode.height % size), 16)
    text, numbers = '', []
    for depth in depths:
        # The BIOS finds the current mode by the low byte of its controls. ATI gives each depth its own high digit.
        controls = examples[DEPTHS[depth]]['controls']
        taken = {row['controls'] & 0xff for row in source.rows}
        low = next((low for low in (*(controls & 0xf0 | digit for digit in (7, 8, 9, 15)), *range(0x20, 0x80)) if low not in taken), None)
        if low is None:
            raise BiosError(f'This BIOS has no free mode number for {mode}')
        row = {'vbe_mode': group + DEPTHS[depth], 'controls': controls & 0xff00 | low,
               'depth': DEPTHS[depth], 'crtc_mode': number, 'last_row': mode.height // character - 1,
               'columns': mode.width // 8, 'character_height': character}
        source.rows.append(row)
        numbers.append(row['vbe_mode'])
        text += ''.join(f'  u{16 if name in ("vbe_mode", "controls") else 8} {name} = {value:#x};\n' for name, value in row.items())
    source.insert('vbe_modes', text, '  u16 end = 0xffff;\n')
    source.insert('crtc', _timing_row(mode, number, source.values('crtc', 'row_size')[0]))

    listed = source.part('mode_list')
    new = old[:-2] + b''.join(value.to_bytes(2, 'little') for value in numbers) + b'\xff\xff'
    lines = ''.join(f'  bytes data = {new[at:at + 16].hex(" ")};\n' for at in range(0, len(new), 16))
    source.text = source.text[:listed.start('body')] + lines + source.text[listed.end('body'):]
    return numbers


def _timing_row(mode: Mode, number: int, size: int) -> str:
    total, active, start = mode.h_total // 8 - 1, mode.width // 8 - 1, mode.h_sync_start // 8 - 1
    fields = (('u8', 'mode', number), ('u8', 'unused', 0), ('u8', 'refresh_mask', 0x80), ('u24', 'flags', 0),
              ('u8', 'h_total', total & 255), ('u8', 'h_active', active & 255), ('u8', 'h_sync_start', start & 255),
              ('u8', 'h_sync_width', mode.h_sync_width // 8 | (0x80 if mode.polarity[0] == '-' else 0)),
              ('u16', 'v_total', mode.v_total - 1), ('u16', 'v_active', mode.height - 1),
              ('u16', 'v_sync_start', mode.v_sync_start - 1),
              ('u8', 'v_sync_width', mode.v_sync_width | (0x80 if mode.polarity[1] == '-' else 0)),
              ('u8', 'h_high_bits', total >> 8 | active >> 8 << 4 | start >> 8 << 6), ('u16', 'pixel_clock', mode.clock))
    # Older BIOSes have rows without borders.
    return ''.join(f'  {kind} {name} = {value:#x};\n' for kind, name, value in fields) + f'  fill borders = 0 * {size - 20};\n'


def _resize(source: _Source, added: int) -> None:
    """Update the size of the CRTC table where the code has it as a number, and check what else refers to the tables."""
    row, address = source.values('crtc', 'row_size')[0] // 2, int(source.part('crtc')['address'], 0)
    new = len(source.values('crtc', 'mode')) * row

    def update(match: re.Match) -> str:
        if int(match['words'], 0) != new - added * row:
            return match[0]
        found.append(match['register'])
        if match.groupdict().get('start') not in (None, '&crtc+0x2', f'{address + 2:#x}'):
            raise BiosError('A loop over the crtc table is not recognized')
        text = match[0].replace(match['words'], f'{new:#x}', 1)
        return text.replace(f'bx = {address + 2:#x};', 'bx = &crtc+0x2;') if 'start' in match.groupdict() else text

    # The search for a timing starts with the size of the table and of a row, in words. Some images also list the modes.
    found: list[str] = []
    source.text = re.sub(rf'(?m)^  (?P<register>bx|dx) = (?P<words>\w+);\n  (?:cx|si) = {row:#x};\n  \w+\(\);', update, source.text)
    if found.count('bx') != 1 or found.count('dx') > 1:
        raise BiosError('The code that searches the crtc table is not recognized')
    # Other loops calculate the end of the table.
    source.text = re.sub(r'(?m)^  bx = (?P<start>\S+);\n  (?P<register>cx|dx) = (?P<words>\w+);\n  (?P=register) <<= 1;\n'
                         r'  (?P=register) \+= bx;$', update, source.text)
    known = (r'u16 crtc = &crtc\+0x2;', r'bx = u16 cs:\[bx\+&crtc\+0x2\];', r'bx \+?= &crtc\+0x2;',
             r'lea\(si, u16 ds:\[&vbe_modes\]\);', r'u32 mode_list = &mode_list;')
    addresses = {f'{int(source.part(name)["address"], 0) + distance:#x}' for name in ('crtc', 'vbe_modes', 'mode_list') for distance in (0, 2)}
    lines = source.text.splitlines()
    for index, line in enumerate(lines):
        if re.search(r'&(crtc|vbe_modes|mode_list)\b', line) and not re.fullmatch('|'.join(known), line.strip()):
            raise BiosError(f'Unknown use of a mode table: {line.strip()}')
        if match := re.fullmatch(r'  (?:bx|si|di|bp) \+?= (0x[0-9a-f]+);.*', line):
            # A register of the card can have the same number. It goes to a routine that accesses registers.
            users = (other for other in lines[index + 1:index + 9] if re.search(r'^  bx |\bpop\(bx\)|\(\);|^}', other))
            if match[1] in addresses and not next(users, '').startswith('  mmio_'):
                raise BiosError(f'This can be the address of a mode table: {line.strip()}')
