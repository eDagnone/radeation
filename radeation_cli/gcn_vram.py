"""Independent packed VRAM 2.1/2.2 modules and MC register blocks.

Names and bit ranges are factual layouts from the shipped YAABE AMD headers;
YAABE is only a development oracle. Register encodings remain encoded values.
"""
from functools import lru_cache
import json
from pathlib import Path
from typing import Any

from .binary import BiosError, Image
from .gcn_fields import Fields, bit_layout
from .memory_timing_names import MODE_REGISTER_TIMING_NAMES, timing_name

_LAYOUTS = json.loads(Path(__file__).with_name('gcn_vram_layouts.json').read_text())
_UNIONS = _LAYOUTS['unions']
_ISLANDS = (0xA2F, 0xA30, 0xAD5, 0xA28, 0xA29, 0xA2A, 0xA2B,
            0xA2C, 0xA81, 0xA8B, 0xA5F, 0x9DD, 0x9DE, 0xFFFF)
_POLARIS = (0xA2F, 0xA30, 0xAD5, 0xA2C, 0xA28, 0xA29, 0xA2A,
            0xA2B, 0xA81, 0xA8B, 0xA5F, 0x9DD, 0x9DE, 0xFFFF)
_TIMING_TYPES = {
    0xA2F: 'mc_seq_wr_ctl_d0_6_0', 0xAD5: 'mc_seq_wr_ctl_2_6_0',
    0xA28: 'mc_seq_ras_timing_6_0', 0xA29: 'mc_seq_cas_timing_6_0',
    0xA2A: 'mc_seq_misc_timing_6_0', 0xA2B: 'mc_seq_misc_timing2_6_0',
    0xA2C: 'mc_seq_pmg_timing_6_0', 0x9DD: 'mc_arb_dram_timing_6_0',
    0x9DE: 'mc_arb_dram_timing2_6_0',
}
_EXPECTED_TIMING_MODES = (4, 0, 4, 4, 4, 4, 4, 4, 4, 4, 4, 0x84, 0x84, 0)
_CYCLE_REFERENCE = ('https://github.com/Eliovp/amdmemorytweak/blob/'
                    '616184b07bcae346f67c5d71d263e315d4b6b422/linux/AmdMemTweak.cpp')


def _timing_description(type_name: str, field: str, label: str) -> str | None:
    """Attach timing semantics only where the register profile identifies them."""
    direct = ((type_name == 'mc_seq_ras_timing_6_0'
               and field in ('trcdw', 'trcdwa', 'trcdr', 'trcdra', 'trrd', 'trc'))
              or (type_name == 'mc_seq_cas_timing_6_0'
                  and field in ('tnopw', 'tnopr', 'tccdl')))
    clock = ('command_clock_Hz is the actual DRAM command clock in Hz, '
             'not the data transfer rate. The stored strap does not establish the active clock.')
    if direct:
        source_type = ('SEQ_RAS_TIMING' if type_name == 'mc_seq_ras_timing_6_0'
                       else 'SEQ_CAS_TIMING')
        component = (' Extra delay component, not the complete burst interval.'
                     if field in ('tnopw', 'tnopr') else '')
        return (f'time_seconds = value / command_clock_Hz.{component} '
                f'AMD Memory Tweak {source_type} describes this field as a cycle count. '
                f'Conversion assumes those cycles use the DRAM command clock. {clock} '
                f'Source: {_CYCLE_REFERENCE}')
    if ((label.startswith('t') and label != field)
            or field in MODE_REGISTER_TIMING_NAMES or field == 'tRAS'):
        split = field in ('CL_hi_bit', 'CL_lo_bits', 'CLmrs_lo', 'CL_EHF', 'WR_EHF')
        reconstruction = (' Reconstruct the complete mode-register encoding from its sibling fields first.'
                          if split else '')
        return ('time_seconds = decoded_cycles / command_clock_Hz. '
                'The source layout establishes the stored bits, but does not establish the encoding-to-cycle mapping.'
                f'{reconstruction} Do not use the raw value as decoded_cycles. {clock}')
    return None


def _reserved(name: str) -> bool:
    return any(word in name.lower() for word in ('rsv', 'reserve', 'rfu', 'unknown'))


