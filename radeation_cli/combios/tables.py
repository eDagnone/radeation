"""Decode the data tables that a COMBIOS header points to. All offsets are ROM file offsets.

Layouts come from Linux v6.12 radeon_combios.c, from the xf86-video-ati multimedia table, and from the BIOS code that
reads the table. Bytes without a known meaning are listed as `unknown`, or as `zeros` if all of them are zero.
"""
from __future__ import annotations

from collections.abc import Callable
import re

from ..binary import BiosError
from .scripts import DIRECTORY
from .power import I2C_LINES, _Reader

# Header words that are not directory pointers.
HEADER_WORDS = {
    0x08: 'int10_entry', 0x0a: 'protected_mode_info', 0x0c: 'asic_init_1', 0x0e: 'integrity', 0x10: 'config_filename',
    0x12: 'boot_message', 0x16: 'pci_address', 0x18: 'code_segment', 0x1a: 'system_bios_segment', 0x1c: 'subsystem_vendor',
    0x1e: 'subsystem_device', 0x20: 'pci_device', 0x56: 'mmio_script',
}
CONNECTORS = {1: 'proprietary', 2: 'VGA', 3: 'DVI-I', 4: 'DVI-D', 5: 'composite TV', 6: 'S-Video'}
TV_STANDARDS = {1: 'NTSC', 2: 'PAL', 3: 'PAL-M', 4: 'PAL-60', 5: 'NTSC-J', 6: 'SCART PAL'}
TV_CLOCKS = {0: '29.498928713 MHz', 1: '28.63636 MHz', 2: '14.31818 MHz', 3: '27 MHz'}
DEPTHS = {1: '4 bpp', 2: '8 bpp', 3: '15 bpp', 4: '16 bpp', 5: '24 bpp', 6: '32 bpp'}  # CRTC_PIX_WIDTH encoding.


class _Table:
    def __init__(self, rom: _Reader, name: str, offset: int) -> None:
        self.rom, self.name, self.offset, self.end = rom, name, offset, offset
        self.fields = []

    def add(self, name: str, relative: int, size: int, text: str | Callable[[int], str] = '') -> int:
        """Add a little-endian number and return its value."""
        at = self.offset + relative
        value = int.from_bytes(self.rom.span(at, size), 'little')
        self.fields.append(dict(offset=at, size=size, name=name, value=value, text=text(value) if callable(text) else text))
        self.end = max(self.end, at + size)
        return value

    def bytes(self, name: str, relative: int, size: int, text: str = '') -> bytes:
        at = self.offset + relative
        value = bytes(self.rom.span(at, size))
        self.fields.append(dict(offset=at, size=size, name=name, value=value.hex(), text=text))
        self.end = max(self.end, at + size)
        return value

    def string(self, name: str, relative: int, size: int | None = None) -> str:
        at = self.offset + relative
        if size is None:
            end = self.rom.data.find(b'\0', at, self.rom.size)
            if end < 0:
                raise BiosError(f'{self.name}: unterminated string at {at:#x}')
            size = end + 1 - at
        text = bytes(self.rom.span(at, size)).split(b'\0')[0].decode('latin-1')
        self.fields.append(dict(offset=at, size=size, name=name, value=text, text=''))
        self.end = max(self.end, at + size)
        return text

    def upto(self, relative: int) -> None:
        """Set the table's length. Bytes without a field are unknown."""
        self.rom.span(self.offset, relative)
        self.end = max(self.end, self.offset + relative)

    def record(self) -> dict:
        used = {at for field in self.fields for at in range(field['offset'], field['offset'] + field['size'])}
        at = self.offset
        while at < self.end:
            start = at
            while at < self.end and at not in used:
                at += 1
            for part in re.finditer(rb'\0{4,}|(?:(?!\0{4}).)+', bytes(self.rom.data[start:at]), re.DOTALL):
                self.fields.append(dict(offset=start + part.start(), size=len(part[0]), value=part[0].hex(), text='',
                                        name='unknown' if any(part[0]) else 'zeros'))
            at += 1
        return dict(name=self.name, offset=self.offset, end=self.end,
                    fields=sorted(self.fields, key=lambda field: (field['offset'], field['size'])))


def _mhz(value: int) -> str:
    return f'{value / 100:g} MHz'


def _pointer(value: int) -> str:
    return f'at ROM {value:#06x}' if value else 'none'


def _dac(value: int) -> str:
    return f'band gap {value & 15}, DAC {value >> 4}'


def _rom_header(t: _Table) -> None:
    t.add('signature', 0, 2)
    t.add('size', 2, 1, lambda blocks: f'{blocks * 512} bytes')
    t.bytes('entry_jump', 3, 3)
    t.add('pci_data', 0x18, 2, _pointer)
    t.string('bios_signature', 0x1e, 3)  # `IBM`, which old system BIOSes look for.
    t.add('checksum', 0x21, 1, 'the bytes of the image add up to zero')
    t.string('signature_string', 0x30, 10)
    if t.rom.span(0x40, 2) == b'??':  # The marker `1INI??` in front of some code has the same two characters.
        t.string('placeholder', 0x40, 2)
    t.add('combios_header', 0x48, 2, _pointer)
    if re.fullmatch(rb'\d{4}/\d\d/\d\d \d\d:\d\d', t.rom.span(0x50, 16)):
        t.string('build_time', 0x50, 16)
    for at in (0x64, 0x68):
        t.bytes('entry_jump', at, 3)
    # The chip loads its straps and the subsystem ID from here at reset. R300 and later have two more bytes of straps.
    ids = t.rom.span(t.rom.header + 0x1c, 4)
    size = 6 if any(t.rom.span(0x76 + at, 2) == ids[at:at + 2] for at in (0, 2)) else 4
    t.bytes('straps', 0x70, size)
    t.add('subsystem_vendor', 0x70 + size, 2)
    t.add('subsystem_device', 0x72 + size, 2)
    t.upto(0x80)


