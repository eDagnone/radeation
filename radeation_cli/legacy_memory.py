"""Memory modules of VRAM_Info 1.3 and 1.4, used by Radeon HD 2000-5000 cards.

The structures are ATOM_VRAM_MODULE_V3 to V6 in the Linux driver's atombios.h.
Field names match the captured layouts in legacy_layouts.
"""
from .binary import BiosError, Image

MODULES_OFFSET = 20
TAB = 92

VENDORS = {0: 'Automatic vendor detection', 1: 'Samsung', 2: 'Qimonda', 3: 'Elpida', 4: 'Etron',
           5: 'Nanya', 6: 'Hynix', 7: 'Mosel', 8: 'Winbond', 9: 'ESMT', 15: 'Micron'}
TYPES = {1: 'GDDR1', 2: 'GDDR2', 3: 'GDDR3', 4: 'GDDR4', 5: 'GDDR5', 11: 'DDR3'}
DENSITIES = {2: '4Mx16', 3: '4Mx32', 18: '8Mx16', 19: '8Mx32', 34: '16Mx16', 35: '16Mx32',
             50: '32Mx16', 51: '32Mx32', 65: '64Mx8', 66: '64Mx16', 67: '64Mx32',
             81: '128Mx8', 82: '128Mx16'}
CHANNELS = {0: 'One', 1: 'Two', 2: 'Four', 3: 'Eight'}
WIDTHS = {5: '32 bit per channel', 6: '64 bit per channel'}

# Name, offset, kind, then optional low bit, high bit, choices and radix.
_V3 = (
    ('Default MVDDQ', 6, 'u16'), ('Default MVDDC', 8, 'u16'), ('Ext. Memory ID', 10, 'u8'),
    ('Number of Channel', 11, 'u8', dict(choices=CHANNELS)),
    ('Bits per channel', 12, 'u8', dict(choices=WIDTHS)),
    ('VREFI', 13, 'u8'), ('Channel Map Configuration', 0, 'u32'), ('NPL Round Trip Delay', 14, 'u8'),
    ('Enable/Disable Flag', 15, 'u8'), ('DLL disable clock', 16, 'u32', dict(radix=10)),
    ('MR2', 20, 'u16'), ('MR3', 22, 'u16'),
    ('Memory Type', 24, 'bits', dict(low=4, high=7, choices=TYPES, read_only=True)),
    ('Memory Vender ID', 25, 'bits', dict(low=0, high=3, choices=VENDORS)),
    ('Memory Revision ID', 25, 'bits', dict(low=4, high=7)),
    ('Number of rows', 26, 'u8', dict(radix=10)), ('Number of columns', 27, 'u8', dict(radix=10)),
    ('Number of banks', 28, 'u8', dict(radix=10, choices={0: '1', 1: '2', 2: '4', 3: '8'})),
    ('Rank', 29, 'u8', dict(radix=10)), ('Burst size', 30, 'u8', dict(choices={4: '4', 8: '8'})),
    ('DLL Disable bit position', 31, 'u8', dict(radix=10)),
    ('Refresh rate factor', 32, 'u8', dict(radix=10)),
    ('Memory Device Configuration', 33, 'u8', dict(choices=DENSITIES)),
    ('Preamble', 34, 'u8', dict(radix=10)), ('Memory attributes', 35, 'u8', dict(radix=10)),
)
_V4 = (
    ('Ext. Memory ID', 10, 'u8'),
    # Editing it also updates the memory size.
    ('Number of Channel', 12, 'u8', dict(choices=CHANNELS, ext_flags=0x100)),
    ('Bits per channel', 13, 'u8', dict(choices=WIDTHS)), ('VREFI', 17, 'u8'),
    ('Channel Map Configuration', 0, 'u32'), ('NPL Round Trip Delay', 18, 'u8'),
    ('Enable/Disable Flag', 15, 'u8'), ('MR3', 26, 'u16'),
    ('Memory Type', 11, 'bits', dict(low=4, high=7, choices=TYPES, read_only=True)),
    ('Memory Vender ID', 28, 'bits', dict(low=0, high=3, choices=VENDORS)),
    ('Memory Revision ID', 28, 'bits', dict(low=4, high=7)),
    ('Rank', 16, 'bits', dict(low=0, high=0, choices={0: 'Single', 1: 'Dual'})),
    ('2 CS memory', 16, 'bits', dict(low=4, high=4, choices={0: 'NO', 1: 'YES'})),
    ('Burst length', 16, 'bits', dict(low=2, high=2, choices={0: '4', 1: '8'})),
    ('Refresh rate factor', 29, 'bits',
     dict(low=0, high=1, choices={0: '8ms', 1: '16ms', 2: '32ms', 3: '64ms'})),
    ('Preamble', 19, 'u8', dict(radix=10)), ('Memory Density', 14, 'u8', dict(choices=DENSITIES)),
    ('Memory size', 20, 'u8', dict(radix=10, read_only=True)), ('RAM_CFG', 6, 'u16', dict(read_only=True)),
)
_V4_MR2 = (('MR2', 24, 'u16'),)  # DDR3 stores MR2 with each clock instead.
_V4_GDDR5 = _V4_MR2 + (
    ('Memory FIFO Depth', 30, 'bits', dict(low=0, high=1, choices={0: '4', 1: '5', 2: '6', 3: 'Invalid'})),
    ('Write CDR bandwidth', 31, 'bits', dict(low=4, high=7)),
    ('Read CDR bandwidth', 31, 'bits', dict(low=0, high=3)),
)
_TIMING = (
    ('Clock Range', 0, 'u32', dict(radix=10)), ('MR1 (MRS)', 4, 'u16'), ('MR0 (EMRS)', 6, 'u16'),
    *((name, 8 + index, 'u8') for index, name in enumerate((
        'CAS latency', 'WRITE Latency', 'tRAS', 'tRC', 'tRFC', 'tRCDR', 'tRCDW', 'tRP',
        'tRRD', 'tWR', 'tWTR', 'tPDIX', 'tFAW'))),
)
_TIMING_DDR3 = _TIMING + (('MR2', 22, 'u16'),)
_TIMING_GDDR5 = _TIMING + tuple((name, 23 + index, 'u8') for index, name in enumerate((
    'tCCDL', 'tCRCRL', 'tCRCWL', 'tCKE', 'tCKRSE', 'tCKRSX', 'tFAW32')))