@lru_cache(maxsize=512)
def _bitfields(type_name: str, editable: bool, reason: str | None) -> tuple:
    """Describe a union's bitfields for Fields.add_bits. They depend only on the register definition."""
    result = []
    for field, low, bits in _UNIONS[type_name]['fields']:
        reserved = _reserved(field)
        label = timing_name(field)
        if type_name.startswith(('gddr5_mr', 'ddr3_mr')):
            label = MODE_REGISTER_TIMING_NAMES.get(field, label)
        result.append(bit_layout(field, label, _UNIONS[type_name]['size'],
                                 low=low, bits=bits, editable=editable and not reserved,
                                 reason=('Reserved encoding' if reserved else reason),
                                 unit='register encoding',
                                 description=_timing_description(type_name, field, label),
                                 signed=type_name == 'gddr5_mr2' and not reserved))
    return tuple(result)


@lru_cache(maxsize=1024)
def _register_layout(registry: str, index: int, gmc: str | None) -> tuple[str, str | None]:
    """Return a register's name and its union type, or no type when the layout is unknown or ambiguous."""
    candidates = _LAYOUTS[registry].get(str(index), [])
    matching = [entry for entry in candidates if gmc in entry[2]] if gmc else []
    shapes = {json.dumps(_UNIONS[entry[1]], sort_keys=True) for entry in matching}
    if len(shapes) == 1:
        name, type_name, _ = matching[0]
        if any(not _reserved(f[0]) and f[0] not in ('value', 'raw_data') for f in _UNIONS[type_name]['fields']):
            return name.rsplit('_', 2)[0], type_name
    return candidates[0][0].rsplit('_', 2)[0] if candidates else f'Unknown MC register {index:#06x}', None


