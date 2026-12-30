"""Decode the data tables of a COMBIOS image that only its code points to.

Each table is found by its first bytes and accepted only if an instruction loads its address. The layouts come from the
instructions that read the tables. Names of registers follow Linux v6.12 radeon_reg.h.
"""
from __future__ import annotations

from collections.abc import Callable
from functools import partial
import re

from . import blocks
from ..binary import BiosError
from .blocks import CRTC_INDICES, DEPTH_NAMES, _registers
from .native import Native
from .power import _Reader
from .tables import Decoder, _pointer, _Table

# `mov cx, stride`, `xor ah, ah` and `mul cx`, or the same with dx: the distance between the tables of the TV standards.
TV_STRIDE = re.compile(rb'\xb9(..)\x32\xe4\xf7\xe1\x5b|\xba(..)\x32\xe4\xf7\xe2\x5a', re.DOTALL)


def _size(t: _Table, at: int) -> None:
    t.add('width', at, 2)
    t.add('height', at + 2, 2)


def _tv_mode(t: _Table, at: int, size: int) -> None:
    """Decode a mode of the TV encoder. There are three versions, which differ in size."""
    _size(t, at)
    t.add('flags', at + 4, 1)
    for name, offset in (('TV_HTOTAL', 5), ('TV_HSTART', 7), ('TV_VTOTAL', 9), ('TV_FTOTAL', 0xb), ('TV_FRESTART', 0xd),
                         ('TV_HRESTART', 0xf), ('TV_VRESTART', 0x11)):
        t.add(name, at + offset, 2, 'plus one' if name in ('TV_HTOTAL', 'TV_VTOTAL') else '')
    here = at + 0x13
    for name, sizes in (('TV_VSCALER_CNTL1', (0x2d, 0x32, 0x33)), ('TV_VSCALER_CNTL2', (0x32, 0x33)),
                        ('TV_Y_FALL_CNTL', (0x2d, 0x32)), ('TV_Y_RISE_CNTL', (0x2d, 0x32, 0x33)),
                        ('TV_Y_SAW_TOOTH_CNTL', (0x2d, 0x32, 0x33))):
        if size in sizes:
            t.add(name, here, 4)
            here += 4
    if size == 0x33:
        for name in ('tv_reference_divider', 'tv_feedback_divider', 'tv_post_divider'):
            t.add(name, here, 2)
            here += 2
    t.add('reference_divider', here, 1)
    t.add('feedback_divider', here + 1, 2)
    t.add('post_divider', here + 3, 1)
    here += size == 0x33
    # About 420 (NTSC) or 492 (PAL) lines divided by the height. The code does not read it.
    t.add('vertical_scale', here + 4, 2, lambda value: f'{value / 64:g}')
    t.add('vscaler_increment', here + 6, 2)
    t.add('pixel_doubling', here + 8, 1)
    if size == 0x32:
        t.add('HTOTAL_CNTL', here + 9, 2, lambda value: 'from TV_HTOTAL' if value == 0xffff else '')


def _crtc_mode(t: _Table, at: int, indices: tuple[int, ...]) -> None:
    _size(t, at)
    for index, number in enumerate(indices):
        t.add(f'CRTC{number:02X}', at + 4 + index, 1)


def _records(t: _Table, size: int, decode: Callable[[_Table, int], object]) -> None:
    """Decode records up to one with a width of zero."""
    at = 0
    while t.rom.word(t.offset + at):
        decode(t, at)
        at += size
        t.upto(at)
    t.add('end', at, 2)


def _lists(native: Native) -> dict[int, int]:
    """Find the lists of modes that code searches: `cmp word cs:[bx], 0` and later `add bx, size`."""
    result = {}
    for at, users in native.references.items():
        for user in users:
            code = native.data[user:user + 64]
            if code[:1] == b'\xbb' and (match := re.search(rb'\x2e\x83\x3f\0.{4,48}?\x83\xc3(.)', code, re.DOTALL)):
                result[at] = match[1][0]
    return result


def _timings(t: _Table, vertical: int, size: int) -> None:
    """Decode the horizontal and vertical timing codes that the BIOS uploads to the memory of the TV encoder."""
    for name, at, end in (('horizontal', 0, vertical), ('vertical', vertical, size)):
        count = t.add(name + '_count', at, 2)
        if at + 2 + count * 2 > end:
            raise BiosError(f'{t.name}: {count} {name} codes')
        for index in range(count):
            t.add(f'{name}[{index}]', at + 2 + index * 2, 2, lambda value: f'code {value & 0x3fff:#x}')
    t.upto(size)


