"""ATI cards from before the Rage: mach64 GX and CX, Mach32, 8514/Ultra, Mach8, VGA Wonder and EGA Wonder.

Most of these are ISA and VLB cards without PCI data. ATI's signature and the family in the header identify all of
them, whatever their PCI ID or chip is. The header bytes are described in VGADOC's ATI.TXT. docs/early.md lists the
sources of each register.
"""
import base64
import hashlib
import re
from pathlib import Path

from ..combios import controls as combios_controls
from . import vga_modes
from ..binary import BiosError
from ..gcn import encode_field
from ..gcn_fields import Fields

SCHEMA = 'atombios-early-v1'
SIGNATURE = b' 761295520'
PAGE = 0x1000
CHIPS = {0x30: '38800', 0x31: '18800', 0x32: '18800-1', 0x33: '28800-2', 0x34: '28800-4', 0x35: '28800-5', 0x36: '28800-6',
         0x61: '68800', 0x62: '68800', 0x63: '68800', 0x20: '88800'}

# Frequencies of the pixel clock sources in 10 kHz. 0 is an external input, or differs between ATI's clock chips.
# https://www.x.org/pub/X11R6.8.0/doc/ati5.html lists the chips 18810, 18811-0 and 18811-1.
CRYSTALS = (5018, 5664, 0, 4490, 4490, 5018, 0, 3600, 0, 0, 0, 0, 0, 0, 0, 0)
WONDER_CLOCKS = (4295, 4877, 0, 3600, 5035, 5664, 0, 4490, 3024, 3200, 0, 0, 4000, 0, 7500, 6500)
MACH32_CLOCKS = (0, 0, 0, 3600, 5035, 5664, 0, 4490, 0, 3200, 11000, 8000, 3991, 0, 7500, 6500)
# The EGA Wonders have several crystals. Bits 2 and 3 of the Misc output select one. The BIOS moves bit 7 of the
# sequencer byte to a divider (3 or 2) and bit 7 of the map mask to another crystal. The keys are the map mask bit,
# bits 7 and 4 of the sequencer byte and the Misc bits. Combinations that no BIOS uses are left out.
# First card: 14.318 MHz, 48.771 / 3 or 2, 54 / 3 or 2. Later cards: 14.318, 16.257, 25.175, 32.514, 56.644 / 3 or 2.
EGA_CLOCKS = {ord('N'): {0: 1432, 1: 1626, 2: 1800, 3: 1800, 9: 2439, 11: 2700, 27: 2700},
              ord('S'): {0: 1432, 1: 1626, 2: 2518, 3: 1888, 6: 2518, 14: 2518, 15: 2832, 21: 3251, 29: 3251}}
# Code that sets the pixel clock divider of a record if its bits 6 and 7 of the sequencer byte are 0
DIVIDER = re.compile(rb'\x26\x8a\x67\x05\x80\xe4\xc0(?:\x0a\xe4|\x80\xfc\0)\x75.\x26\x8a\x47\x09\x24\x0c\x3c\x04\x7f.'
                     rb'\x26\xf6\x47\x08(?P<select>.)\x75.(?:\x26\xf6\x47\x37(?P<extension>.)\x75.)?\x8a\xe1\xb0\xb8',
                     re.DOTALL)

# mach64 GX: load the 16 entries of the frequency table into the clock chip.
LOAD_SOURCES = re.compile(rb'\xb9\x10\0\xbb(?P<table>..)\x53\x51\x2e\x8b\x1f\xe8', re.DOTALL)
# Limits of the frequency calculation
SOURCE_LIMITS = re.compile(rb'\x81\xfb(?P<minimum>..)\x77\x05\xbb(?P=minimum)\xeb.\x81\xfb(?P<maximum>..)\x72\x03\xbb(?P=maximum)', re.DOTALL)
# Memory clock at power-on: 20.25 MHz, then the clock for the memory type. Entry 0x13 of the clock chip drives the memory.
GX_CLOCK = re.compile(rb'\xbb\xe9\x07\xb5\x13\xe8..\xbb(?P<vram>..)(?:\xe8..\x74\x03\xbb(?P<dram>..))?\xb5\x13[\xeb\xe9]', re.DOTALL)
# MEM_CNTL (port 0x52EC) in the list of power-on register values, and the later cycle length for the memory type
GX_MEMORY = re.compile(rb'\xec\x52(?P<value>..)(?:\xef\x1e|\xec\x66)', re.DOTALL)
GX_CYCLE = re.compile(rb'\xb3(?P<vram>[\0\x02\x04])\xe8..\x74\x02\xb3(?P<dram>[\0\x02\x04])\xba\xed\x52\xec\x24\xf9\x0a\xc3\xee', re.DOTALL)