def _pci_data(t: _Table) -> None:
    t.string('signature', 0, 4)
    for name, at, size in (('vendor', 4, 2), ('device', 6, 2), ('vital_product_data', 8, 2), ('length', 10, 2),
                           ('revision', 12, 1), ('class_code', 13, 3)):
        t.add(name, at, size)
    t.add('image_size', 16, 2, lambda blocks: f'{blocks * 512} bytes')
    for name, at, size in (('code_revision', 18, 2), ('code_type', 20, 1), ('indicator', 21, 1), ('reserved', 22, 2)):
        t.add(name, at, size)


def _header(t: _Table) -> None:
    names = {**{at: name for name, at in DIRECTORY.items()}, **HEADER_WORDS}
    t.add('revision', 0, 2)
    t.bytes('bios_version', 2, 4, '.'.join(str(part) for part in t.rom.span(t.offset + 2, 4)))
    size = t.add('header_size', 6, 1)
    for at in range(8, size - 1, 2):
        if at == 0x3a:
            t.string('tv_signature', at, 4)
        elif at in names:
            t.add(names[at], at, 2, _pointer if at not in range(0x16, 0x22) else '')
    t.upto(size)


def _boot_message(t: _Table) -> None:
    t.string('boot_message', 0)
    t.string('copyright', t.end - t.offset)


def _asic(t: _Table) -> None:
    t.string('asic_bus_memory', 0)  # For example `V380PCIEDGD1UN`.
    if t.rom.byte(t.end) == 0:
        t.add('padding', t.end - t.offset, 1)
    if t.rom.span(t.end, 3) in (b'OEM', b'MSI') or t.rom.span(t.end, 4).isalnum():
        t.string('oem_version', t.end - t.offset)


def _vbe_modes(t: _Table) -> None:
    """The text size of each VBE mode, and how its CRTC values and color depth are found."""
    at = 0
    while (mode := t.rom.word(t.offset + at)) == 0x6a or 0x100 <= mode < 0x200:
        t.add('vbe_mode', at, 2)
        t.add('controls', at + 2, 2)
        t.add('depth', at + 4, 1, lambda value: DEPTHS.get(value, ''))
        t.add('crtc_mode', at + 5, 1)
        t.add('last_row', at + 6, 1, lambda value: f'{value + 1} rows')
        t.add('columns', at + 7, 1, lambda value: f'{value * 8} pixels')
        t.add('character_height', at + 8, 1)
        at += 9
    if mode == 0xffff:
        t.add('end', at, 2)


def _pmid(t: _Table) -> None:
    if t.string('signature', 0, 4) != 'PMID':
        raise BiosError('protected_mode_info: missing signature')
    for index, name in enumerate(('entry_point', 'initialize', 'bios_data_selector', 'a0000_selector', 'b0000_selector',
                                  'b8000_selector', 'code_segment_selector')):
        t.add(name, 4 + index * 2, 2)
    t.add('in_protected_mode', 18, 1)
    t.add('checksum', 19, 1)


def _dac_control(t: _Table) -> None:
    """The code selects a row, keeps the AND bits of DAC_CNTL bits 8 to 15 and sets the OR bits."""
    for index in range(13):
        t.add(f'or_value[{index}]', index, 1)
        t.add(f'and_mask[{index}]', index + 13, 1)


def _color_depth(t: _Table) -> None:
    """Each row gives the highest color depth up to a memory size and a pixel clock."""
    t.add('revision', -2, 1)
    t.add('row_size', -1, 1)
    at = 0
    while t.rom.word(t.offset + at):
        t.add('width', at, 2, lambda value: f'{value * 8} pixels')
        t.add('memory_mask', at + 2, 1)
        t.add('minimum_memory', at + 3, 1, lambda value: f'{value / 2:g} MB')
        t.add('maximum_pixel_clock', at + 4, 2, lambda value: f'{value} MHz')
        t.add('maximum_depth', at + 6, 1, lambda value: DEPTHS.get(value & 15, '') + (', extra row' if value & 0x80 else ''))
        at += 7
    t.add('end', at, 2)
    t.offset -= 2


def _panel_depth(t: _Table) -> None:
    """Rows of the same kind, with one more value, that follow the color depth table."""
    t.add('revision', 0, 1)
    size = t.add('row_size', 1, 1)
    at = 2
    while t.rom.word(t.offset + at):
        t.add('width', at, 1, lambda value: f'{value * 8} pixels')
        t.add('memory_mask', at + 1, 1)
        t.add('minimum_memory', at + 2, 1, lambda value: f'{value / 2:g} MB')
        t.add('maximum_pixel_clock', at + 3, 1, lambda value: f'{value} MHz')
        t.add('maximum_depth', at + 4, 1, lambda value: DEPTHS.get(value & 15, ''))
        at += size
    t.upto(at)
    t.add('end', at, 2)