def _tv(decoder: Decoder, native: Native, offset: int) -> None:
    data = native.data
    end = offset
    while data[end:end + 2].strip(b'\0'):
        end += 2
    base = min((at for at in native.references if at >= end + 6 and _loads(native, at)), default=0)
    if not base or base - end > 80:
        return

    def saved(t: _Table) -> None:
        after = _registers(t, 0)
        for index in range((base - offset - after) // 4):
            t.add(f'saved_bits[{index}]', after + index * 4, 4)

    decoder.decode('tv_saved_registers', offset, saved)
    found = TV_STRIDE.search(data)
    stride = int.from_bytes(found[1] or found[2], 'little') if found else 0
    lists = {at: size for at, size in _lists(native).items() if base < at < base + (stride or 2000)}
    # `mov cx, cs:[si+vertical]`
    vertical = next((match[1][0] for user in native.references[base]
                     if (match := re.search(rb'\x2e\x8b\x4c(.)', data[user:user + 140], re.DOTALL))), 0)
    if not vertical or not lists:
        return
    for standard in range(4):
        start = base + standard * stride
        if standard and (not stride or data[start:start + 2] != data[base:base + 2]):
            break
        suffix = f'_{standard}'
        decoder.decode('tv_timing' + suffix, start, partial(_timings, vertical=vertical, size=min(lists) - base))
        for at, size in sorted(lists.items()):
            here = start + at - base
            if size in (0x2d, 0x32, 0x33):
                decoder.decode('tv_modes' + suffix, here, partial(_records, size=size, decode=partial(_tv_mode, size=size)))
            elif size == 0xe:
                values = decoder.decode('tv_crtc' + suffix, here, partial(
                    _records, size=0xe, decode=partial(_crtc_mode, indices=(2, 3, 4, 5, 7, 9, 0x10, 0x11, 0x15, 0x16))))
                if values:  # Lists for other cards follow.
                    after = decoder.tables[-1]['end']
                    for number in range(2):
                        if _is_crtc_list(data, after):
                            decoder.decode(f'crtc_modes{suffix}_{number}', after, _crtc_modes)
                            after = decoder.tables[-1]['end']


def _crtc_modes(t: _Table) -> None:
    def record(t: _Table, at: int) -> None:
        _crtc_mode(t, at, CRTC_INDICES)
        t.add('flags', at + 18, 1)
    _records(t, 19, record)


def _is_crtc_list(data: bytes, at: int) -> bool:
    """Check for a record with a common width whose number of characters matches it."""
    if at + 6 > len(data):
        return False
    width, characters = int.from_bytes(data[at:at + 2], 'little'), data[at + 5] + 1
    return 320 <= width <= 1600 and width // 8 in (characters, characters * 2) or \
        width in (360, 720) and characters in (40, 80, 45, 90)


def _loads(native: Native, at: int) -> bool:
    """Check that an instruction loads the address into a register."""
    return any(0xb8 <= native.data[user] <= 0xbf for user in native.references.get(at, ()))


def _vbe_info(t: _Table) -> None:
    t.string('signature', 0, 4)
    t.add('version', 4, 2, lambda value: f'{value >> 8}.{value & 255}')
    for name, at in (('oem_string', 6), ('mode_list', 0xe), ('vendor_name', 0x16), ('product_name', 0x1a),
                     ('product_revision', 0x1e)):
        if name == 'mode_list':
            t.add('capabilities', 0xa, 4)
        if name == 'vendor_name':
            t.add('total_memory', 0x12, 2, lambda value: f'{value * 64} KB')
            t.add('software_revision', 0x14, 2)
        t.add(name, at, 4, lambda value: _pointer(value & 0xffff))


def _vbe_strings(t: _Table) -> None:
    for name in ('vendor_name', 'product_name', 'product_revision'):
        t.string(name, t.end - t.offset)


def _mode_info(t: _Table) -> None:
    at = 0
    for name, size in (('mode_attributes', 2), ('window_a_attributes', 1), ('window_b_attributes', 1),
                       ('window_granularity', 2), ('window_size', 2), ('window_a_segment', 2), ('window_b_segment', 2),
                       ('window_function', 4), ('bytes_per_line', 2), ('width', 2), ('height', 2), ('character_width', 1),
                       ('character_height', 1), ('planes', 1), ('bits_per_pixel', 1), ('banks', 1), ('memory_model', 1),
                       ('bank_size', 1), ('image_pages', 1), ('reserved', 1)):
        t.add(name, at, size, 'KB' if name in ('window_granularity', 'window_size') else '')
        at += size
    t.bytes('color_masks', at, 9)  # The code copies 50 bytes and then fills these in.
    t.add('frame_buffer', at + 9, 4)
    t.bytes('off_screen_memory', at + 13, 6)


def _functionality(t: _Table) -> None:
    """The table that INT 10h function 1Bh returns a pointer to, and the display combinations of function 1Ah."""
    t.add('video_modes', 0, 3)
    t.add('scan_lines', 7, 1)
    t.add('character_blocks', 8, 1)
    t.add('active_character_blocks', 9, 1)
    t.add('miscellaneous', 0xa, 2)
    t.add('save_pointer_functions', 0xe, 1)
    count = t.add('display_combinations', 0x10, 1)
    t.add('version', 0x11, 1)
    t.add('highest_code', 0x12, 1)
    for index in range(count):
        t.add(f'combination[{index}]', 0x14 + index * 2, 2, lambda value: f'codes {value & 255} and {value >> 8}')


def _mode_state(t: _Table) -> None:
    for mode in range(20):
        t.add(f'mode_{mode:02x}.colors', mode * 2, 1, lambda value: f'{value + 1 if value else 0}')
        t.add(f'mode_{mode:02x}.pages', mode * 2 + 1, 1)


def _parameter_offsets(t: _Table) -> None:
    for index in range(18 + (t.rom.span(t.offset + 54, 3) == b'\x32\x80\x07')):
        t.add('mode', index * 3, 1)
        t.add('parameter_offset', index * 3 + 1, 2)


def _ati_modes(t: _Table) -> None:
    def record(t: _Table, at: int) -> None:
        _size(t, at)
        t.add('mode', at + 4, 1)
    _records(t, 5, record)


def _tv_sync(t: _Table) -> None:
    def record(t: _Table, at: int) -> None:
        _size(t, at)
        t.add('h_sync_8bpp', at + 4, 1)
        t.add('h_sync', at + 5, 1)
        t.add('CRTC_V_SYNC_STRT_WID', at + 6, 2)
    _records(t, 8, record)


def _tv_pll(t: _Table) -> None:
    for index in range(8):
        for name, at in (('post_divider', 0), ('reference_divider', 2), ('feedback_divider', 4)):
            t.add(f'standard[{index + 1}].{name}', index * 6 + at, 2)


def _tv_standards(t: _Table) -> None:
    for index in range(7):
        for name, at in (('TV_MODULATOR_CNTL1', 0), ('TV_MODULATOR_CNTL2', 4), ('TV_DAC_CNTL', 8),
                         ('TV_PRE_DAC_MUX_CNTL', 12), ('TV_SYNC_CNTL', 16)):
            t.add(f'set[{index}].{name}', index * 20 + at, 4)


def _cleared(t: _Table) -> None:
    _registers(t, 0, end=0xffff)
    for index, depth in enumerate(DEPTH_NAMES):
        t.add('pixels_per_384_bits', 10 + index, 1, depth)


def _i2c_lines(t: _Table, count: int) -> None:
    from .decompile import register_name
    for index in range(count):
        at = index * 13
        for number in range(4):
            t.add(f'line[{index}].register[{number}]', at + number * 2, 2, lambda value: register_name('mmio', value))
        for number, name in enumerate(('output_byte', 'input_byte', 'enable_byte', 'mask_byte', 'mask')):
            t.add(f'line[{index}].{name}', at + 8 + number, 1)


SIMPLE = (
    ('dos_mode_state', re.compile(rb'(?=(?:\x0f\x08){4}\x03\x01)'), _mode_state),
    ('vga_parameter_offsets', re.compile(rb'(?=\x04\0\x01\x05\x40\x01\x06\x80\x01)'), _parameter_offsets),
    ('ati_modes', re.compile(rb'(?=\x80\x02\x90\x01\xe1)'), _ati_modes),
    ('tv_sync', re.compile(rb'(?=\x40\x01\x90\x01.\x3d)', re.DOTALL), _tv_sync),
    ('tv_pll', re.compile(rb'(?=\x05\0\x16\0\xaf\0)'), _tv_pll),
    ('tv_standards', re.compile(rb'(?=\x8c\x46\x3b\0\x91\x01)'), _tv_standards),
    ('cleared_registers', re.compile(rb'(?=\x08\x02\x0c\x02\0\x02\x04\x02\xff\xff)'), _cleared),
    ('interrupt_registers', re.compile(rb'(?=\0\x0b\x28\x02\x24\x02\x24\x03\x3c\x03)'), lambda t: _registers(t, 0)),
    ('interrupt_registers_2', re.compile(rb'(?=\x74\x07\xe0\x15\xe4\x15)'), lambda t: _registers(t, 0)),
)
I2C_LINES = re.compile(rb'(?:([\x5c-\x70]\0)\1\1\1\0\x01\x02\0[\x01\x02\x04\x08]){1,8}')


def discover(native: Native) -> tuple[list[dict], list[str]]:
    data = native.data
    decoder = Decoder(_Reader(native.image))
    decoder.rom.size = min(decoder.rom.size, len(data))
    for name, pattern, layout in SIMPLE:
        for match in pattern.finditer(data):
            if native.references.get(match.start()):
                decoder.decode(name, match.start(), layout)
                break
    at = data.find(bytes.fromhex('080848088c0898089c08'))
    if at < 0:
        at = data.find(bytes.fromhex('50005400000104018801'))
    if at >= 0 and native.references.get(at):
        _tv(decoder, native, at)
    known = {table['offset'] for table in decoder.tables}
    for at, size in sorted(_lists(native).items()):
        if size == 19 and at not in known and _is_crtc_list(data, at):
            decoder.decode(f'crtc_modes_{at:04x}', at, _crtc_modes)
    at = data.find(bytes.fromhex('10010800000000010002'))
    if at >= 16 and native.references.get(at - 16):
        decoder.decode('int10_functionality', at - 16, _functionality)
    if match := re.search(rb'VESA\0[\2\3]', data):
        if native.references.get(match.start()):
            start = match.start()
            values = decoder.decode('vbe_info', start, _vbe_info)
            if values and start < values['vendor_name'] & 0xffff < start + 128:
                decoder.decode('vbe_strings', values['vendor_name'] & 0xffff, _vbe_strings)
            found = re.compile(rb'\x1a\0\x05[\x03\x07]\x40\0\x40\0\0\xa0').search(data, start, start + 256)
            if found:
                decoder.decode('vbe_mode_info', found.start(), _mode_info)
    for match in I2C_LINES.finditer(data):
        if any(match.start() <= at < match.end() and _loads(native, at) for at in native.references):
            decoder.decode('i2c_lines', match.start(), partial(_i2c_lines, count=len(match[0]) // 13))
    # Three images have the panel list of library.py in the first 64 KB, with addresses instead of offsets.
    at = data.find(b'2ATI\0\0')
    if at >= 0 and native.references.get(at + 4) and (panels := _panels(data, at + 4)):
        decoder.decode('panel_list', at, lambda t: (t.string('signature', 0, 4), [
            t.add(f'panel[{index}]', 4 + index * 2, 2, _pointer) for index in range(len(panels) + 2)]))
        for index, panel in enumerate(panels[1:], 2):  # The first one is also the current panel of the header.
            decoder.panel(f'panel_{index}', panel)
    at = next((at for at in native.references if native.references.get(at + 0x48)
               and not any(table['offset'] <= at < table['end'] for table in decoder.tables)
               and data.startswith(b'\x11\0\x07\0\x3f\0', at)), 0)
    if at:  # The code uses these instead of the ones above if a variable is 1.
        decoder.decode('tv_timing_other', at, partial(_timings, vertical=0x26, size=0x48))
        decoder.decode('tv_mode_other', at + 0x48, lambda t: _tv_mode(t, 0, 0x33))
    blocks.discover(native, decoder)
    return decoder.tables, decoder.diagnostics


def _panels(data: bytes, at: int) -> list[int]:
    result = []
    while pointer := int.from_bytes(data[at + 2 + len(result) * 2:at + 4 + len(result) * 2], 'little'):
        if not data[pointer + 1:pointer + 9].isascii():
            return []
        result.append(pointer)
    return result