# Mach32: rows with the bits of MISC_OPTIONS (0x36EE) and LOCAL_CNTL (0x32EE) for each memory type
MACH32_MEMORY = re.compile(rb'\xbf(?P<table>..)\x03\xf8.{0,40}?\xba\xee\x36\xed\x25\x7f\0\x2e\x0b\x05\xef'
                           rb'\xba\xee\x32\xed\x25\x80\x03\x2e\x0b\x45\x02\xef', re.DOTALL)
# The first BIOSes have the values in the code.
MACH32_CONSTANTS = re.compile(rb'\xef\xbb(?P<local>..)\xba\xee\x12\xec\x24\x70\x3c\x10\x74\x02\xb3(?P<other>.)'
                              rb'\x8b\xc3\xba\xee\x32\xef', re.DOTALL)
# Code that replaces some of these bits later
REPLACE_MISC = b'\xba\xef\x36\xb0\xf0\xee'
REPLACE_LOCAL = re.compile(rb'\xba\xee\x32\xec\x24(?P<mask>[\xf8\xfc])')
MACH32_TYPES = ('256Kx4 DRAM', '256Kx4 VRAM', '256Kx16 VRAM', '256Kx16 DRAM')

FLAG = ('Off', 'On')
GX_TIMINGS = (  # Key, name, bit, bits, choices, description
    ('trc', 'tRC', 9, 2, ('5 cycles', '6 cycles', '7 cycles'), 'Length of a memory cycle outside page mode.'),
    ('read_latch', 'Read data latch', 4, 1, FLAG, None),
    ('read_latch_delay', 'Read data latch delay', 5, 1, FLAG, 'Latches read data half a memory clock later.'),
    ('serial_latch', 'Serial port latch', 6, 1, FLAG, None),
    ('serial_latch_delay', 'Serial port latch delay', 7, 1, FLAG, 'Latches serial port data half a memory clock later.'),
    ('full_pulse', 'Full latch pulse', 8, 1, FLAG, 'The latch pulse lasts a full memory clock.'),
)
MACH32_TIMINGS = (  # Key, name, register, bit, bits, choices, description
    ('trc', 'tRC', 'local', 0, 2, ('Default', '6 cycles', '7 cycles'), 'Length of a memory cycle outside page mode.'),
    ('tcp', 'tCP', 'local', 2, 1, ('Default', '1/2 cycle'), 'CAS precharge time.'),
    ('read_delay', 'Read delay', 'local', 10, 2, (), 'Additional wait states for memory reads.'),
    ('serial_latch_delay', 'Latch delay', 'misc', 7, 1, FLAG, 'Delays the latch for serial data on VRAM, and for memory data on DRAM.'),
    ('read_latch', 'Read data latch', 'misc', 12, 1, FLAG, 'Latches read data at the rising edge of CAS.'),
    ('read_latch_delay', 'Read data latch delay', 'misc', 13, 1, FLAG, None),
    ('full_pulse', 'Full latch pulse', 'misc', 14, 1, FLAG, 'The latch pulse lasts a full memory clock.'),
)


def _u16(data, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], 'little')


def half(data) -> str | None:
    """Return 'even' or 'odd' for one of the two chips of a 16-bit BIOS."""
    for start in range(0, len(data), 0x400):
        for name, first in (('even', 0x55), ('odd', 0xaa)):
            if data[start] == first and SIGNATURE[name == 'odd'::2] in (data[start + at:start + at + 5] for at in (0x18, 0x1a)):
                return name
        if data[start] in (0x55, 0xaa):
            break
    return None


