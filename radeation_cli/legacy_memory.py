"""Memory modules of VRAM_Info 1.3, 1.4 and 2.1, used by Radeon HD 2000-6000 cards.

The structures are ATOM_VRAM_MODULE_V3 to V7 in the Linux driver's atombios.h.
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
MODULE = 'Memory Information Block #'
CLOCK = 'Clock dependent memory parameters adjustment for block #'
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
# The flag byte of V4 is reserved in V7.
_V7 = tuple((*item[:3], dict(read_only=True)) if item[0] == 'Enable/Disable Flag' else item for item in _V4)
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
# VRAM_Info 2.1 has a list of registers and their values for each clock instead. Names from nid.h and sid.h in Linux.
_CLOCK_REGISTERS = {
    0xa2f: 'MC_SEQ_WR_CTL_D0', 0xad5: 'MC_SEQ_WR_CTL_2', 0xa28: 'MC_SEQ_RAS_TIMING', 0xa29: 'MC_SEQ_CAS_TIMING',
    0xa2a: 'MC_SEQ_MISC_TIMING', 0xa2b: 'MC_SEQ_MISC_TIMING2', 0xa2c: 'MC_SEQ_PMG_TIMING',
    0xa81: 'MC_SEQ_MISC1', 0xa8b: 'MC_SEQ_MISC3', 0x9dd: 'MC_ARB_DRAM_TIMING', 0x9de: 'MC_ARB_DRAM_TIMING2',
}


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


def _field(table: dict, path: list[int], tab: str, function: str, name: str, relative: int, kind: str,
           options: dict) -> dict:
    return dict(path=path, tab=tab, function=function, name=name, offset=table['offset'] + relative, kind=kind,
                radix=options.get('radix', 16), length=0, low_bit=options.get('low', 0),
                high_bit=options.get('high', 0), ext_flags=options.get('ext_flags', 0),
                supported=True, unsupported_reason='', read_only=options.get('read_only', False),
                choices=[dict(value=value, label=label) for value, label in options.get('choices', {}).items()],
                anchor=['data', 28, relative])


def _clock_fields(table: dict, data: bytes) -> list[dict]:
    """Describe the register values for each memory clock of VRAM_Info 2.1."""
    def u16(offset: int) -> int:
        return int.from_bytes(data[offset:offset + 2], 'little')

    start = u16(6)
    if not start:
        return []
    registers, stride = start + 4, u16(start + 2)
    row = registers + u16(start)
    # A mode of 0 means that the register takes the value of the previous one.
    stored = [u16(at) for at in range(registers, row, 3) if data[at + 2]]
    fields = []
    while stride == 4 + 4 * len(stored) and row + stride <= len(data) and any(data[row:row + 4]):
        clock, module = int.from_bytes(data[row:row + 3], 'little') // 100, data[row + 3]
        for index, register in enumerate(stored):
            if register in _CLOCK_REGISTERS:
                fields.append(_field(
                    table, [TAB + 1, module, len(fields)], 'MemAdjustment',
                    f'{CLOCK}{module}',
                    f'mm{_CLOCK_REGISTERS[register]}[MEM:{register * 4:04x}:31:0] at {clock} Mhz', row + 4 + 4 * index, 'u32', {}))
        row += stride
    return fields


def module_fields(image: Image) -> list[dict]:
    """Describe every memory module, or nothing when the table does not match the known structures."""
    table = next((t for t in image.tables if (t['kind'], t['index']) == ('data', 28)), None)
    if table is None or (table['format'], table['revision']) not in ((1, 3), (1, 4), (2, 1)):
        return []
    data = image.span(table['offset'], table['size'])
    revision = table['revision']
    device = image.u16(image.pcir + 6)
    if table['format'] == 2 and data[18] != 7:
        return []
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
        if memory_type not in TYPES or size <= 32 or position + size > end:
            return []
        if table['format'] == 2:  # The part number follows the header. The timings are in the list of registers.
            header_size, stride, count, timing_fields = size, 0, 0, ()
            header_fields = _V7 + (_V4_GDDR5 if memory_type == 5 else _V4_MR2)
        else:
            header_size, stride, header_fields, timing_fields = _module_layout(revision, memory_type, device)
            count, remainder = divmod(size - header_size, stride)
            if count < 1 or remainder:
                return []
        items = [(position, item) for item in header_fields]
        items += [(position + header_size + index * stride, item)
                  for index in range(count) for item in timing_fields]
        for index, (base, (name, relative, kind, *options)) in enumerate(items):
            fields.append(_field(table, [TAB, module, index], 'MemInfo', f'{MODULE}{module}',
                                 name, base + relative, kind, options[0] if options else {}))
        position += size
        module += 1
    if table['format'] == 2:
        return fields + _clock_fields(table, data) if data[16] == module else []
    return fields if revision != 4 or data[19] == module else []


def refresh_fields(image: Image, fields: list[dict]) -> list[dict]:
    """Replace memory modules that a layout captured from another ROM lacks or misplaces."""
    try:
        modules = module_fields(image)
    except BiosError:
        return fields
    if not modules:
        return fields

    def places(entries):
        return {(field['name'].strip(), field['offset']): field for field in entries
                if field['function'].startswith(MODULE)}

    captured, decoded = places(fields), places(modules)
    if captured.keys() == decoded.keys():
        for place, field in captured.items():
            field['read_only'] = field['read_only'] or decoded[place]['read_only']
        return fields
    replaced = tuple(prefix for prefix in (MODULE, CLOCK) if any(field['function'].startswith(prefix) for field in modules))
    return [field for field in fields if not field['function'].startswith(replaced)] + modules