def _crtc_row(t: _Table, at: int, size: int, rate: str = '') -> None:
    """Decode a mode. The code copies the row to the stack and writes these values to the CRTC registers."""
    from .. import crt_modes
    high = t.rom.byte(t.offset + at + 17)
    t.add('mode', at, 1, lambda value: crt_modes.MODES.get(value, f'mode {value:#04x}'))
    t.add('refresh_mask', at + 2, 1, rate)
    t.add('flags', at + 4, 1, lambda value: ', '.join(filter(None, (
        'double scan' if value & 1 else '', 'interlaced' if value & 2 else ''))))
    for name, relative, shift, mask in (('h_total', 6, 0, 15), ('h_active', 7, 4, 3), ('h_sync_start', 8, 6, 3)):
        t.add(name, at + relative, 1, lambda value: f'{((high >> shift & mask) * 256 + value + 1) * 8} pixels')
    t.add('h_sync_width', at + 9, 1)
    for name, relative in (('v_total', 10), ('v_active', 12), ('v_sync_start', 14)):
        t.add(name, at + relative, 2, lambda value: f'{value + 1} lines')
    t.add('v_sync_width', at + 16, 1)
    t.add('h_high_bits', at + 17, 1)
    t.add('pixel_clock', at + 18, 2, _mhz)
    if size >= 28:
        for index, name in enumerate(('left', 'right', 'top', 'bottom')):
            t.add(name + '_border', at + 20 + index, 1)
        t.add('border_color', at + 24, 3)
        t.add('v_borders_high', at + 27, 1)


def _crtc(t: _Table) -> None:
    from .. import crt_modes
    table = crt_modes.find_combios(t.rom.data[:t.rom.size], t.rom.header)
    if not table:
        raise BiosError('crtc: mode timing table is not recognized')
    if t.rom.span(t.offset - 2, 2) == bytes((1, table['stride'])):
        t.add('revision', -2, 1)
        t.add('row_size', -1, 1)
    for index in range(table['count']):
        rate = crt_modes._rate(t.rom.data, table, t.offset + index * table['stride'])
        _crtc_row(t, index * table['stride'], table['stride'], f'{rate} Hz' if rate else '')
    t.upto(table['count'] * table['stride'])
    t.offset = t.fields[0]['offset']


def _vga_clocks(t: _Table) -> None:
    for index in range(16):
        t.add(f'clock[{index}]', index * 2, 2, _mhz)


def _pll_info(t: _Table) -> None:
    revision = t.add('revision', 0, 1)
    size = t.add('size', 1, 1)
    t.add('vga_clocks', 4, 2, _pointer)
    t.add('vga_clocks_2', 6, 2, _pointer)
    t.add('memory_clock', 8, 2, _mhz)
    t.add('core_clock', 10, 2, _mhz)
    t.add('pll_count', 0x0c, 1)
    t.add('pll_size', 0x0d, 1, 'bytes per PLL')
    for name, at in (('pixel_pll', 0x0e), ('core_pll', 0x1a), ('memory_pll', 0x26)):
        t.add(name + '_reference', at, 2, _mhz)
        t.add(name + '_reference_divider', at + 2, 2)
        t.add(name + '_minimum', at + 4, 4, _mhz)
        t.add(name + '_maximum', at + 8, 4, _mhz)
    if revision > 9:
        t.add('pixel_pll_2_revision', 0x32, 1)
        t.add('pixel_pll_2_size', 0x33, 1)
        t.add('pixel_pll_2_reference', 0x34, 2, _mhz)
        for index, name in enumerate(('input_minimum', 'input_maximum', 'minimum', 'maximum')):
            t.add('pixel_pll_2_' + name, 0x36 + index * 4, 4, _mhz)
    t.upto(size)


def _standards(value: int) -> str:
    return ', '.join(name for index, name in TV_STANDARDS.items() if value >> index - 1 & 1)


def _tv(t: _Table) -> None:
    t.string('signature', 0, 3)
    revision = t.add('revision', 3, 1)
    size = t.add('size', 4, 1)
    t.add('output', 6, 1, lambda value: {0x54: 'TV-out ready', 0x4e: 'TV-out not set up yet'}.get(value, ''))
    t.add('standard', 7, 1, lambda value: TV_STANDARDS.get(value & 15, ''))
    t.add('capabilities', 9, 1, lambda value: 'reference clock ' + TV_CLOCKS[value >> 2 & 3])
    t.add('reported_standards', 10, 1, _standards)
    t.add('standards', 11, 1, _standards)
    if revision > 4:
        for index, name in enumerate(('ps2', 'pal', 'ntsc')):
            t.add(name + '_band_gap', 12 + index * 2, 1)
            t.add(name + '_dac', 13 + index * 2, 1)
    elif revision > 1:
        for index, name in enumerate(('ps2', 'pal', 'ntsc')):
            t.add(name + '_adjustment', 12 + index, 1, _dac)
    t.upto(size)


def _sized(t: _Table) -> None:
    """A table that only states its revision and size."""
    t.add('revision', 0, 1)
    t.upto(t.add('size', 1, 1))


def _tv_patch(t: _Table) -> None:
    _sized(t)
    if t.end - t.offset >= 12 and t.rom.byte(t.offset + 9) == 0xe9:
        t.bytes('patch_jump', 9, 3, _pointer(t.offset + 12 + t.rom.word(t.offset + 10) & 0xffff))
    elif t.end - t.offset >= 12 and t.rom.byte(t.offset + 9) == 0xe8:
        t.bytes('patch_call', 9, 3, _pointer(t.offset + 12 + t.rom.word(t.offset + 10) & 0xffff))
    elif t.end - t.offset >= 11 and t.rom.byte(t.offset + 9) == 0xeb:
        t.bytes('patch_jump', 9, 2, _pointer(t.offset + 11 + t.rom.byte(t.offset + 10)))