def join(first: bytes, second: bytes) -> bytes:
    """Interleave the two halves of a 16-bit BIOS, given in any order."""
    if {half(first), half(second)} != {'even', 'odd'} or len(first) != len(second):
        raise BiosError('Expected the even and the odd half of one ATI BIOS')
    result = bytearray(2 * len(first))
    result[half(first) == 'odd'::2] = first
    result[half(second) == 'odd'::2] = second
    if not supports(result) or not _valid(result[_start(result):]):
        raise BiosError('These halves belong to different BIOSes, or one of them is damaged')
    return bytes(result)


def split(data: bytes) -> tuple[bytes, bytes]:
    """Return the even and odd half for cards with two BIOS chips."""
    if not supports(data) or len(data) % 2:
        raise BiosError('Only complete BIOSes of ATI cards from before the Rage can be split')
    return data[::2], data[1::2]


def read(path: str | Path) -> tuple[bytes, bool]:
    """Read a BIOS file. For one half of a BIOS, find the other one in the same folder. Return whether it was a half."""
    path = Path(path)
    data = path.read_bytes()
    name = half(data)
    if not name:
        return data, False
    joined = set()
    for other in path.parent.iterdir():
        if other.is_file() and other.stat().st_size == len(data):
            try:
                joined.add(join(data, other.read_bytes()))
            except (BiosError, OSError):
                pass
    if len(joined) != 1:
        raise BiosError(f"{path.name} is the {name} half of a 16-bit BIOS. "
                        + ('Several files in its folder match it. Join the right two with "radeation-cli join"' if joined
                           else f"Put the {'odd' if name == 'even' else 'even'} half in the same folder"))
    return joined.pop(), True


def _device(data) -> int | None:
    pcir = _u16(data, 0x18)
    return _u16(data, pcir + 6) if data[pcir:pcir + 6] == b'PCIR\x02\x10' else None


def _start(data) -> int | None:
    """Return the offset of the BIOS. Some cards have it in the upper part of a larger chip.

    The family in the header is 2x for EGA, 31 to 34 for VGA up to the mach64 GX, and 40 for the 8514/Ultra. Later cards
    have a question mark or a number that is not text.
    """
    start = next((at for at in range(0, len(data), 0x800) if data[at:at + 2] == b'\x55\xaa'), 0)
    header = data[start:start + 0x50]
    known = SIGNATURE[1:] in (header[0x31:0x3a], header[0x35:0x3e]) and re.match(rb'[234]\d', header[0x40:0x42])
    return start if known else None


def supports(data) -> bool:
    return _start(data) is not None


def _paged(data) -> bool:
    """Whether the BIOS switches parts of the ROM into a 4 KB window."""
    return bool(data[0x44] & 0x10) and data[0x43] != 0x20 and data[0x40] == ord('3')


