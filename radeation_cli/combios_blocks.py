"""Decode the small tables and variables that lie between the routines of a COMBIOS image.

Nothing points to these blocks except the instructions that read them. Each entry of SIGNATURES gives the bytes that a
block starts with and its layout, which comes from the reading code. A block counts only if an instruction uses its
address, except for the entries marked as unused.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
import re

from .binary import BiosError
from .combios import Script, decode_script, mmio_delay_size
from .combios_native import Native
from .combios_tables import DEPTHS, TV_STANDARDS, Decoder, _crtc_row, _mhz, _pointer, _ram_settings, _Table

Layout = Callable[[_Table], object]
Field = tuple  # Name, size and optional text.


def _registers(t: _Table, at: int, name: str = 'register', end: int = 0) -> int:
    """Decode a list of MMIO offsets up to an end marker. Return the position after it."""
    while t.rom.word(t.offset + at) != end:
        t.add(name, at, 2, register)
        at += 2
    t.add('end', at, 2)
    return at + 2


def register(value: int) -> str:
    from .combios_decompile import register_name
    return register_name('mmio', value & ~3) + (f' byte {value & 3}' if value & 3 else '')


def io_register(value: int) -> str:
    from .combios_decompile import register_name
    return register_name('io', value & ~3) + (f' byte {value & 3}' if value & 3 else '')


def fields(*items: Field, at: int = 0) -> Layout:
    """A record with these fields."""
    def layout(t: _Table) -> None:
        here = at
        for name, size, *text in items:
            t.add(name, here, size, *text)
            here += size
    return layout


def values(name: str, size: int, labels: int | list[str], text: str | Callable[[int], str] = '') -> Layout:
    """An array. The labels say what each element belongs to."""
    def layout(t: _Table) -> None:
        for index, label in enumerate(range(labels) if isinstance(labels, int) else labels):
            shown = text
            if not isinstance(label, int):
                shown = lambda value, label=label: label + (f': {text(value)}' if callable(text) else '')
            t.add(f'{name}[{index}]', index * size, size, shown)
    return layout


def rows(*items: Field, count: int = 0, end: int | None = 0, end_size: int = 2) -> Layout:
    """Records with the same fields: a known number, or up to an end marker."""
    size = sum(item[1] for item in items)

    def layout(t: _Table) -> None:
        index = 0
        while index < count or not count and int.from_bytes(t.rom.span(t.end, end_size), 'little') != end:
            for name, width, *text in items:
                t.add(f'{name}[{index}]', t.end - t.offset, width, *text)
            index += 1
            if index * size > 1024:
                raise BiosError(f'{t.name}: no end marker')
        if not count:
            t.add('end', t.end - t.offset, end_size)
    return layout


def joined(*layouts: Layout) -> Layout:
    """Several layouts one after the other."""
    def layout(t: _Table) -> None:
        start = t.offset
        for part in layouts:
            t.offset = t.end
            part(t)
        t.offset = start
    return layout


def _save_table(t: _Table) -> None:
    """What the BIOS data area points to at 40:A8, and the second table that the first one points to."""
    for index, name in enumerate(('video_parameters', 'dynamic_save_area', 'text_font_override',
                                  'graphics_font_override', 'secondary_table', *['reserved'] * 3)):
        t.add(name, index * 4, 4, _far)
    if t.rom.word(t.offset + 16) == t.offset + 32 and t.rom.word(t.offset + 32) == 26:
        t.add('secondary.size', 32, 2)
        for index, name in enumerate(('display_combinations', 'second_font', 'palette_profile', 'reserved', 'reserved',
                                      'reserved')):
            t.add('secondary.' + name, 34 + index * 4, 4, _far)


def _far(value: int) -> str:
    return _pointer(value & 0xffff) if value else 'none'


def _edid_exceptions(t: _Table) -> None:
    """Monitors that need special handling. A match copies the flag to a variable."""
    if t.rom.span(t.offset, 4) == b'\xff\xff\xff\xff':  # One of the two searches starts here and finds nothing.
        t.add('empty_list', 0, 4)
    while (value := int.from_bytes(t.rom.span(t.end, 4), 'little')) != 0xffffffff:
        at, maker = t.end - t.offset, int.from_bytes(value.to_bytes(4, 'little')[:2], 'big')
        letters = ''.join(chr(64 + (maker >> shift & 31)) for shift in (10, 5, 0))
        t.add('monitor', at, 4, f'{letters}{value >> 24:02X}{value >> 16 & 255:02X}')
        t.add('flag', at + 4, 2)
        if at > 600:
            raise BiosError(f'{t.name}: no end marker')
    t.add('end', t.end - t.offset, 4)


def _palette_levels(t: _Table) -> None:
    for index in range(16):
        t.add(f'color_level[{index}]', index, 1, f'primary {index >> 2 & 1}, secondary {index & 1}')
    for index in range(12):
        t.add(f'gray_level[{index}]', 16 + index, 1)


def _refresh_rates(t: _Table) -> None:
    index = 0
    while t.rom.word(t.end):
        t.add(f'refresh_rate[{index}]', index * 2, 2, lambda value: f'{value} Hz')
        index += 1
    t.add('end', index * 2, 2)


def _refresh_masks(t: _Table) -> None:
    """For each panel height: masks of refresh rate numbers, and the value to use with them."""
    for height in (600, 768, 1024):
        while t.rom.word(t.end):
            at = t.end - t.offset
            t.add(f'{height}_lines.refresh_mask', at, 2)
            t.add(f'{height}_lines.value', at + 2, 2)
        t.add(f'{height}_lines.end', t.end - t.offset, 2)


def _spread(t: _Table) -> None:
    """Spread spectrum settings by the panel strap, for the three amounts that the panel can ask for."""
    at = 0
    while [value >> 4 for value in t.rom.span(t.offset + at, 9)[::3]] in ([2, 4, 6], [2, 5, 6], [3, 4, 6], [3, 5, 6]):
        for amount in range(3):
            for name, relative in (('spread', 0), ('reference', 1), ('control', 2)):
                t.add(f'strap[{at // 9}].{name}[{amount}]', at + amount * 3 + relative, 1)
        at += 9


def _vbe_flat_panel(t: _Table) -> None:
    """The answer to VBE/FP function 0, with four pointers whose segments the code fills in."""
    t.string('signature', 0, 6)
    t.add('end_of_signature', 6, 1)
    t.add('version', 7, 2)
    t.bytes('reserved', 9, 8)
    for index, name in enumerate(('oem_string', 'vendor_name', 'product_name', 'product_revision')):
        t.add(name, 0x13 + index * 4, 4, _far)


def _crtc_30(t: _Table) -> None:
    """Modes for a TV, in the layout of the `crtc` table with 30 bytes per row."""
    size = 0
    while size < 360:
        mode, zero, mask, zero_2, _, zero_3 = t.rom.span(t.offset + size, 6)
        if zero or zero_2 or zero_3 or not mask & 0x80 or not mode and any(t.rom.span(t.offset + size + 3, 27)):
            break
        _crtc_row(t, size, 30)
        size += 30
        t.upto(size)


def _upsampler(t: _Table) -> None:
    for index in range(15):
        t.add(f'TV_UPSAMP_COEFF[{index}]', index * 4, 4, f'Theatre register {0x340 + index * 4:#x}')


def _pll_parameters(t: _Table) -> None:
    fields(('reference_clock', 2, _mhz), ('reference_divider', 2), ('minimum_vco', 4, _mhz), ('maximum_vco', 4, _mhz),
           ('post_divider', 1, 'smallest one that the search tries'), ('unused', 2))(t)


def _oem_information(t: _Table) -> None:
    t.add('product_revision', 0, 2)
    t.string('text', 2, 16)
    t.add('checksum', 18, 2)


def _tv_position(t: _Table) -> None:
    """Changed positions of the picture for three TV standards. FFh keeps the value of the mode table."""
    for group in ('NTSC', 'PAL', 'PAL-M'):
        while t.rom.word(t.end):
            at = t.end - t.offset
            for name, relative, size in (('width', 0, 2), ('height', 2, 2), ('CRTC_H_SYNC_STRT_WID', 4, 2),
                                         ('CRTC_V_SYNC_STRT_WID', 6, 1), ('TV_HRESTART', 7, 1)):
                t.add(f'{group}.{name}', at + relative, size)
        t.add(f'{group}.end', t.end - t.offset, 2)


def _crtc_values(indices: Iterable[int]) -> list[Field]:
    return [(f'CRTC{index:02X}', 1) for index in indices]


def _tv_crtc_modes(t: _Table) -> None:
    """Lists of CRTC values by the size of the picture, for other TV encoders. They have two sizes of rows."""
    short = rows(('width', 2), ('height', 2), *_crtc_values(TV_CRTC))
    long = rows(('width', 2), ('height', 2), *_crtc_values(CRTC_INDICES), ('flags', 1))
    while t.rom.word(t.end) in (320, 640, 720):
        joined(long if t.rom.byte(t.end + 4) in (0x2d, 0x5f) else short)(t)


def _palette_256(t: _Table) -> None:
    for index in range(256):
        for number, name in enumerate(('red', 'green', 'blue')):
            t.add(f'{name}[{index}]', index * 3 + number, 1)
    if max(t.rom.span(t.offset, 768)) > 63:
        raise BiosError(f'{t.name}: not a VGA palette')


def _descriptors(t: _Table) -> None:
    """The descriptor table that the code loads for its 32-bit accesses, and two values that it keeps behind it."""
    t.bytes('null_descriptor', 0, 8)
    t.bytes('data_descriptor', 8, 8, 'base 0, limit 4 GB')
    t.add('mmio_base_high', 16, 2, 'filled in at startup')
    t.add('segment', 18, 2, 'filled in at startup')


def _monitor_timings(t: _Table) -> None:
    """EDID timings by monitor: product codes for each bit of a refresh mask. Five of the six lists are empty."""
    for mask in (0x80, 0x10, 8, 4, 2, 1):
        while t.rom.span(t.end, 4) != b'\xff\xff\xff\xff':
            t.add(f'mask_{mask:02x}.code', t.end - t.offset, 4)
        t.add(f'mask_{mask:02x}.end', t.end - t.offset, 4)


def gigabyte(t: _Table) -> None:
    """What the tools of Gigabyte read. Most of it is inferred from the values of five images."""
    t.string('signature', 0, 3)
    t.add('type', 3, 1)
    t.string('board', 4, 8)
    t.bytes('version', 12, 2, f'{chr(t.rom.byte(t.offset + 12))}{t.rom.byte(t.offset + 13)}'
            if t.rom.byte(t.offset + 12) in b'EF' else '')
    t.bytes('unknown', 14, 7)
    t.add('core_clock', 21, 2, lambda value: f'{value} MHz' if value else '')
    t.add('memory_clock', 23, 2, lambda value: f'{value} MHz' if value else '')
    t.add('count', 25, 1)
    t.add('settings', 26, 2, _pointer)
    t.add('constant', 28, 2, '604Eh in all images')
    t.add('gpio_scripts', 30, 2, _pointer)
    if t.rom.span(t.offset + 32, 8) == b' ' * 8:
        t.string('unused_text', 32, 8)


def _gigabyte_scripts(t: _Table) -> None:
    """Changes of the GPIO pins: a register, a mask for AND and a value for OR."""
    pointers = [t.add(f'script[{index}]', index * 2, 2, _pointer) for index in range(5)]
    if pointers[0] != t.offset + 10:
        raise BiosError(f'{t.name}: invalid pointer')
    for index, pointer in enumerate(pointers):
        at = pointer - t.offset
        if at < 10:
            raise BiosError(f'{t.name}: invalid pointer {pointer:#x}')
        t.bytes(f'script[{index}].header', at, 4)
        for number in range(t.add(f'script[{index}].count', at + 4, 1)):
            here = at + 5 + number * 4
            t.add(f'script[{index}].register', here, 2, register)
            t.add(f'script[{index}].and_mask', here + 2, 1)
            t.add(f'script[{index}].or_value', here + 3, 1)


gigabyte_settings = rows(('register', 2), ('value', 4), count=2)


def _font_pointers(t: _Table) -> None:
    for index, name in enumerate(('8x14', '8x8', '8x8, characters 80h to FFh', '9x14', '8x16', '9x16')):
        t.add(f'font[{index + 2}]', index * 2, 2, f'{name}, {_pointer(t.rom.word(t.offset + index * 2))}')


def _io_lists(t: _Table) -> None:
    index = 0
    while (value := t.rom.byte(t.end)) != 0xff:
        t.add(f'register[{index}]', index, 1, io_register(value))
        index += 1
    t.add('end', index, 1)


def _clock_delays(t: _Table) -> None:
    """The code adjusts eight delays of a TV encoder to its clock period, which it calculates in picoseconds."""
    for index in range(8):
        t.add(f'path_delay[{index}]', index * 2, 2, lambda value: f'{value} ps')
    t.add('fixed_delay', 16, 2, lambda value: f'{value} ps')
    t.add('delay_step', 18, 2, lambda value: f'{value} ps, up to 47 steps')


DEPTH_NAMES = ['no display', *DEPTHS.values(), 'depth 7', 'depth 8']
BURST = values('memory_burst', 1, DEPTH_NAMES)
PIXELS = values('pixels_per_384_bits', 1, DEPTH_NAMES)
CRTC_INDICES = (0, 1, 2, 3, 4, 5, 6, 7, 9, 0x10, 0x11, 0x12, 0x15, 0x16)
TV_TEXT_CRTC = (0, 2, 3, 4, 5, 6, 7, 9, 0x10, 0x11, 0x15, 0x16)
TV_CRTC = (2, 3, 4, 5, 7, 9, 0x10, 0x11, 0x15, 0x16)


@dataclass(frozen=True)
class Signature:
    name: str
    start: str  # See `pattern`.
    layout: Layout
    used: bool = True  # An instruction must use an address in the first bytes of the block.


SIGNATURES = tuple(Signature(*item) for item in (
    ('palette_256', '00 00 00 00 00 2a 00 2a 00 00 2a 2a 2a 00 00 2a 00 2a 2a 15', _palette_256),
    ('descriptors', '00*8 ff ff 00 00 00 92/93 cf 00', _descriptors),
    ('gigabyte', '24 47 56 10/11/13/16', gigabyte, False),
    ('gigabyte_settings', '58 00 00 00 00 14 5c 00 00 00 00',
     gigabyte_settings, False),
    ('gigabyte_gpio_scripts', '.. .. .. .. .. .. .. .. .. .. 00 00 04/05 00 03', _gigabyte_scripts, False),
    ('oem_information', '.. .. 4d 31/32 30/34 20*5 4f 45 4d', _oem_information),
    ('vendor_text', '41 54 49 20 52 41 44 45 4f 4e 00 90', lambda t: t.string('text', 0), False),
    ('vendor_text', '41 54 49 20 52 41 47 45 31 32 38 00', lambda t: t.string('text', 0), False),
    ('flushed_registers', '08 0c 20 24 ff', _io_lists, False),
    ('tv_clock_delays', '29 21 f5 1f e4 1e a4 1f b1', _clock_delays),
    ('sclk_scripts', '0d ff ff fd ff 00 00 02 00 ff 0d',
     joined(*[rows(('pll_register', 1), ('and_mask', 4), ('or_value', 4), end=0xff, end_size=1)] * 2), False),
    ('monitor_timings', '36 83 10 00 ff*24', _monitor_timings),
    ('vbe_mode_states', '12 6a 55 83 84 ff', rows(('mode', 1), end=0xff, end_size=1)),
    ('vbe_mode_states', '12 18 6a 19 55 1a', rows(('mode', 1), ('state', 1, io_register), end=0xff, end_size=1)),
    ('video_save_table', '.. .. 00 c0 00*12 .. .. 00 c0 00*12 1a 00', _save_table),
    ('palette_levels', '00 2a 00 2a 00 2a 00 2a 15 3f 15 3f 15 3f 15 3f 00 2a 00 3f', _palette_levels),
    ('cga_registers', '2c 30 28 30 2d 30', rows(('mode_control', 1), ('palette', 1), count=8)),
    ('doubled_pixels', '00 03 0c 0f 30 33', values('pixels', 1, 16)),
    ('text_modes', '84 18 23 84 2b',
     rows(('columns', 1), ('last_row', 1, lambda value: f'{value + 1} rows'), ('reported_mode', 1), count=5)),
    ('edid_exceptions', 'ff*4 24 4d .. 4c', _edid_exceptions),
    ('edid_exceptions', '22 f0 dd 12 01 07', _edid_exceptions),
    ('edid_exceptions', '24 4d .. 4c', _edid_exceptions),
    ('display_widths', '80 02 20 03 00 04 00 05 78 05 40 06 80 07 00 08', values('width', 2, 8)),
    ('display_widths', '80 02 20 03 00 04 00 05 78 05 40 06 00 00 00 00', values('width', 2, 8)),
    ('display_widths', '80 02 20 03 00 04 00 05 40 06', values('width', 2, 5)),
    ('dpms_registers', '00 00 01/03 80 02/03 80 03 80 00*8',
     rows(('CRTC_EXT_CNTL_byte_1', 1), ('DAC_CNTL_byte_1', 1), count=8)),
    ('dpms_modes', '09 00 0a 0b', values('mode', 1, ['on', 'standby', 'suspend', 'off'])),
    ('dpms_modes', '00 05 06 07 04 00 00 00', values('CRTC_EXT_CNTL_byte_1', 1, 8)),
    ('last_rows', '00 0d 18 2a', values('last_row', 1, ['set by the caller', '14 rows', '25 rows', '43 rows'])),
    ('tv_standard_codes', '01 02 03 00 05 07 08 00 00 00',
     values('standard', 1, 10, lambda value: TV_STANDARDS.get(value, ''))),
    ('tv_standard_codes', '01 02 03 04 05 07 08 00 00 00',
     values('standard', 1, 10, lambda value: TV_STANDARDS.get(value, ''))),
    ('tv_upsampler', '00 00 01 3f 02 80 00 7b', _upsampler),
    ('tv_pll', '07 00 16 00 f5 00',
     rows(('post_divider', 2), ('reference_divider', 2), ('feedback_divider', 2), count=8)),
    ('post_dividers', '01 02 04 08 03 10 06 0c', values('post_divider', 1, 8)),
    ('pixel_sizes', '00 04 08 10 10 18 20 10 10', values('bits_per_pixel', 1, DEPTH_NAMES)),
    ('memory_bursts', '00 09 09 05 05 09 09 11 12', BURST, False),
    ('flushed_registers', '08 0c 00 04 ff', joined(_io_lists, PIXELS)),
    ('memory_bursts', '40 60 30 18 18 10 0c 18 18', PIXELS, False),
    ('clock_ratio_limits', '01 02 04 05 06 07 08 09', values('limit', 1, 8)),
    ('clock_ratio_limits', '01 02 04 05 06 10 10 b0', values('limit', 1, 7)),
    ('vga_mode_clocks', '63 00 a0 0f 7f 00 64 19 00 00',
     rows(('last_character', 2, lambda value: f'{(value + 1) * 8} pixels'), ('pixel_clock', 2, _mhz))),
    ('tv_modes_30', 'e1/e2 00 80 00 00/01 00 .. .. .. 86/8c .. 02 8f 01', _crtc_30, False),
    ('tv_text_modes', '40 01 5e 01 2d 28 10 2b 80 bf',
     rows(('width', 2), ('height', 2), *_crtc_values(TV_TEXT_CRTC))),
    ('tv_text_modes', '40 01 5e 01 2d 28 10 2b 80 bf 0d 00 83',
     rows(('width', 2), ('height', 2), *_crtc_values(TV_TEXT_CRTC)), False),
    ('tv_crtc_modes', '40 01 5e 01 28 10 2b 80 0c 00 a8 05 68 ff', _tv_crtc_modes, False),
    ('tv_crtc_modes', '40 01 5e 01 2d 27 28 10 2b 80 bf 0f 00', _tv_crtc_modes, False),
    ('tv_sizes', '40 01 e0 01 90 01 58 02 00 02 80 01', rows(('width', 2), ('height', 2)), False),
    ('refresh_rates', '32 00 38 00 3c 00 43 00', _refresh_rates),
    ('refresh_masks', '76 01 00 00 00 00 34 00', _refresh_masks, False),
    ('vbe_flat_panel_info', '56 42 45 2f 46 50 ff 00 01', _vbe_flat_panel),
    ('oem_information', '.. .. 4d .. 20*6 4f 45 4d', _oem_information),
    ('display_combinations', '01 08 01 18 02 10', rows(('allowed', 1), ('displays', 1), end_size=1)),
    ('display_combinations', '01 83 02 86 03 81', rows(('allowed', 1), ('displays', 1), end_size=1)),
    ('display_combinations', '01 83 01 86 02 81', rows(('allowed', 1), ('displays', 1), end_size=1)),
    ('display_combinations', '00 05 00 25 01 06', rows(('allowed', 1), ('displays', 1), end=0xaa, end_size=1)),
    ('display_combinations', '01 0a 01 0c 01 0e', rows(('allowed', 1), ('displays', 1), end=0xaa, end_size=1)),
    ('allowed_values', '01 02 03 00 01 02 00 01 02 03 04', joined(*[rows(('value', 1), end_size=1)] * 3)),
    ('tv_text_mode_numbers', '21 22 23 33 55 64 00', rows(('mode', 1), end_size=1)),
    ('spread_settings', '38 06/09 03/05 50 06 03 6f 06 02', _spread),
    ('lcd_pll', '8c 0a 06 00 .. .. 00 00 30 75 00 00 02 74 00', _pll_parameters),
    ('graphics_defaults', '10 00 00 00 00 00 00 0f ff', values('GRA', 1, 9)),
    ('dac_load_test', '00 00 00 01 00 00 16 01 00 00 2d 00 ff',
     joined(fields(('blank.red', 1), ('blank.green', 1), ('blank.blue', 1)),
            rows(('expected', 1), ('red', 1), ('green', 1), ('blue', 1), count=2),
            fields(('unused', 2)))),
    ('tv_positions', '40 01 e0 01 60 01 ff ff', _tv_position),
    ('registers_not_restored', '10 07 14 07 d4 07', lambda t: _registers(t, 0)),
    ('saved_registers', '24 17 f8 16 e8 16', lambda t: _registers(t, 0)),
    ('interrupt_registers', '00 0b 28 02 18 40 64 0d', lambda t: _registers(t, 0)),
    ('interrupt_registers', '00 0b 28 02 64 0d 24 02', lambda t: _registers(t, 0)),
))


def pattern(start: str) -> re.Pattern[bytes]:
    """Compile hexadecimal bytes: `..` is any byte, `01/03` one of two, and `00*8` eight of them."""
    result = b''
    for token in start.split():
        token, _, count = token.partition('*')
        choices = b'|'.join(re.escape(bytes.fromhex(part)) for part in token.split('/')) if token != '..' else b'.'
        result += b'(?:' + choices + b')' + (b'{%d}' % int(count) if count else b'')
    return re.compile(b'(?=' + result + b')', re.DOTALL)


def _stack(t: _Table) -> None:
    """The code uses a stack here if it can write to the image. The bytes are what was left when the image was read."""
    t.add('test_value', 0, 2, '1234h if the image is writable')
    for index, name in enumerate(('saved_ax', 'saved_ss', 'saved_sp')):
        t.add(name, 2 + index * 2, 2)
    t.bytes('stack', 8, STACK)
    if t.offset % 2 and t.rom.byte(t.end) == 0:
        t.add('padding', 8 + STACK, 1)


STACK = 512
# `mov cs:[address], 1234h`, `cmp cs:[address], 1234h`, `jne`, and `mov sp, end` after three saved values.
STACK_SWITCH = re.compile(rb'\x2e\xc7\x06(..)\x34\x12\x2e\x81\x3e\1\x34\x12\x75.{14,24}?\xbc(..)', re.DOTALL)


# `mov bx, buffer` and `mov cl, register`, then a loop up to PLL register 9 that saves each one.
SAVED_PLL = re.compile(rb'\xbb(..)\xb1([\x03\x04]).{4,24}?\x66\x2e\x89\x07.{4,12}?\x80\xf9\x0a', re.DOTALL)


def _i2c_lines(t: _Table) -> None:
    while t.rom.word(t.end) in I2C_REGISTERS:
        index, at = (t.end - t.offset) // 13, t.end - t.offset
        for number, name in enumerate(('output', 'input', 'enable', 'mask')):
            t.add(f'line[{index}].{name}_register', at + number * 2, 2, register)
        for number, name in enumerate(('output_byte', 'input_byte', 'enable_byte', 'mask_byte', 'mask')):
            t.add(f'line[{index}].{name}', at + 8 + number, 1)


I2C_REGISTERS = (0x60, 0x64, 0x68, 0x6c, 0x198, 0x1a0, 0x1ac)


def _by_code(native: Native, decoder: Decoder) -> None:
    """Decode tables of addresses, which look different in each image. The code that uses them identifies them."""
    data = native.data
    known = {table['offset'] for table in decoder.tables}
    if (match := SAVED_PLL.search(data)) and match.start() in native.code:
        decoder.decode('saved_pll_registers', int.from_bytes(match[1], 'little'), lambda t: [
            t.add(f'pll[{index}]', (index - match[2][0]) * 4, 4) for index in range(match[2][0], 10)])
        at = decoder.tables[-1]['end'] if decoder.tables else 0
        if 5000 < native.word(at) < 12000:  # Picoseconds.
            decoder.decode('tv_clock_delays', at, _clock_delays)
        at = int.from_bytes(match[1], 'little') - 1
        if at in native.references and data[at] == 0x54:
            decoder.decode('tv_output', at, lambda t: t.add('output', 0, 1, 'TV-out present, like in the tv table'))
    if (match := STACK_SWITCH.search(data)) and match.start() in native.code:
        start, end = (int.from_bytes(match[group], 'little') for group in (1, 2))
        if end == start + 8 + STACK:
            decoder.decode('stack', start, _stack)
    for match in re.finditer(rb'1COD|1INI\?\?|2ATI', data):
        at = match.start()
        if at in native.code or any(table['offset'] <= at < table['end'] for table in decoder.tables):
            continue
        # `mov si, marker` and `mov [si-1], ah`
        checksum = any(data[user] == 0xbe and data[user + 3:user + 6] == b'\x88\x64\xff'
                       for user in native.references.get(at, ()))

        def section(t: _Table) -> None:
            if checksum:
                t.add('checksum', 0, 1, 'the code calculates it at startup')
            t.string('marker', checksum, len(match[0]))
            code = next((after for after in range(match.end(), match.end() + 4) if after in native.code), 0)
            if match[0] == b'1COD' and code > match.end():
                t.add('word_after_1COD', t.end - t.offset, code - match.end(), 'no instruction reads it')

        decoder.decode(f'section_{match[0][:4].decode().lower()}', at - checksum, section)
    for at, users in native.references.items():
        if at + 12 > len(data) or at in native.code or at in known:
            continue
        if any(native.code[user].name == 'mov' and native.code[user].operands[0] == 'bp' for user in users) and \
                native.word(at + 4) == native.word(at + 2) + 0x400:
            decoder.decode('font_pointers', at, _font_pointers)
        count = 0
        while at - 160 < (target := native.word(at + count * 2)) < at and native.word(target) in I2C_REGISTERS and \
                data[target + 12] in (1, 2, 4, 8, 0x40, 0x80) and (native.word(at) - target) % 13 == 0:
            count += 1
        line = next((table for table in decoder.tables if table['name'] == 'i2c_lines'), None)
        first = at
        if count == 2 and line and line['offset'] <= native.word(at) < line['end'] == at - 2 and not native.word(at - 2):
            first, count = at - 2, 3  # The first line does not exist.
        if count > 2:
            decoder.decode('i2c_line_pointers', first, values('line', 2, count, _pointer))
            start = at
            while native.word(start - 13) in I2C_REGISTERS and not any(
                    table['offset'] <= start - 13 < table['end'] for table in decoder.tables):
                start -= 13
            if start < at:
                decoder.decode('i2c_lines_2', start, _i2c_lines)


def covered(scripts: Iterable[Script], tables: Iterable[dict]) -> set[int]:
    result = {at for script in scripts for at in range(script.offset, script.end)}
    return result.union(at for table in tables for at in range(table['offset'], table['end']))


def extra_scripts(native: Native, scripts: Iterable[Script], tables: Iterable[dict], end: int = 0) -> list[Script]:
    """Decode scripts directly behind another one that nothing refers to.

    They must fill the bytes up to the next script or table. Only the options of `pll_init`, the two values in front of
    a RAM script, or zeros can follow.
    """
    data, used, result = native.data, covered(scripts, tables), []
    used.update(at for start, code in native.code.items() for at in range(start, code.end))
    trailer = native.semantics['ram_trailer'] is not None
    for script in scripts:
        start = script.end + (trailer and script.kind == 'ram')
        limit = next((at for at in range(start, min(start + 128, end or len(data))) if at in used), 0)
        found = []
        while limit - start >= 6 and start not in native.references:
            for kind in sorted(('mmio', 'pll', 'ram'), key=lambda kind: kind != script.kind):
                candidate = decode_script(data, start, kind, end=limit, name=f'{kind}_unused_{start:04x}',
                                          delay_size=mmio_delay_size(data) or 4)
                if candidate.terminated and len(candidate.instructions) > 1 and (
                        kind != 'pll' or all(i.address is None or i.address < 0x40 for i in candidate.instructions)):
                    found.append(candidate)
                    start = candidate.end + (trailer and kind == 'ram')
                    break
            else:
                break
        if data[start:limit] in (b'', b'\0', b'\0\0', b'\x01', b'\x01\x01', b'\x6f\x01'):
            result += found
    return result


def between_scripts(native: Native, scripts: Iterable[Script], tables: Iterable[dict], decoder: Decoder) -> None:
    """Decode the few bytes in front of some scripts."""
    data, used = native.data, covered(scripts, tables)
    for script in scripts:
        at = script.offset
        if script.name == 'pll_init' and at - 1 not in used and data[at - 1] < 2:
            count = 1 + (at - 2 not in used and data[at - 2] < 2)
            decoder.decode('startup_options', at - count, values(
                'option', 1, count, 'the code clears it if the system BIOS says so'
                if native.references.get(at - count) else ''))
        elif script.kind == 'ram' and data[at - 2:at] == b'\x6f\x01' and not {at - 2, at - 1} & used:
            decoder.decode(f'ram_settings_{at - 2:04x}', at - 2, _ram_settings)


def discover(native: Native, decoder: Decoder) -> None:
    """Add the tables that SIGNATURES describes to those of a decoder."""
    _by_code(native, decoder)
    names = {table['name'] for table in decoder.tables}
    taken = {at for table in decoder.tables for at in range(table['offset'], table['end'])}
    for signature in SIGNATURES:
        for match in pattern(signature.start).finditer(native.data):
            at = match.start()
            if at in taken or at in native.code or \
                    signature.used and not any(at + near in native.references for near in range(9)):
                continue
            count = len(decoder.diagnostics)
            name = f'{signature.name}_{at:04x}' if signature.name in names else signature.name
            decoder.decode(name, at, signature.layout)
            if len(decoder.diagnostics) > count:  # The bytes only look like the start of this block.
                del decoder.diagnostics[count:]
                if decoder.tables and decoder.tables[-1]['offset'] == at:
                    decoder.tables.pop()
                continue
            names.add(name)
            taken.update(range(at, decoder.tables[-1]['end']))