def _dfp(t: _Table) -> None:
    """The code uses the first PLL value whose maximum clock is not below the pixel clock."""
    revision = t.add('revision', 0, 1)
    size = t.add('size', 1, 1)
    if (revision, size) == (2, 4):
        t.add('panel_timing_buffer', 2, 2, _pointer)
    if revision not in (3, 4) or size < 16:
        t.upto(max(size, 2))
        return
    t.add('panel_timing_buffer', 2, 2, _pointer)
    count = t.add('entries', 5, 1)
    end = size - 12 if revision == 4 else size
    wide = end == 16 + 10 * count  # Up to R300. Each entry has two values, and the code reads the first one.
    at = 8
    if not wide:
        t.add('tmds_pll_default', at, 4)
        at += 4
    for index in range(count + 1):
        for name in ('tmds_pll', 'tmds_pll_2')[:1 + wide]:
            if at + 4 <= end:
                t.add(f'{name}[{index}]', at, 4)
                at += 4
        if at + 2 <= end:
            t.add(f'maximum_clock[{index}]', at, 2, _mhz)
            at += 2
    if revision == 4:
        t.add('pll_reference', end, 2, _mhz)
        t.add('pll_reference_divider', end + 2, 2)
        t.add('pll_minimum', end + 4, 4, _mhz)
        t.add('pll_maximum', end + 8, 4, _mhz)
    t.upto(size)


def _hw_config(t: _Table) -> None:
    if t.string('signature', 0, 4) != '$ATI':
        raise BiosError('hw_config: missing signature')
    t.add('revision', 4, 1)
    size = t.add('size', 5, 1)
    t.add('outputs', 6, 1)  # The laptop code sets it to 0Fh if there is no panel.
    t.upto(size)


def _connector(t: _Table) -> None:
    def text(value: int) -> str:
        kind = value >> 12
        ddc = I2C_LINES.get(value >> 8 & 15, 'none')
        outputs = []
        if kind in (2, 3):
            outputs.append('CRT DAC' if not value & 1 else 'TV DAC')
        if kind in (1, 3, 4):
            outputs.append('external TMDS' if value & 16 else 'internal TMDS')
        return f'{CONNECTORS.get(kind, "unknown type")}, DDC {ddc}' + ''.join(', ' + output for output in outputs)
    t.add('revision', 0, 1, lambda value: f'{value >> 4}')
    count = t.add('count', 1, 1, lambda value: f'{value & 15}') & 15
    for index in range(count):
        t.add(f'connector[{index}]', 2 + index * 2, 2, text)


def _multimedia(t: _Table) -> None:
    t.add('revision', -2, 1)
    size = t.add('size', -1, 1)
    for index, name in enumerate(('tuner_type', 'audio_chip', 'product_id', 'tuner_voltage_teletext_fm', 'i2s_config',
                                  'video_decoder_type', 'video_decoder_host_config')):
        t.add(name, index, 1)
    for index in range(size - 7):
        t.add(f'video_input[{index}]', 7 + index, 1)
    t.offset -= 2


def _lcd(t: _Table) -> None:
    t.add('revision', 0, 1)
    t.string('panel', 1, 24)
    # The first values have the order of the VBE/FP panel information.
    for name, at, size in (('width', 0x19, 2), ('height', 0x1b, 2), ('panel_type', 0x1d, 2), ('red_bits', 0x1f, 1),
                           ('green_bits', 0x20, 1), ('blue_bits', 0x21, 1), ('reserved_bits', 0x22, 1),
                           ('flags', 0x23, 1), ('power_delay', 0x24, 1), ('system_settings', 0x25, 1)):
        t.add(name, at, size)
    t.add('options', 0x26, 2)
    for name, at, size in (('vcc_delay', 0x2c, 2), ('reference_divider', 0x2e, 2), ('post_divider', 0x30, 1),
                           ('feedback_divider', 0x31, 2), ('spread_spectrum', 0x33, 1)):
        t.add(name, at, size)
    t.add('spread', 0x34, 2, lambda value: f'{value / 100:g}%')
    t.add('backlight_level', 0x36, 1)
    t.add('sequence_delays', 0x38, 1, lambda value: f'DIGON {value & 15}, backlight {value >> 4}')
    t.add('panel_setup', 0x39, 4, lambda value: ', '.join(
        [f'{24 if value & 16 else 18}-bit', 'dual channel' if value & 1 else 'single channel']))
    t.add('refresh_rate', 0x3d, 1, lambda value: f'number {value >> 3}')
    t.add('refresh_rate_mask', 0x3e, 2)
    modes = _lcd_modes(t.rom, t.offset)
    for index, _ in enumerate(modes):
        t.add(f'mode[{index}]', 0x40 + index * 2, 2)
    t.add('mode_end', 0x40 + len(modes) * 2, 2)


def _is_relative(rom: _Reader, table: int, modes: list[int]) -> bool:
    return bool(modes) and rom.word(table + 0x40) == 0x42 + 2 * len(modes)


