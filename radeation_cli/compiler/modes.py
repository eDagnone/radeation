"""The timings of display modes, and what the compilers of COMBIOS and ATOMBIOS images share to add some."""
from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
import re

from ..binary import BiosError
from .emulator import Report

DVI_CLOCK = 16500  # 10 kHz. The limit of a single link
# Timings of VESA (DMT) and CEA that differ from the CVT formula: pixel clock in 10 kHz, then total, sync start and sync
# width of a line and a picture, then the sync polarities.
STANDARD = {
    (848, 480, 60): (3375, 1088, 864, 112, 517, 486, 8, '++'),
    (1280, 720, 60): (7425, 1650, 1390, 40, 750, 725, 5, '++'),
    (1280, 960, 60): (10800, 1800, 1376, 112, 1000, 961, 3, '++'),
    (1360, 768, 60): (8550, 1792, 1424, 112, 795, 771, 6, '++'),
    (1600, 900, 60): (10800, 1800, 1624, 80, 1000, 901, 3, '++'),
    (1600, 1200, 60): (16200, 2160, 1664, 192, 1250, 1201, 3, '++'),
    (1920, 1080, 60): (14850, 2200, 2008, 44, 1125, 1084, 5, '++'),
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


def parse_mode(text: str, largest: tuple[int, int]) -> Mode:
    match = re.fullmatch(r'(\d{3,4})x(\d{3,4})(?:@(\d{2,3}))?', text)
    if not match:
        raise BiosError(f'{text!r} is not a mode. Write it like 1920x1080 or 1920x1080@60')
    width, height, refresh = int(match[1]), int(match[2]), int(match[3] or 60)
    if width % 8:
        raise BiosError(f'{text}: the width has to be a multiple of 8, such as {width // 8 * 8}')
    if not 640 <= width <= largest[0] or not 350 <= height <= largest[1]:
        raise BiosError(f'{text}: the size has to be between 640x350 and {largest[0]}x{largest[1]}')
    if not 50 <= refresh <= 200:
        raise BiosError(f'{text}: the refresh rate has to be between 50 and 200 Hz')
    return timing(width, height, refresh)


def parse_depths(text: str, known: Collection[int]) -> list[int]:
    depths = sorted({int(value) if value.strip().isdigit() else -1 for value in text.split(',')})
    if not set(depths) <= set(known):
        raise BiosError(f'{text!r}: the color depths are ' + ', '.join(map(str, known)))
    return depths


def check_modes(old: bytes, new: bytes, modes: Sequence[Mode], depths: Sequence[int],
                compare: Callable[[bytes, bytes], Report]) -> Report:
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


class Source:
    """The source of an image, with the tables that describe its modes."""

    def __init__(self, text: str) -> None:
        self.text = text

    def part(self, name: str) -> re.Match:
        match = re.search(rf'(?ms)^(?:table|data) {name} @ (?P<address>\w+) \{{\n(?P<body>.*?)^\}}', self.text)
        if not match:
            raise BiosError(f'This BIOS has no {name} table')
        return match

    def values(self, part: str, name: str) -> list[int]:
        return [int(value, 0) for value in re.findall(rf'(?m)^  u\d+ {name} = (\w+);', self.part(part)['body'])]


def compile_larger(text: str, compile_source: Callable[[str], tuple[bytes, list[str]]]) -> tuple[bytes, list[str]]:
    """Compile a source. Make the image larger if its free space is too small. Return the image, and notes about its layout."""
    size = declared = int(re.search(r'(?m)^size (\w+);', text)[1], 0)
    while True:
        try:
            result, notes = compile_source(text)
            notes = [note for note in notes if ' moved ' in note and not note.startswith(' ')]
            if size != declared:
                notes.append(f'The image grew to {size // 1024} KB. Check that the flash chip of the card has this size')
            return result, notes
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