_TIMING_R700_GDDR5 = _TIMING_GDDR5 + (('MR5', 30, 'u16'),)
_TIMING_EVERGREEN_GDDR5 = _TIMING_GDDR5 + (('MR4', 30, 'u16'), ('MR5', 32, 'u16'))


def _module_layout(revision: int, memory_type: int, device: int) -> tuple[int, int, tuple, tuple]:
    """Return the header size, timing record size, header fields and timing fields."""
    if revision == 3:
        return 36, 24, _V3, _TIMING
    if memory_type == 5:
        if device >> 8 in (0x94, 0x95):
            return 32, 33, _V4 + _V4_GDDR5, _TIMING_R700_GDDR5
        return 32, 36, _V4 + _V4_GDDR5, _TIMING_EVERGREEN_GDDR5
    if memory_type == 11:
        return 32, 24, _V4, _TIMING_DDR3
    return 32, 24, _V4 + _V4_MR2, _TIMING


def module_fields(image: Image) -> list[dict]:
    """Describe every memory module, or nothing when the table does not match the known structures."""
    table = next((t for t in image.tables if (t['kind'], t['index']) == ('data', 28)), None)
    if table is None or (table['format'], table['revision']) not in ((1, 3), (1, 4)):
        return []
    data = image.span(table['offset'], table['size'])
    revision = table['revision']
    device = image.u16(image.pcir + 6)
    # The memory adjustment table follows the last module.
    end = int.from_bytes(data[4:6], 'little')
    if not MODULES_OFFSET < end <= len(data):
        return []
    fields = []
    position, module = MODULES_OFFSET, 0
    while position < end:
        header = data[position:min(position + 36, end)]
        if len(header) < 32:
            return []
        size = int.from_bytes(header[4:6], 'little')
        memory_type = header[24 if revision == 3 else 11] >> 4
        header_size, stride, header_fields, timing_fields = _module_layout(revision, memory_type, device)
        count, remainder = divmod(size - header_size, stride)
        if memory_type not in TYPES or count < 1 or remainder or position + size > end:
            return []
        items = [(position, item) for item in header_fields]
        items += [(position + header_size + index * stride, item)
                  for index in range(count) for item in timing_fields]
        for index, (base, (name, relative, kind, *options)) in enumerate(items):
            options = options[0] if options else {}
            fields.append(dict(
                path=[TAB, module, index], tab='MemInfo', function=f'Memory Information Block #{module}',
                name=name, offset=table['offset'] + base + relative, kind=kind,
                radix=options.get('radix', 16), length=0, low_bit=options.get('low', 0),
                high_bit=options.get('high', 0), ext_flags=options.get('ext_flags', 0),
                supported=True, unsupported_reason='', read_only=options.get('read_only', False),
                choices=[dict(value=value, label=label) for value, label in options.get('choices', {}).items()],
                anchor=['data', 28, base + relative]))
        position += size
        module += 1
    if revision == 4 and data[19] != module:
        return []
    return fields


def refresh_fields(image: Image, fields: list[dict]) -> list[dict]:
    """Replace memory modules that a layout captured from another ROM lacks or misplaces."""
    try:
        modules = module_fields(image)
    except BiosError:
        return fields
    if not modules:
        return fields

    def places(entries):
        return {(field['name'].strip(), field['offset']) for field in entries}

    captured = [field for field in fields if field['function'].startswith('Memory Information Block')]
    if places(captured) == places(modules):
        return fields
    return [field for field in fields if not field['function'].startswith('Memory Information Block')] + modules
