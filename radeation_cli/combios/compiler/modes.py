"""Add VBE display modes to a COMBIOS image. docs/combios.md describes the tables."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import re

from ...binary import BiosError
from .emulator import Report, compare
from .source import compile_source, write

DEPTHS = {8: 2, 15: 3, 16: 4, 24: 5, 32: 6}  # Bits per pixel, and their number in the BIOS
DVI_CLOCK = 16500  # 10 kHz. The limit of a single link
# Timings of VESA (DMT) and CEA: pixel clock in 10 kHz, then total, sync start and sync width of a line and a picture,
# then the sync polarities.
STANDARD = {
    (848, 480, 60): (3375, 1088, 864, 112, 517, 486, 8, '++'),
    (1280, 720, 60): (7425, 1650, 1390, 40, 750, 725, 5, '++'),
    (1280, 768, 60): (7950, 1664, 1344, 128, 798, 771, 7, '-+'),
    (1280, 800, 60): (8350, 1680, 1352, 128, 831, 803, 6, '-+'),
    (1280, 960, 60): (10800, 1800, 1376, 112, 1000, 961, 3, '++'),
    (1360, 768, 60): (8550, 1792, 1424, 112, 795, 771, 6, '++'),
    (1400, 1050, 60): (12175, 1864, 1488, 144, 1089, 1053, 4, '-+'),
    (1440, 900, 60): (10650, 1904, 1520, 152, 934, 903, 6, '-+'),
    (1600, 900, 60): (10800, 1800, 1624, 80, 1000, 901, 3, '++'),
    (1600, 1200, 60): (16200, 2160, 1664, 192, 1250, 1201, 3, '++'),
    (1680, 1050, 60): (14625, 2240, 1784, 176, 1089, 1053, 6, '-+'),
    (1920, 1080, 60): (14850, 2200, 2008, 44, 1125, 1084, 5, '++'),
    (1920, 1200, 60): (15400, 2080, 1968, 32, 1235, 1203, 6, '+-'),
}


@dataclass(frozen=True)
class Mode:
    width: int
    height: int
    refresh: int  # As the user asked for it
    clock: int  # 10 kHz
    h_total: int
    h_sync_start: int
    h_sync_width: int
    v_total: int
    v_sync_start: int
    v_sync_width: int
    polarity: str  # Of the horizontal and the vertical sync

    @property
    def rate(self) -> float:
        return self.clock * 10_000 / self.h_total / self.v_total

    def __str__(self) -> str:
        return f'{self.width}x{self.height}'


def timing(width: int, height: int, refresh: int = 60) -> Mode:
    """Return the standard timing of a mode, or calculate one with the CVT formula of VESA."""
    values = STANDARD.get((width, height, refresh)) or _cvt(width, height, refresh)
    if values[0] > DVI_CLOCK and (width, height, refresh) not in STANDARD:
        values = _cvt(width, height, refresh, reduced=True)
    clock, *horizontal, v_total, v_start, v_width, polarity = values
    # The BIOS counts 8 pixels at a time.
    return Mode(width, height, refresh, clock, *(int(value / 8 + .5) * 8 for value in horizontal), v_total, v_start, v_width, polarity)


def _cvt(width: int, height: int, refresh: int, reduced: bool = False) -> tuple:
    ratios = {(4, 3): 4, (16, 9): 5, (16, 10): 6, (5, 4): 7, (15, 9): 7}
    v_width = next((lines for (x, y), lines in ratios.items() if height * x // y // 8 * 8 == width), 10)
    if reduced:
        line = (1e6 / refresh - 460) / height  # Microseconds
        v_total = height + max(int(460 / line) + 1, 3 + v_width + 6)
        h_total, start, h_width = width + 160, width + 48, 32
        clock = h_total * v_total * refresh / 1e6
    else:
        line = (1e6 / refresh - 550) / (height + 3)
        v_total = height + 3 + max(int(550 / line) + 1, v_width + 6)
        duty = max(30 - 300 * line / 1000, 20)
        blank = int(width * duty / (100 - duty) / 16) * 16
        h_total = width + blank
        h_width = int(h_total * .08 / 8) * 8
        start = width + blank // 2 - h_width
        clock = h_total / line
    return int(clock * 4) * 25, h_total, start, h_width, v_total, height + 3, v_width, '+-' if reduced else '-+'


def parse_mode(text: str) -> Mode:
    match = re.fullmatch(r'(\d{3,4})x(\d{3,4})(?:@(\d{2,3}))?', text)
    if not match:
        raise BiosError(f'{text!r} is not a mode. Write it like 1920x1080 or 1920x1080@60')
    width, height, refresh = int(match[1]), int(match[2]), int(match[3] or 60)
    if width % 8:
        raise BiosError(f'{text}: the width has to be a multiple of 8, such as {width // 8 * 8}')
    if not 640 <= width <= 2040 or not 350 <= height <= 1536:
        raise BiosError(f'{text}: the size has to be between 640x350 and 2040x1536')
    if not 50 <= refresh <= 200:
        raise BiosError(f'{text}: the refresh rate has to be between 50 and 200 Hz')
    return timing(width, height, refresh)


def parse_depths(text: str) -> list[int]:
    depths = sorted({int(value) if value.strip().isdigit() else -1 for value in text.split(',')})
    if not set(depths) <= DEPTHS.keys():
        raise BiosError(f'{text!r}: the color depths are ' + ', '.join(map(str, DEPTHS)))
    return depths


def check_modes(old: bytes, new: bytes, modes: Sequence[Mode], depths: Sequence[int] = tuple(DEPTHS)) -> Report:
    """Compare an image with its original in the emulator, and check that it has the wanted modes with their exact timing."""
    report = compare(old, new)
    if report.problems:
        return report
    wanted = {(mode.width, mode.height, depth): mode for mode in modes for depth in depths}
    for number, (timing, depth) in report.timings.items():
        mode = wanted.pop((timing.width, timing.height, depth), None)
        if mode is None:
            report.problems.append(f'VBE mode {number:#x} is not wanted: {timing}, {depth} bpp')
            continue
        for name in ('h_total', 'h_sync_start', 'h_sync_width', 'v_total', 'v_sync_start', 'v_sync_width', 'polarity'):
            if getattr(timing, name) != getattr(mode, name):
                report.problems.append(f'VBE mode {number:#x} has {name} {getattr(timing, name)} instead of {getattr(mode, name)}')
        if abs(timing.rate / mode.rate - 1) > .01:
            report.problems.append(f'VBE mode {number:#x} runs at {timing.rate:.2f} Hz instead of {mode.rate:.2f} Hz')
    report.problems += [f'{width}x{height} with {depth} bpp is missing' for width, height, depth in wanted]
    return report


# ---- Changing the source ----

class _Source:
    """The source of an image, with the tables that describe its modes."""

    def __init__(self, data: bytes) -> None:
        self.text = write(data)
        # Some images have a second list that programs do not get. The first one in the image has the short name.
        name = re.search(r'(?m)^  u32 mode_list = &(\w+);', self.text)
        if name and name[1] != 'mode_list':
            self.text = re.sub(r'(?<=&)mode_list\b|\bmode_list(?= @)', 'other_mode_list', self.text)
            self.text = re.sub(rf'\b{name[1]}\b', 'mode_list', self.text)
        self.rows = [dict(zip(('vbe_mode', 'controls', 'depth', 'crtc_mode', 'last_row', 'columns', 'character_height'), row))
                     for row in self._rows()]

    def part(self, name: str) -> re.Match:
        match = re.search(rf'(?ms)^(?:table|data) {name} @ (?P<address>\w+) \{{\n(?P<body>.*?)^\}}', self.text)
        if not match:
            raise BiosError(f'This BIOS has no {name} table')
        return match

    def values(self, part: str, name: str) -> list[int]:
        return [int(value, 0) for value in re.findall(rf'(?m)^  u\d+ {name} = (\w+);', self.part(part)['body'])]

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
    resolutions = {(row['columns'] * 8, _height(source, row)) for row in source.rows}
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
    result, size = _compile(source.text)
    if size:
        notes.append(f'The image grew to {size // 1024} KB. Check that the flash chip of the card has this size')
    return result, notes


def _height(source: _Source, row: dict[str, int]) -> int:
    """Return the height of a mode, from its CRTC row."""
    heights = dict(zip(source.values('crtc', 'mode'), source.values('crtc', 'v_active')))
    return heights.get(row['crtc_mode'], -1) + 1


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


def _compile(text: str) -> tuple[bytes, int]:
    """Compile a source. Make the image larger if its free space is too small, and return the new size then."""
    size = declared = int(re.search(r'(?m)^size (\w+);', text)[1], 0)
    while True:
        try:
            return compile_source(text)[0], size if size != declared else 0
        except BiosError as error:
            if 'largest free space' not in str(error):
                raise
            header, pci = (re.search(rf'(?m)^(  \w+ {name} = )({declared // 512:#0{digits}x});', text)
                           for name, digits in (('size', 4), ('image_size', 6)))
            if size >= 0x10000 or declared % 512 or size == declared and not (header and pci):
                raise BiosError('This BIOS has no space for the modes. Try fewer modes or color depths') from None
            if size == declared:
                original = text
            size = min(size + 0x1000, 0x10000)  # Near code cannot reach more.
            text = re.sub(r'(?m)^size \w+;', f'size {size:#x};', original)
            for name, digits in (('size', 4), ('image_size', 6)):
                text = re.sub(rf'(?m)^(  \w+ {name} = ){declared // 512:#0{digits}x};', rf'\g<1>{size // 512:#x};', text, count=1)
            text += f'\nfree added @ {declared:#x} {{\n  fill unused = 0xff * {size - declared:#x};\n}}\n'