def _lcd_modes(rom: _Reader, table: int) -> list[int]:
    """Return the timing records. A pointer counts from the start of the table if the first record follows the list."""
    pointers = []
    while len(pointers) < 32 and (pointer := rom.word(table + 0x40 + len(pointers) * 2)):
        pointers.append(pointer)
    base = table if _is_relative(rom, table, pointers) else 0
    return [base + pointer for pointer in pointers]


def _lcd_timing(t: _Table, at: int, prefix: str = '') -> None:
    """Decode a panel timing. The high bits of the sizes hold the borders around an image without scaling."""
    t.add(prefix + 'pixel_clock', at, 2, _mhz)
    t.add(prefix + 'pixel_clock_2', at + 2, 2, _mhz)
    t.add(prefix + 'h_total', at + 8, 2, lambda value: f'{((value & 0x1ff) + 1) * 8} pixels, left border {(value >> 10) * 8}')
    t.add(prefix + 'h_active', at + 10, 2,
          lambda value: f'{((value & 0x1ff) + 1) * 8} pixels, right border {(value >> 10) * 8}')
    t.add(prefix + 'h_sync_start', at + 12, 2, lambda value: f'{(value & 0x1ff) * 8} pixels')
    t.add(prefix + 'h_sync_width', at + 14, 1, lambda value: f'{value * 8} pixels')
    high = t.rom.byte(t.offset + at + 21)
    t.add(prefix + 'v_total', at + 15, 2,
          lambda value: f'{(value & 0x7ff) + 1} lines, top border {(high & 15) << 5 | value >> 11}')
    t.add(prefix + 'v_active', at + 17, 2,
          lambda value: f'{(value & 0x7ff) + 1} lines, bottom border {(high >> 4) << 5 | value >> 11}')
    t.add(prefix + 'v_sync', at + 19, 2, lambda value: f'start {value & 0x7ff}, width {value >> 11}')
    t.add(prefix + 'v_borders_high', at + 21, 1)


def _lcd_mode(t: _Table, base: int) -> None:
    t.add('width', 0, 2)
    t.add('height', 2, 2)
    t.add('flags', 4, 1)
    scaled = [t.add(name, at, 2) for name, at in (('timing_2', 5), ('timing_3', 7))]
    _lcd_timing(t, 9)
    for name, pointer in zip(('timing_2.', 'timing_3.'), scaled):
        if pointer:
            at = base + pointer - t.offset
            _lcd_timing(t, at, name)
            t.add(name + 'h_stretch_ratio', at + 22, 2, lambda value: f'{value / 4096:.3f}')
            t.add(name + 'v_stretch_ratio', at + 28, 2, lambda value: f'{value / 4096:.3f}')
            # The layout of VERT_STRETCHING and EXT_VERT_STRETCH in the Rage LCD chips. The code here does not read them.
            t.add(name + 'line_ratios', at + 24, 4, lambda value: 'share of the panel height: ' + ', '.join(
                f'{(value >> shift & 0x3ff) / 1024:.3f} for {lines} lines' for shift, lines in ((0, 350), (10, 400), (20, 480))))
            t.add(name + 'line_ratio_600', at + 30, 2, lambda value: f'{(value & 0x3ff) / 1024:.3f} for 600 lines')
            t.upto(at + 32)


MODE_RECORD = 63  # Bytes with one scaled timing.
MOBILE = {0x11: 'powerplay', 0x13: 'gpio', 0x15: 'lcd_ddc', 0x17: 'tmds_power'}


def _mobile(t: _Table) -> None:
    t.add('revision', 0, 1)
    size = t.add('size', 1, 1)
    for at, name in MOBILE.items():
        if at + 2 <= size:
            t.add(name, at, 2, _pointer)
    t.upto(size)


def _powerplay(t: _Table) -> None:
    revision = t.add('revision', 0, 1)
    size = t.add('size', 1, 1)
    t.add('ram_script', 3, 2, _pointer)
    stride = 17 if revision > 6 else 16
    for index in range(t.add('count', 2, 1)):
        at = 5 + index * stride
        t.add(f'state[{index}].flags', at, 2)
        t.add(f'state[{index}].memory_clock', at + 2, 4, _mhz)
        t.add(f'state[{index}].core_clock', at + 6, 4, _mhz)
        if revision < 6:
            t.add(f'state[{index}].voltage_register', at + 11, 2, lambda value: f'{value * 4:#x}')
            t.add(f'state[{index}].voltage_bit', at + 13, 1)
        else:
            t.add(f'state[{index}].voltage_pins', at + 11, 1)
            t.add(f'state[{index}].voltage_table', at + 12, 2, _pointer)
        if revision > 4:
            t.add(f'state[{index}].flags_2', at + 14, 2)
        if revision > 6:
            t.add(f'state[{index}].pcie_lanes', at + 16, 1)
    t.upto(size)


# Desktop images have the pin defaults of the mobile images too, but no pointer to them.
DESKTOP_GPIO = re.compile(rb'\x01[\x0d-\xfd][\x01-\x19]\x60\0{7}\x03\0\x64\0{7}\x03\0', re.DOTALL)