def _regions(data) -> list[tuple[int, int, int]]:
    """Return each part of the ROM with a checksum, and the byte that corrects it.

    A paged ROM keeps the sum of each 4 KB page, because any of them can be visible when the system checks the BIOS.
    """
    if not _paged(data):
        size = data[2] * 512
        return [(0, size, size - 1)]
    pages = range(6, len(data) // PAGE)
    # Pages end with the correction, their number twice and the window number.
    return [(0, 6 * PAGE, 6 * PAGE - 1)] + [
        (page * PAGE, (page + 1) * PAGE, page * PAGE + (0xffc if data[page * PAGE + 0xffd] == page else 0xfff))
        for page in pages]


def _incomplete(data) -> bool:
    """Whether this is a copy of the memory window of a paged ROM. It lacks the other pages."""
    return _paged(data) and (len(data) < 0x10000 or any(data[page * PAGE + 0xffd] != page for page in (6, 7)))


def _valid(data) -> bool:
    size = data[2] * 512
    return (0 < size <= len(data) and not sum(data[:size]) % 256
            and (not _paged(data) or _incomplete(data)
                 or not any(sum(data[page * PAGE:(page + 1) * PAGE]) % 256 for page in (6, 7))))


def _clock(image, chip: int) -> dict | None:
    """Return how the VGA records select a pixel clock."""
    if image[0x40] == ord('2'):
        known = EGA_CLOCKS.get(image[0x42], {})
        return dict(kind='ega', divider=1, masks=[0, 0], frequencies=[known.get(index, 0) for index in range(32)])
    if chip == 0x20:
        return vga_modes.find_sources(image, LOAD_SOURCES)
    found = {(match['select'], match['extension'] or b'\0') for match in DIVIDER.finditer(image)}
    if len(found) != 1:
        return None
    kind = 'chip' if chip > 0x60 or image[0x42] & 0x10 else 'crystals'
    return dict(kind=kind, divider=2, masks=[value[0] for value in found.pop()],
                frequencies=list(CRYSTALS if kind == 'crystals' else MACH32_CLOCKS if chip > 0x60 else WONDER_CLOCKS))


def _parse(data) -> tuple[dict, list[dict]]:
    if not _valid(data):
        raise BiosError('The BIOS is truncated or has an invalid checksum')
    chip, size = data[0x43], data[2] * 512
    paged, incomplete = _paged(data), _incomplete(data)
    image = data[:0x10000] if paged and not incomplete else data[:size]
    fields = Fields(image)
    locked = ('This file is a copy of the BIOS in memory. It lacks some pages of the ROM, so it must not be flashed. '
              'Read the ROM chip instead' if incomplete else None)

    def add(path, group, name, offset, size, **kwargs) -> dict:
        if locked:
            kwargs.update(editable=False, reason=locked)
        return fields.add(path, group, name, offset, size, **kwargs)

    ega = data[0x40] == ord('2')
    kind = ('EGAWONDER' if ega or data[0x40:0x42] == b'32' else '8514ULTRA' if data[0x40] == ord('4')
            else 'MACH64GX' if chip == 0x20 else 'MACH32' if chip > 0x60 else 'VGAWONDER' if data[0x44] & 0x40 else 'MACH8')
    layout = dict(kind=kind, chip=None if ega else CHIPS.get(chip, f'0x{chip:02X}'),
                  date=data[0x50:0x5a].split(b'\0')[0].decode('latin1').strip(),
                  size=size, paged=paged, incomplete=incomplete, modes=None)
    clock = _clock(image, chip)
    if kind == 'MACH64GX':
        _add_gx(image, clock, add)
    elif kind == 'MACH32':
        _add_mach32(image, add)
    elif not ega and kind != '8514ULTRA':
        item = add('board.memory_clock', 'Board', 'Memory clock', 0x44, 1, low=2, bits=1, editable=False,
                   reason='The hardware generates this clock. The BIOS only stores which one the board has')
        item['choices'] = [dict(value=0, label='40 MHz'), dict(value=1, label='45 MHz')]
    layout['display_only'] = not any(item['editable'] and not item['path'].startswith('display.') for item in fields.items)
    if layout['display_only']:
        layout['display_note'] = ('This file lacks some pages of the ROM, so its settings are read-only.' if incomplete else
                                  'This card has no VGA part. It stores its display settings in an EEPROM, so the BIOS has '
                                  'nothing to edit.' if kind == '8514ULTRA' else
                                  'The BIOS does not set the memory clock of this card, so only display settings can be edited.')
    if _device(data) is not None:
        for key, name, offset in (('vendor_id', 'Vendor ID', 4), ('device_id', 'Device ID', 6)):
            add('pci.' + key, 'PCI identity', name, _u16(image, 0x18) + offset, 2, editable=False)
    controls = combios_controls.discover_display(image[:size], size)
    combios_controls.add_fields(image, controls, add)
    protected = [(0, 0x50)] + [(item['offset'], item['size']) for item in fields.items if item['kind'] != 'bytes']
    if clock:
        records = vga_modes.find(image, clock)
        layout['modes'] = dict(clock=clock, records=records)
        vga_modes.add_fields(image, layout['modes'], add, locked)
        protected += [(record['offset'], vga_modes.RECORD) for record in records]
    combios_controls.validate_regions(controls, protected)
    layout['display'] = controls
    return layout, fields.items


def _choices(item: dict, labels: tuple[str, ...]) -> None:
    if labels:
        item['choices'] = [dict(value=value, label=label) for value, label in enumerate(labels)]
        if len(labels) < 1 << item['bits']:
            item['allowed_values'] = sorted({*range(len(labels)), item['value']})


def _add_gx(image, clock: dict | None, add) -> None:
    limits = {(_u16(match['minimum'], 0), _u16(match['maximum'], 0)) for match in SOURCE_LIMITS.finditer(image)}
    minimum, maximum = limits.pop() if len(limits) == 1 else (0, 0)
    header = _u16(image, 0x48)
    table = _u16(image, header + 16)
    found = list(GX_CLOCK.finditer(image))
    if len(found) == 1 and maximum:
        single = found[0]['dram'] is None
        for key, name, column in (('vram', 'VRAM', 18), ('dram', 'DRAM', 16)):
            if found[0][key] is None:
                continue
            offsets = [found[0].start(key)]
            # The frequency table tells drivers the same clocks.
            offsets += [table + at for at in ((16, 18) if single else (column,)) if _u16(image, table + at) == _u16(image, offsets[0])]
            item = add('boot.mclk' + ('' if single else '_' + key), 'Boot clocks',
                       'Memory clock' + ('' if single else f' with {name}'), offsets[0], 2, unit='10 kHz',
                       description='Clock of the memory and the drawing engine, set at power-on. '
                                   'The clock chip rounds it to steps of 0.16 MHz.'
                                   + ('' if single else ' The BIOS detects the memory type.'))
            item.update(minimum=minimum, maximum=maximum)
            if len(offsets) > 1:
                item['aliases'] = [dict(offset=offset) for offset in offsets[1:]]
    if clock and maximum:
        vga_modes.add_sources(clock, add, minimum, maximum)
    add('pll.maximum_pixel_clock', 'PLL', 'Maximum pixel clock', table + 4, 2, unit='10 kHz', editable=False)

    registers, cycles = list(GX_MEMORY.finditer(image)), list(GX_CYCLE.finditer(image))
    if len(registers) != 1 or len(cycles) > 1:
        return
    for key, name, low, bits, choices, description in GX_TIMINGS:
        if key == 'trc' and cycles:
            for index, memory in enumerate(('dram', 'vram')):
                prefix, label = f'memory.sets.{index}', memory.upper()
                item = add(f'{prefix}.timings.trc', f'Memory timings, {label}', name, cycles[0].start(memory), 1, low=1,
                           bits=2, description=description)
                item['timing_sets'] = {prefix: label}
                _choices(item, choices)
        else:
            _choices(add('memory.timings.' + key, 'Memory timings', name, registers[0].start('value'), 2, low=low, bits=bits,
                         description=description), choices)


def _add_mach32(image, add) -> None:
    tables, constants = list(MACH32_MEMORY.finditer(image)), list(MACH32_CONSTANTS.finditer(image))
    sets = []  # Memory type, offsets of MISC_OPTIONS and offsets of LOCAL_CNTL
    if tables:
        # A second BIOS for a disabled VGA part has a copy. Its addresses start at its own signature.
        starts = [_u16(match['table'], 0) + (match.start() & 0xf000 if match.start() >= 0xf000 else 0) for match in tables]
        if any(image[start:start + 16] != image[starts[0]:starts[0] + 16] for start in starts):
            return
        sets = [(index, [start + 4 * index for start in starts], [start + 4 * index + 2 for start in starts])
                for index in range(4)]
    elif len(constants) == 1:
        sets = [(0, [], [constants[0].start('other')]), (1, [], [constants[0].start('local')])]
    labels = {0: 'Other memory', 1: MACH32_TYPES[1]} if not tables else dict(enumerate(MACH32_TYPES))
    replaced = {match['mask'][0] ^ 0xff for match in REPLACE_LOCAL.finditer(image)}
    for index, misc, local in sets:
        prefix, label = f'memory.sets.{index}', labels[index]
        for key, name, register, low, bits, choices, description in MACH32_TIMINGS:
            offsets = misc if register == 'misc' else local
            shared = not tables and low >= 8
            if not offsets or shared and index == 0:
                continue
            lost = (REPLACE_MISC in image and low >= 8 if register == 'misc'
                    else any(mask >> low & 1 for mask in replaced))
            wide = bool(tables) or index == 1
            item = add(f'{prefix}.timings.{key}', f'Memory timings, {label}', name, offsets[0], 2 if wide else 1, low=low,
                       bits=bits, description=description, editable=not lost,
                       reason='The BIOS replaces this value later' if lost else None)
            item['timing_sets'] = ({f'memory.sets.{at}': text for at, text in labels.items()} if shared else {prefix: label})
            if len(offsets) > 1:
                item['aliases'] = [dict(offset=offset) for offset in offsets[1:]]
            _choices(item, choices)


def inspect_layout(data) -> dict:
    return _parse(data[_start(data):])[0]


def export_document(data) -> dict:
    layout, fields = _parse(data[_start(data):])
    return dict(format=SCHEMA, backend='independent',
                source=dict(sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                            image_base64=base64.b64encode(data).decode()),
                bios=layout, fields=fields)


def source_bytes(document) -> bytes:
    from ..gcn import source_bytes as decode_source
    if not isinstance(document, dict) or document.get('format') != SCHEMA:
        raise BiosError(f'Expected an {SCHEMA} document')
    return decode_source(dict(document, format='atombios-bios-v2'))


def import_document(document, *, save_mode='lossless', timestamp=None, baseline=None) -> bytes:
    from ..rabit import _matches_export
    if save_mode != 'lossless' or timestamp is not None:
        raise BiosError('Imports of these BIOSes support lossless saves without timestamps')
    data = source_bytes(document)
    if baseline is None:
        baseline = export_document(data)
    if not _matches_export(document, baseline):
        raise BiosError('BIOS source or field metadata changed; edit values in a complete export only')
    skipped, data = data[:_start(data)], data[_start(data):]
    layout, values = baseline['bios'], [field['value'] for field in document['fields']]
    result, changed = bytearray(data), set()
    for field, value in zip(baseline['fields'], values):
        if value == field['value'] and type(value) is type(field['value']):
            continue
        changed.add(field['path'])
        if not field['path'].startswith('display.modes.'):
            write_field(result, field, value)
    if not changed:
        return skipped + data
    if layout['modes']:
        vga_modes.import_fields(result, layout['modes'], baseline['fields'], values)
    combios_controls.normalize(result, data, layout['display'], changed)
    for start, end, correction in _regions(data):
        result[correction] = (result[correction] + sum(data[start:end]) - sum(result[start:end])) & 255
    size = layout['size']
    if data[size:2 * size] == data[:size]:  # The BIOS fills half of the chip and is stored twice.
        result[size:2 * size] = result[:size]
    output = bytes(result)
    refreshed = export_document(output)
    if len((refreshed['bios']['modes'] or {}).get('records', ())) < len((layout['modes'] or {}).get('records', ())):
        raise BiosError('The horizontal frequency of each mode that uses a pixel clock source must be at least 30 kHz')
    if [field['path'] for field in refreshed['fields']] != [field['path'] for field in baseline['fields']]:
        raise BiosError('Edits change the discovered BIOS layout')
    return skipped + output


def write_field(result: bytearray, field: dict, value) -> None:
    """Validate a value and write it to all its locations."""
    if not field['editable']:
        raise BiosError(f"{field['path']} is read-only")
    if 'allowed_values' in field and value not in field['allowed_values']:
        raise BiosError(f"{field['path']} requires one of {field['allowed_values']}")
    if 'maximum' in field and (type(value) is not int or not field['minimum'] <= value <= field['maximum']):
        raise BiosError(f"{field['path']} must be an integer in {field['minimum']}..{field['maximum']}")
    for target in (field, *(dict(field, **alias) for alias in field.get('aliases', []))):
        start, end = target['offset'], target['offset'] + target['size']
        result[start:end], _ = encode_field(target, value, result[start:end])