class _Parser:
    def __init__(self, image: Image, fields: Fields, table: dict) -> None:
        self.image = image
        self.fields = fields
        self.base = table['offset']
        self.end = self.base + table['size']
        self.gmc = _LAYOUTS['pci_gmc'].get(str(image.u16(image.pcir + 6)))
        self.modules = []

    def span(self, offset: int, size: int, start: int | None = None, end: int | None = None) -> bytes:
        start = self.base if start is None else start
        end = self.end if end is None else end
        if offset < start or size < 0 or offset + size > end:
            raise BiosError(f'VRAM range {offset:#x}+{size:#x} exceeds its containing structure')
        return self.image.span(offset, size)

    def uint(self, offset: int, size: int = 2) -> int:
        return int.from_bytes(self.span(offset, size), 'little')

    def add(self, path: str, group: str, name: str, offset: int, size: int, **kwargs: Any) -> dict:
        self.span(offset, size)
        return self.fields.add(path, group, name, offset, size, **kwargs)

    def union(self, path: str, group: str, name: str, offset: int, type_name: str, *,
              editable: bool = True, reason: str | None = None, raw: bool = True) -> None:
        shape = _UNIONS[type_name]
        if raw:
            self.add(path + '/raw', group, name, offset, shape['size'], editable=False,
                     reason=reason or 'Raw alias; edit the named bitfields')
        self.span(offset, shape['size'])
        self.fields.add_bits(path, group, offset, shape['size'], _bitfields(type_name, editable, reason))

    def module(self, number: int, offset: int, version: int, bound: int) -> int:
        minimum = 33 if version == 7 else 45
        self.span(offset, minimum, end=bound)
        size = self.uint(offset + 4)
        self.span(offset, size, end=bound)
        if size < minimum:
            raise BiosError(f'VRAM module {number} is shorter than version {version}')
        end = offset + size
        path = f'vram/modules/{number}'
        group = f'VRAM module {number}'
        chremap = 'mc_shared_chremap_7_1' if version == 8 or self.gmc in ('7_1', '8_1') else 'mc_shared_chremap_6_0'
        if version == 7 and self.gmc is None:
            self.add(path + '/ChannelMapCfg/raw', group, 'ChannelMapCfg', offset, 4,
                     editable=False, reason='Unknown GMC generation for channel map')
        else:
            self.union(path + '/ChannelMapCfg', group, 'ChannelMapCfg', offset, chremap)
        self.add(path + '/ModuleSize', group, 'ModuleSize', offset + 4, 2, editable=False)
        self.union(path + '/mc_arb_ramcfg', group, 'mc_arb_ramcfg', offset + 6,
                   'mc_arb_ramcfg_7_0_o', editable=False,
                   reason='BIOS compiler internal cache of memory geometry')
        scalar = [('EnableChannels', 8, 2), ('ExtMemoryID', 10, 1),
                  ('MemoryType', 11, 1), ('ChannelNum', 12, 1),
                  ('ChannelWidth', 13, 1), ('Density', 14, 1), ('VREFI', 17, 1),
                  ('RefreshRateFactor', 29, 1), ('FIFODepth', 30, 1)]
        if version == 7:
            scalar += [('Reserve', 15, 1), ('MemorySize', 20, 1),
                       ('SEQSettingOffset', 21, 2), ('Reserved', 23, 1)]
            if self.gmc in ('7_0', '7_1'):
                self.add(path + '/MemorySizeHigh', group, 'MemorySizeHigh', offset + 15, 1,
                         low=0, bits=4, unit='high bits of memory size in 16 MiB units')
            self.union(path + '/NPL_RT', group, 'NPL_RT', offset + 18, 'npl_rtdelay')
            self.union(path + '/Preamble', group, 'Preamble', offset + 19, 'mem_preamble')
        else:
            scalar += [('Reserved', 18, 2), ('MemorySize', 20, 2),
                       ('McTunningSetId', 22, 1), ('RowNum', 23, 1),
                       ('BankMapCfg', 36, 4), ('Reserved2', 40, 4)]
            self.union(path + '/BankCol', group, 'BankCol', offset + 15, 'bank_col_counts')
            self.union(path + '/ChannelMapCfg1', group, 'ChannelMapCfg1', offset + 32,
                       'mc_shared_chremap2_7_1')
        for name, relative, width in scalar:
            structural = name in ('MemoryType', 'SEQSettingOffset', 'McTunningSetId')
            self.add(path + '/' + name, group, name, offset + relative, width,
                     editable=not structural and not _reserved(name),
                     unit=('16 MiB' if version == 7 else 'MiB') if name == 'MemorySize' else None)
        self.union(path + '/Misc', group, 'Misc', offset + 16, 'vrammodule_misc')
        self.union(path + '/MemoryVendorID', group, 'memory_vendor_id', offset + 28,
                   'memory_vendor_id')
        self.union(path + '/CDR_Bandwidth', group, 'CDR_Bandwidth', offset + 31, 'cdr_bandwidth')
        memory_type = self.uint(offset + 11, 1)
        for number_mr, relative in ((2, 24), (3, 26)):
            name = f'MR{number_mr}'
            if memory_type in (0x50, 0x58):
                self.union(path + '/' + name, group, name, offset + relative, f'gddr5_mr{number_mr}')
            elif memory_type == 0xB0:
                self.union(path + '/' + name, group, name, offset + relative, f'ddr3_mr{number_mr}')
            else:
                self.add(path + '/' + name + '/raw', group, name, offset + relative, 2,
                         editable=False, reason='Unsupported memory type mode register layout')
        string_start = offset + (32 if version == 7 else 44)
        if b'\0' not in self.span(string_start, end - string_start):
            raise BiosError(f'VRAM module {number} part number is not terminated')
        self.add(path + '/part_number', group, 'strMemPNString', string_start,
                 end - string_start, kind='string')
        self.modules.append(memory_type)
        return end

    def register(self, path: str, group: str, index: int, offset: int, *,
                 timing: str | None = None, memory_type: int | None = None, indirect: bool = False) -> None:
        if timing:
            shape = _TIMING_TYPES.get(index)
            if index == 0xA2A and timing == 'polaris':
                shape = 'mc_seq_misc_timing_6_0_o'
            if shape:
                self.union(path, group, shape.rsplit('_6_0', 1)[0], offset, shape)
                return
            if index in (0xA81, 0xA8B, 0xA5F):
                self.add(path + '/raw', group, f'MC register {index:#06x}', offset, 4,
                         editable=False, reason='Raw alias; edit the named mode register bitfields')
                if memory_type in (0x50, 0x58):
                    numbers = {0xA81: (0, 1), 0xA8B: (4, 5), 0xA5F: (8, 7)}[index]
                    prefix = 'gddr5_mr'
                elif memory_type == 0xB0 and index != 0xA5F:
                    numbers = {0xA81: (0, 1), 0xA8B: (2, 3)}[index]
                    prefix = 'ddr3_mr'
                else:
                    return
                for half, number in enumerate(numbers):
                    uncertain = index == 0xA5F and half == 1
                    type_name = prefix + str(number)
                    self.union(path + '/' + type_name, group, type_name, offset + half * 2,
                               type_name, editable=not uncertain,
                               reason='MR7 placement is conjectural in the source header' if uncertain else None)
                return
        registry = 'indirect_registers' if indirect else 'registers'
        name, type_name = _register_layout(registry, index, self.gmc)
        if type_name:
            self.union(path, group, name, offset, type_name)
            return
        self.add(path + '/raw', group, name, offset, 4, editable=False,
                 reason='Unknown or ambiguous register layout; retained as a raw word')

    def block(self, name: str, offset: int, bound: int) -> None:
        self.span(offset, 4, end=bound)
        index_size, stride = self.uint(offset), self.uint(offset + 2)
        if index_size < 3 or index_size % 3 or stride < 4 or stride % 4:
            raise BiosError(f'Invalid VRAM {name} register index size or data stride')
        self.span(offset + 4, index_size, end=bound)
        path = 'vram/' + name
        self.add(path + '/index_size', name, 'RegIndexTblSize', offset, 2, editable=False)
        self.add(path + '/data_stride', name, 'RegDataBlkSize', offset + 2, 2, editable=False)
        indexes = []
        for i in range(index_size // 3):
            pos = offset + 4 + i * 3
            index, mode = self.uint(pos), self.uint(pos + 2, 1)
            indexes.append((index, mode))
            self.add(f'{path}/indexes/{i}/index', name, 'RegIndex', pos, 2, editable=False)
            self.add(f'{path}/indexes/{i}/mode', name, 'PreRegDataLength', pos + 2, 1, editable=False)
        if indexes[-1][0] != 0xFFFF or any(index == 0xFFFF for index, _ in indexes[:-1]):
            raise BiosError(f'VRAM {name} register index list has no final terminator')
        addresses = tuple(index for index, _ in indexes)
        modes = tuple(mode for _, mode in indexes)
        timing = None
        if name == 'mem_clk_patch' and stride == 52 and modes == _EXPECTED_TIMING_MODES:
            if addresses in (_ISLANDS, _ISLANDS[:9] + (0xA82,) + _ISLANDS[10:]):
                timing = 'islands'
            elif addresses == _POLARIS:
                timing = 'polaris'
        positions = []
        in_range = False
        for index, mode in indexes[:-1]:
            access = mode & 15
            if access == 0:
                continue
            if in_range:
                if access == 6:
                    in_range = False
                continue
            if access == 5:
                in_range = True
            positions.append((index, mode))
        # Unsupported access opcodes remain visible without guessing data association.
        allowed_modes = {0, 4, 5, 6, 0x40, 0x44, 0x45, 0x46}
        known_access = not in_range and all(mode in allowed_modes for _, mode in indexes)
        known_access = known_access and len(positions) == (stride - 4) // 4
        position = offset + 4 + index_size
        row = 0
        while True:
            self.span(position, 4, end=bound)
            identity = self.uint(position, 4)
            if identity == 0:
                self.add(path + '/terminator', name, 'END_OF_REG_DATA_BLOCK', position, 4, editable=False)
                return
            self.span(position, stride, end=bound)
            row_path = f'{path}/rows/{row}'
            block_id = identity >> 24
            group = f'{name} row {row}, memory block {block_id}'
            self.add(row_path + '/clock_range', group, 'mem_clock_range', position, 4,
                     low=0, bits=24, editable=True, unit='10 kHz')
            self.add(row_path + '/memory_block', group, 'mem_block_id', position, 4,
                     low=24, bits=8, editable=False, reason='Memory/tile selection discriminator')
            memory_type = self.modules[block_id] if block_id < len(self.modules) else None
            supported_timing = timing and memory_type in (0x50, 0x58, 0xB0)
            for word in range((stride - 4) // 4):
                word_path = f'{row_path}/registers/{word}'
                at = position + 4 + word * 4
                if name == 'mem_clk_patch' and not supported_timing:
                    self.add(word_path + '/raw', group, f'Raw timing register word {word}', at, 4,
                             editable=False, reason='Unknown timing register sequence or memory type')
                elif timing or known_access:
                    index, mode = positions[word]
                    if timing and index == 0xA82:
                        index = 0xA8B
                    self.register(word_path, group, index, at,
                                  timing=timing, memory_type=memory_type, indirect=bool(mode & 0x40))
                else:
                    self.add(word_path + '/raw', group, f'Raw register word {word}', at, 4,
                             editable=False, reason='Unknown register access sequence')
            row += 1
            position += stride

    def remap(self, offset: int, tiles: int, bound: int) -> None:
        self.span(offset, tiles * 34, end=bound)
        for tile in range(tiles):
            start = offset + tile * 34
            path = f'vram/dram_data_remap/{tile}'
            group = f'DRAM data remap tile {tile}'
            for channel in range(2):
                name = f'ByteRemapCh{channel}'
                self.union(path + '/' + name, group, name, start + channel,
                           'mc_seq_byte_remap_d0_6_0_o')
                for byte in range(4):
                    name = f'Byte{byte}BitRemapCh{channel}'
                    self.union(path + '/' + name, group, name,
                               start + 2 + (channel * 4 + byte) * 4,
                               'mc_seq_bit_remap_b0_d0_6_0')


def inputs(image: Image) -> tuple[dict, bytes, int]:
    """Everything that parse reads: equal inputs give equal fields."""
    table = image.table('data', 28)
    return table, image.span(table['offset'], table['size']), image.u16(image.pcir + 6)


def parse(image: Image, fields: Fields) -> None:
    """Add fields from the live master-directory VRAM pointer, if present."""
    table = next((t for t in image.tables if t['kind'] == 'data' and t['index'] == 28), None)
    if table is None:
        return
    parser = _Parser(image, fields, table)
    if (table['format'], table['revision']) not in ((2, 1), (2, 2)):
        parser.add('vram/unknown_table', 'VRAM info', 'Unsupported VRAM table',
                   table['offset'], table['size'], kind='bytes', editable=False,
                   reason='Unsupported VRAM table revision')
        return
    base, end = parser.base, parser.end
    parser.span(base, 20)
    revision = table['revision']
    version = 7 if revision == 1 else 8
    if parser.uint(base + 18, 1) != version:
        parser.add('vram/unknown_modules', 'VRAM info', 'Unsupported VRAM modules', base,
                   table['size'], kind='bytes', editable=False,
                   reason='VRAM module version does not match the supported table layout')
        return
    names = ['MemAdjustTblOffset', 'MemClkPatchTblOffset']
    names += ['PerBytePresetOffset', 'ReservedWord0', 'ReservedWord1', 'ReservedWord2'] if revision == 1 else [
        'McAdjustPerTileTblOffset', 'McPhyInitTableOffset', 'DramDataRemapTblOffset', 'Reserved1']
    pointers = []
    for i, name in enumerate(names):
        value = parser.uint(base + 4 + i * 2)
        parser.add('vram/header/' + name, 'VRAM info', name, base + 4 + i * 2, 2, editable=False)
        if i < (3 if revision == 1 else 5) and value:
            if value < 20 or base + value + 4 > end:
                raise BiosError(f'VRAM {name} points outside its table')
            pointers.append((i, base + value))
    for name, relative in [('NumOfVRAMModule', 16), ('MemoryClkPatchTblVer', 17),
                           ('VramModuleVer', 18), ('Reserved2' if revision == 1 else 'McPhyTileNum', 19)]:
        parser.add('vram/header/' + name, 'VRAM info', name, base + relative, 1, editable=False)
    count = parser.uint(base + 16, 1)
    module_bound = min([pointer for _, pointer in pointers] + [end])
    position = base + 20
    for module in range(count):
        position = parser.module(module, position, version, module_bound)
    sections = sorted(set(pointer for _, pointer in pointers))
    if len(sections) != len(pointers):
        raise BiosError('VRAM subtables overlap at the same address')
    bounds = {start: (sections[i + 1] if i + 1 < len(sections) else end)
              for i, start in enumerate(sections)}
    block_names = ('mem_adjust_table', 'mem_clk_patch', 'per_byte_preset') if revision == 1 else (
        'mem_adjust_table', 'mem_clk_patch', 'mc_tile_adjust', 'mc_phy_init', 'dram_data_remap')
    for index, pointer in pointers:
        if revision == 2 and index == 4:
            parser.remap(pointer, parser.uint(base + 19, 1), bounds[pointer])
        else:
            parser.block(block_names[index], pointer, bounds[pointer])