def _gpio(t: _Table) -> None:
    t.add('revision', 0, 1)
    t.add('size', 1, 1)
    count = t.add('count', 2, 1)
    # Some desktop images have more records than this number, which agree with the size.
    for index in range(max(count, (t.rom.byte(t.offset + 1) - 3) // 10)):
        t.add(f'register[{index}]', 3 + index * 10, 2)
        t.add(f'and_mask[{index}]', 5 + index * 10, 4)
        t.add(f'or_value[{index}]', 9 + index * 10, 4)


def _lcd_ddc(t: _Table) -> None:
    t.add('revision', 0, 1)
    size = t.add('size', 1, 1)
    t.add('line', 2, 1, lambda value: I2C_LINES.get(value, 'none'))
    t.add('clock_mask', 3, 4)
    t.add('data_mask', 7, 4)
    t.upto(size)


def _tmds_power(t: _Table) -> None:
    t.add('revision', 0, 1)
    size = t.add('size', 1, 1)
    t.add('power_on', 2, 2, _pointer)
    t.add('power_off', 4, 2, _pointer)
    t.upto(size)


def _mem_config(t: _Table) -> None:
    """Memory sizes to try, up to a zero. The RAM reset streams follow."""
    t.add('table_size', -3, 1, 'outdated in many images')
    t.add('unknown', -2, 1)
    revision = t.add('revision', -1, 1)
    at = 0
    while t.rom.byte(t.offset + at):
        t.add('memory_size', at, 1, lambda value: f'{value * 2} MB' if revision else f'code {value:#x}')
        t.add('address_mapping', at + 1, 1)
        at += 2
    t.add('end', at, 1)
    _ram_settings(t, at + 1)
    t.offset -= 3


def _ram_settings(t: _Table, at: int = 0) -> None:
    """The two values in front of a RAM script. The code has the same values as constants and does not read these."""
    t.add('mode_register_mask', at, 1)
    t.add('script_count', at + 1, 1)


def _save_mask(t: _Table) -> None:
    """Register bits that the code clears in a saved copy of the registers."""
    at = 0
    for page in range(3):
        while index := t.rom.byte(t.offset + at):
            from .decompile import register_name
            base = page << 8 | index & 0xfc
            shift = (index & 3) * 8
            t.add('register', at, 1, f'{register_name("mmio", base)}, bits {shift} to {shift + 15}')
            t.add('cleared_bits', at + 1, 2)
            at += 3
        t.add('page_end', at, 1)
        at += 1


def _reserved_mem(t: _Table) -> None:
    """Blocks at the end of the memory. The first value is the distance from the end to the start of the block."""
    at = 0
    while t.rom.word(t.offset + at):
        t.add('distance_from_end', at, 2)
        t.add('size', at + 2, 2)
        at += 4
    t.add('end', at, 2)


def _misc(t: _Table) -> None:
    revision = t.add('revision', 0, 1)
    t.add('format', 1, 1)
    size = t.add('size', 2, 1)
    for name, at in (('asic_init_3', 3), ('asic_init_4', 5), ('detected_mem', 7), ('asic_init_5', 9)):
        if at < 2 + size and (at < 9 or revision == 2):
            t.add(name, at, 2, _pointer)
    t.upto(2 + size)


def _detected_mem(t: _Table) -> None:
    t.add('revision', 0, 1)
    t.add('mem_cntl', 1, 4)
    t.add('memory_size', 5, 2, lambda value: f'{value} MB')


def _crt(t: _Table) -> None:
    revision = t.add('revision', 0, 1) & 3
    size = t.add('size', 1, 1)
    if revision < 2:
        t.add('crt_dac_adjustment', 2, 1, _dac)
        t.add('tv_dac_adjustment', 3, 1, _dac)
    else:
        for index, name in enumerate(('crt_dac_band_gap', 'crt_dac', 'tv_dac_band_gap', 'tv_dac')):
            t.add(name, 2 + index, 1)
    if size == 7:
        t.add('pin', 5, 2, _pointer)
    t.upto(size)


def _pin(t: _Table) -> None:
    """One pin of the chip: the register that drives it, by offset or by number, and the bit."""
    from .decompile import register_name
    t.add('revision', 0, 1)
    size = t.add('size', 1, 1)
    t.add('register', 2, 2, lambda value: register_name('mmio', value if value >= 0x100 else value * 4))
    t.add('bit', 4, 1, lambda value: f'{value & 31}')
    t.upto(size)


def _overdrive(t: _Table) -> None:
    revision = t.add('revision', 0, 1)
    size = t.add('size', 1, 1)
    at = 4 if revision else 3
    t.add('thermal_controller', at, 1)
    t.add('i2c_line', at + 1, 1, lambda value: I2C_LINES.get(value & 0x3f, ''))
    t.add('i2c_address', at + 2, 1, lambda value: f'7-bit address {value >> 1:#x}')
    if not revision:
        t.add('states', 8, 1)
        for index, row in enumerate(range(9, size - 5, 6)):
            if not (record := t.rom.word(t.offset + row + 4)):
                break
            t.add(f'state[{index}].minimum_temperature', row, 1, '')
            t.add(f'state[{index}].maximum_temperature', row + 1, 1, '')
            for name, relative in (('state_when_cooler', 2), ('state_when_hotter', 3)):
                t.add(f'state[{index}].{name}', row + relative, 1, lambda value: 'none' if value == 0xff else '')
            t.add(f'state[{index}].record', row + 4, 2, _pointer)
            if record >= t.offset + 9:
                t.add(f'state[{index}].flags', record - t.offset, 2)
                for name, relative in (('memory_clock', 2), ('core_clock', 6)):
                    t.add(f'state[{index}].{name}', record + relative - t.offset, 4, _mhz)
    t.upto(size)


def _fan(t: _Table) -> None:
    t.add('revision', 0, 1)
    size = t.add('size', 1, 1)
    t.add('i2c_address', 2, 1, lambda value: f'7-bit address {value >> 1:#x}')
    t.add('kind', 3, 1, 'the code runs the list only if this is 5')
    for at in range(4, size - 2, 3):
        t.add('register', at, 1)
        t.add('operation', at + 1, 1)
        t.add('value', at + 2, 1)
    t.add('end', size - 2, 2)


def _mem_clk(t: _Table) -> None:
    at = 0
    names = {3: 'pll_script', 4: 'mmio_script', 5: 'ram_script', 6: 'mc_script'}
    while (operation := t.rom.byte(t.offset + at)) != 0xff:
        if operation == 1:
            t.add('range', at, 1)
            t.add('minimum_clock', at + 1, 2, _mhz)
            t.add('maximum_clock', at + 3, 2, _mhz)
            at += 5
        elif operation in names:
            t.add('operation', at, 1, names[operation])
            t.add(names[operation], at + 1, 2, _pointer)
            at += 3
        else:
            raise BiosError(f'mem_clk: unknown operation {operation:#x}')
    t.add('end', at, 1)


# Commands of the external TMDS scripts: operand sizes. Linux v6.12 radeon_combios_external_tmds_setup.
TMDS_COMMANDS = {
    'power': {0: ('mmio', 4), 2: ('mmio', 4, 4), 3: ('delay_us', 2), 4: ('delay_ms', 2), 6: ('i2c_address', 1, 1)},
    'setup': {0: ('mmio', 4), 2: ('mmio', 4, 4), 4: ('delay_us', 2), 5: ('pll', 4, 4), 6: ('i2c', 1)},
}


def _tmds_commands(t: _Table, at: int, kind: str, count: int | None = None) -> int:
    from .decompile import register_name
    while count is None or count > 0:
        command = t.rom.word(t.offset + at)
        if count is None and command == 0xffff:
            t.add('end', at, 2)
            return at + 2
        if command >> 13 not in TMDS_COMMANDS[kind]:
            raise BiosError(f'{t.name}: unknown command {command:#06x} at {t.offset + at:#x}')
        space, *sizes = TMDS_COMMANDS[kind][command >> 13]
        index = command & 0x1fff
        text = (register_name(space, index * (4 if space == 'mmio' else 1)) if space in ('mmio', 'pll') else
                f'I2C register {index:#x}' if space == 'i2c' else
                f'I2C 7-bit address {(index & 0xff) >> 1:#x}' if space == 'i2c_address' else space)
        t.add('command', at, 2, text)
        at += 2 if space != 'i2c_address' else 2
        for size, name in zip(sizes, ('value',) if len(sizes) == 1 else
                              ('register', 'value') if space == 'i2c_address' else ('and_mask', 'or_value')):
            t.add(name, at, size)
            at += size
        count = count - 1 if count is not None else None
    return at


def _tmds_sequence(t: _Table) -> None:
    revision = t.add('revision', 0, 1)
    if revision < 2:
        raise BiosError(f'{t.name}: unsupported revision {revision}')
    t.add('size', 1, 2)
    _tmds_commands(t, 4, 'power', t.add('count', 3, 1))


def _ext_tmds(t: _Table) -> None:
    t.add('revision', 0, 1)
    t.add('size', 1, 1)
    t.add('i2c_address', 6, 1, lambda value: f'7-bit address {value >> 1:#x}')
    t.add('i2c_line', 7, 1, lambda value: I2C_LINES.get(value & 7, ''))
    t.add('flags', 9, 1)
    _tmds_commands(t, 10, 'setup')


DECODERS = {
    'dac': _dac_control, 'color_depth': _color_depth, 'crtc': _crtc, 'pll_info': _pll_info, 'tv': _tv,
    'tv_patch': _tv_patch, 'dfp': _dfp, 'hw_config': _hw_config, 'connector': _connector, 'multimedia': _multimedia,
    'lcd': _lcd, 'mobile': _mobile, 'mem_config': _mem_config, 'save_mask': _save_mask, 'reserved_mem': _reserved_mem,
    'misc': _misc, 'crt': _crt, 'overdrive': _overdrive, 'fan': _fan, 'mem_clk': _mem_clk, 'ext_tmds': _ext_tmds,
    'component_video': _sized, 'oem': _sized, 'bios_support': _asic,
    # Tables that no image in the test set has. Linux reads none of them for these cards.
    'integrated': _sized, 'ext_dac': _sized, 'edid': _sized, 'power_connector': _sized, 'i2c': _sized,
}


class Decoder:
    """Collect the tables of one image and the problems found in them."""

    def __init__(self, rom: _Reader) -> None:
        self.rom, self.tables, self.diagnostics = rom, [], []

    def decode(self, name: str, offset: int, layout: Callable[[_Table], object]) -> dict[str, int]:
        table = _Table(self.rom, name, offset)
        try:
            self.rom.span(offset, 1)
            if offset < 0x50 and name != 'rom_header':
                raise BiosError(f'{name}: invalid pointer {offset:#x}')
            layout(table)
        except BiosError as error:
            self.diagnostics.append(str(error))
            if not table.fields:
                return {}
        self.tables.append(table.record())
        return {field['name']: field['value'] for field in table.fields}

    def panel(self, name: str, offset: int, end: int = 0) -> dict[str, int]:
        """Decode a table with the settings of a laptop panel, and its timings."""
        values = self.decode(name, offset, _lcd)
        if values:
            modes = _lcd_modes(self.rom, offset)
            base = offset if _is_relative(self.rom, offset, modes) else 0
            for index, mode in enumerate(modes):
                self.decode(f'{name}_mode_{index}', mode, lambda t: _lcd_mode(t, base))
            # Some records between these are not in the list.
            ends = [self.tables[index - len(modes)]['end'] for index in range(len(modes))]
            for index, (at, following) in enumerate(zip(ends, modes[1:])):
                while 0 < following - at <= MODE_RECORD * 8 and (following - at) % MODE_RECORD == 0:
                    self.decode(f'{name}_mode_{index}_unused_{at:04x}', at, lambda t: _lcd_mode(t, base))
                    at += MODE_RECORD
            if options := values.get('options'):
                self.decode(name + '_options', base + options,
                            lambda t: (t.add('revision', 0, 1), t.upto(max(3, end - t.offset))))
            elif modes and self.rom.byte(ends[-1]) == 1 and self.rom.byte(ends[-1] + 2) == 0:
                self.decode(name + '_options', ends[-1], lambda t: (t.add('revision', 0, 1), t.upto(3)))
        return values


def discover(data: bytes | bytearray) -> tuple[list[dict], list[str]]:
    """Decode every table that the header, the mobile table and the misc table point to."""
    rom = _Reader(data)
    decoder = Decoder(rom)
    tables, decode = decoder.tables, decoder.decode

    decode('rom_header', 0, _rom_header)
    decode('pci_data', rom.word(0x18), _pci_data)
    header = decode('combios_header', rom.header, _header)
    for name, layout in (('config_filename', lambda t: t.string('config_filename', 0)), ('boot_message', _boot_message),
                          ('protected_mode_info', _pmid), ('integrity', lambda t: t.bytes('data', 0, 64))):
        if header.get(name):
            decode(name, header[name], layout)
    # No pointer leads to this table. It starts with modes 6Ah and 102h, or with mode 182h behind a mode list.
    if match := re.search(rb'\x6a\0\x6a\0\x01\x6a\x29\x64\x0e\x02\x01|(?<=\xff\xff)\x82\x01\x6b\xa0\x02\xe2', data[:rom.size]):
        decode('vbe_modes', match.start(), _vbe_modes)
    def follow(name: str, layout: Callable[[_Table], object]) -> None:
        """Decode a table and the tables that belong to it."""
        values = decoder.panel(name, header[name]) if name == 'lcd' else decode(name, header[name], layout)
        if name == 'mobile':
            for child, child_layout in zip(MOBILE.values(), (_powerplay, _gpio, _lcd_ddc, _tmds_power)):
                if values.get(child):
                    found = decode(child, values[child], child_layout)
                    for sequence in ('power_on', 'power_off'):
                        if child == 'tmds_power' and found.get(sequence):
                            decode('tmds_' + sequence, found[sequence], _tmds_sequence)
        elif name == 'pll_info':
            decode('vga_clocks', values.get('vga_clocks', 0), _vga_clocks)
            decode('vga_clocks_2', values.get('vga_clocks_2', 0),
                   lambda t: [t.add(f'clock[{index}]', index * 2, 2, _mhz) for index in range(4)])
        elif name == 'color_depth' and rom.span(tables[-1]['end'], 2) == b'\x02\x06':
            decode('color_depth_2', tables[-1]['end'], _panel_depth)
        elif name == 'dfp' and values.get('panel_timing_buffer'):
            decode('panel_timing_buffer', values['panel_timing_buffer'],
                   lambda t: t.bytes('edid_detailed_timing', 0, 18, 'filled in at startup'))
        if name == 'mem_clk':
            scripts = [field['value'] for field in tables[-1]['fields']
                       if field['name'] in ('pll_script', 'mmio_script', 'mc_script') and field['value'] >= 0x50]
            if scripts and rom.word(min(scripts) - 2) == header[name] - min(scripts):
                decode('mem_clk_script_size', min(scripts) - 2, lambda t: t.add('size', 0, 2))
        elif name == 'crt' and values.get('pin') and rom.word(values['pin']) == 0x500:
            decode('crt_pin', values['pin'], _pin)
        elif name == 'misc' and values.get('detected_mem'):
            decode('detected_mem', values['detected_mem'], _detected_mem)

    if rom.word(rom.header - 2) == rom.byte(rom.header + 6):
        decode('combios_header_size', rom.header - 2, lambda t: t.add('size', 0, 2))
    for name, layout in DECODERS.items():
        if header.get(name):
            try:
                follow(name, layout)
            except BiosError as error:
                decoder.diagnostics.append(str(error))
    if 'gpio' not in {table['name'] for table in tables} and (match := DESKTOP_GPIO.search(data[:rom.size])):
        decode('gpio', match.start(), _gpio)
    return tables, decoder.diagnostics


def format_tables(tables: list[dict]) -> list[str]:
    lines = []
    for table in tables:
        lines.append(f'\n{table["name"]} @ {table["offset"]:#06x} to {table["end"]:#06x}')
        for field in table['fields']:
            value = field['value']
            shown = value if isinstance(value, str) and field['name'] in ('unknown',) else \
                repr(value) if isinstance(value, str) else f'{value:#0{2 + 2 * field["size"]}x}'
            lines.append(f'  {field["offset"]:04x}  {field["name"]} = {shown}' + (f'  ({field["text"]})' if field['text'] else ''))
    return lines
