"""Turn off memory channels, to work around a bad memory chip or to keep only the best ones.

This covers HD 5000, some HD 6800, HD 6900 and GCN cards. A channel is 32 bits wide. It drives one GDDR5 chip, or more if the chips
are narrower or on both sides of the board. The memory controller only supports some channel counts, so turning off one
channel usually means turning off more. docs/memory-channels.md lists the evidence for each field written here.
"""
from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from functools import cached_property
from itertools import combinations, product
import json
from pathlib import Path
import re

from .binary import BiosError, Image
from .gcn_fields import Fields

NAMES = tuple(letter + digit for letter in 'ABCDEFGH' for digit in '01')
# NOOFCHAN of MC_SHARED_CHMAP, as in gmc_v6_0_mc_init of the Linux amdgpu driver.
CODES = {1: 0, 2: 1, 4: 2, 6: 5, 8: 3, 12: 7, 16: 8}
COUNTS = {2: (1,), 4: (2,), 8: (4, 2), 12: (8, 6, 4, 2), 16: (8, 4, 2)}
BANK_MAPS = {4: 0x75432, 2: 0x74321}
# The channels behind each Tahiti memory controller. Every row of the ROM's own table agrees with this wiring.
CONTROLLERS = ((0, 1, 2), (3, 4, 5), (9, 6, 7), (10, 11, 8))

# Instructions of MemoryControllerInit. WS 0x42 is the data pointer, which starts at the current memory module.
_MAP = bytes.fromhex('0104 0208 0000')  # MOVE MC_SHARED_CHREMAP, ID[0]
_ENABLE = bytes.fromhex('010c 4818 0800')  # MOVE REG[0x1848], EnableChannels
_BANK_MAP = bytes.fromhex('0104 d709 2400')  # MOVE REG[0x9d7], BankMapCfg
_TWO_MAPS = bytes.fromhex('661c 2d0c420a00') + _MAP + bytes.fromhex('0104 1c08 0400')  # Both maps, from VRAM_Info + 0xa
_TWOCHAN = bytes.fromhex('8c0c')  # MC_XBAR_TWOCHAN
_ROWS = re.compile(rb'\x66\xff\x2d\x0d\x42(..)\x21\x0d\x41\x06\x00', re.DOTALL)  # Pointer to 6-byte rows
_ROW_COUNT = 6
# HD 5000 and HD 6900 choose an 8-byte row of BankMapCfg and MC_SHARED_CHMAP by the channel count of the module.
_COUNT_ROWS = re.compile(rb'\x15[\x20\x25]\x40\x03\x66\xff\x2d\x0d\x42(..)\x2d\x0a\x42\x40' + re.escape(
    bytes.fromhex('0104 d709 0000' '010c 0108 0400' '523e') + _MAP), re.DOTALL)
# MOVE CONFIG_MEMSIZE, ID[0x14] << 6. Older cards shift by 4.
_SIZE_64MB = re.compile(rb'\x03\x24\x41\x14\x00\x15[\x00\x05]\x41\x06\x01\x02\x0a\x15\x41')
# SetMemoryClock of most HD 5000 cards: if the channel count is not that of the GPU, set MC_SEQ_CNTL.CHANNEL_DISABLE of
# each memory controller from a byte. There is one byte for each memory module, with one bit for each channel.
_DISABLE = re.compile(rb'\x03\x08\x41\x01\x08\x1b[\x08\x0d]\x41\x0c\x3e[\x20\x25]\x41[\x02\x03]\x44..'
                      rb'\x66\xff\x2d\x0d\x42(..)\x56[\x00\x08]\x41\x03\x30\x41\xcd\x05\x2d\x0a\x42\x41', re.DOTALL)
_SEQ_CNTL = bytes.fromhex('250a')  # Code that has this register but does not match _DISABLE is unknown.

_FIELDS = re.compile(r'vram/(modules/\d+/(ChannelMapCfg1?/|EnableChannels|ChannelNum|MemorySize|BankMapCfg)'
                     r'|header/McPhyTileNum|channel_map/|two_channel_rows/)'
                     r'|memory/modules/module_\d+/(channel_map_configuration|number_of_channel|disabled_channels)$')
_UNSUPPORTED = ('The memory initialization of this BIOS is not supported. Turning off channels works on the HD 5000, '
                'some HD 6800, HD 6900, HD 7700 to 7900, R7 260 and 370, R9 270, 280, 290 and 390, and RX 470 to 590.')
_REDUCED = ('This BIOS does not use all {} memory channels of its GPU. If they were turned off by an edit, open the '
            'original BIOS to choose other channels.')
_UNKNOWN_MAP = 'The memory channel map of this BIOS is not supported.'


def is_channel_field(key: str) -> bool:
    return bool(_FIELDS.match(key))


def _command(image: Image, index: int) -> tuple[int, bytes]:
    table = next((t for t in image.tables if (t['kind'], t['index']) == ('command', index)), None)
    return (table['offset'], image.span(table['offset'], table['size'])) if table else (0, b'')


def _data_offset(pattern: re.Pattern, code: bytes, size: int) -> int | None:
    """Return where a command reads its own data. Return None if this is unclear or not in the data after its code."""
    pointers = pattern.findall(code)
    if len(pointers) != 1:
        return None
    at = int.from_bytes(pointers[0], 'little')
    # The code ends with EOT and a data block that fills the rest of the command.
    data = next((i + 4 for i in range(len(code) - 3)
                 if code[i:i + 4] == b'\x5b\x7a' + (len(code) - i - 4).to_bytes(2, 'little')), len(code))
    return at if data <= at <= len(code) - size else None


def append_fields(image: Image, fields: Fields) -> None:
    """Add the channel settings outside the memory modules: Hawaii's second map and Tahiti's controller table."""
    start, code = _command(image, 5)
    if _TWO_MAPS in code:
        vram = image.table('data', 28)
        pointer = image.u16(vram['offset'] + 10)
        if pointer + 8 > vram['size']:
            raise BiosError('VRAM channel map points outside its table')
        for channel in range(16):
            fields.add(f'vram/channel_map/chan{channel}', 'Memory channel map', f'chan{channel}',
                       vram['offset'] + pointer + channel // 8 * 4, 4, low=channel % 8 * 4, bits=4)
    at = _data_offset(_ROWS, code, _ROW_COUNT * 6)
    if at is not None:
        for row in range(_ROW_COUNT):
            path, group = f'vram/two_channel_rows/{row}/', f'Two-channel controller row {row}'
            offset = start + at + row * 6
            for controller in range(4):
                fields.add(f'{path}mcc{controller}', group, f'MC_XBAR_TWOCHAN MCC{controller}', offset + controller, 1)
            fields.add(path + 'EnableChannels', group, 'EnableChannels', offset + 4, 2)


def append_legacy(data: bytes, schema: dict) -> dict:
    """Add the disabled channels of HD 5000 cards, next to the other fields of each memory module."""
    image = Image(data, strict=False)
    start, code = _command(image, 11)
    modules = {field['function'].partition(' - ')[0] for field in schema['fields']
               if field['function'].startswith('Memory Information Block #')}
    at = _data_offset(_DISABLE, code, len(modules))
    if at is not None and not image.invalid_tables:
        schema['fields'] += [dict(
            path=[105, module, 0], tab='MemInfo', function=f'Memory Information Block #{module}',
            name='Disabled channels', offset=start + at + module, kind='u8', radix=16, length=0, low_bit=0, high_bit=0,
            ext_flags=0, supported=True, unsupported_reason='', read_only=False, choices=[],
            description='One bit for each channel. Only used if the module has fewer channels than the GPU.')
            for module in range(len(modules))]
    return schema


@dataclass(frozen=True)
class Layout:
    channels: tuple[int, ...]  # In the order of the channel map
    speed: float | None  # Published benchmark score, in percent of the stock BIOS

    @property
    def names(self) -> list[str]:
        return [NAMES[channel] for channel in sorted(self.channels)]


class MemoryChannels:
    """The channels of one BIOS and the field values of each layout it supports."""

    def __init__(self, data: bytes, values: Mapping[str, object]) -> None:
        """values holds the fields of the unmodified BIOS. Raise BiosError if its channels cannot be turned off."""
        self.source = values
        if 'memory/modules/module_0/channel_map_configuration' in values:
            self._read_early(data)
            return
        if 'vram/modules/0/EnableChannels' not in values:
            raise BiosError(_UNSUPPORTED)
        code = _command(Image(data, strict=False), 5)[1]
        self.modules = [path for number in range(values['vram/header/NumOfVRAMModule'])
                        if (path := f'vram/modules/{number}/') + 'EnableChannels' in values]
        module = self.modules[0]
        if any(values[path + 'MemoryType'] >> 4 != 5 for path in self.modules):
            raise BiosError('Turning off memory channels is only supported with GDDR5 memory.')
        fields = [values[f'{module}ChannelMapCfg/chan{i}'] for i in range(8)]
        self.pairs = True  # Channels such as A0 and A1 only work together.
        if 'vram/two_channel_rows/0/mcc0' in values:
            self.family, self.total, fields = 'Tahiti', 12, fields[:4]
            self.pairs = False
        elif 'vram/channel_map/chan0' in values:
            self.family, self.total = 'Hawaii', 16
            fields = [values[f'vram/channel_map/chan{i}'] for i in range(16)]
        elif _MAP in code and _ENABLE in code:
            # Boards with 4 channels leave the rest of the map empty.
            self.total = 8 if sorted(fields) == list(range(8)) else 4
            fields = fields[:self.total]
            self.pairs = module + 'MemorySizeHigh' in values
            self.family = 'Pitcairn' if self.total == 8 else 'Bonaire' if self.pairs else 'Cape Verde'
        elif _MAP in code and _BANK_MAP in code and _TWOCHAN not in code:
            self.family, self.total = 'Polaris', 8
        else:
            raise BiosError(_UNSUPPORTED)
        self.map = tuple(fields)
        if any(values[path + 'ChannelNum'] != CODES[self.total]
               or values[path + 'EnableChannels'] != (1 << self.total) - 1 for path in self.modules):
            raise BiosError(_REDUCED.format(self.total))
        if sorted(self.map) != list(range(len(self.map))) or any(
                values[f'{path}ChannelMapCfg/chan{i}'] != values[f'{module}ChannelMapCfg/chan{i}']
                for path in self.modules for i in range(min(8, len(self.map)))):
            raise BiosError(_UNKNOWN_MAP)
        unit = 1 if self.family == 'Polaris' else 64
        for path in self.modules:
            self._check_size(self._size(path) // unit, self.total)

    def _read_early(self, data: bytes) -> None:
        """Read an HD 5000 or HD 6900 BIOS."""
        image, values = Image(data, strict=False), self.source
        code = _command(image, 5)[1]
        rows = _data_offset(_COUNT_ROWS, code, 8)
        if rows is None or not _SIZE_64MB.search(code):
            raise BiosError(_UNSUPPORTED)
        # The table ends with the row for all channels of the GPU. The top bits of MC_SHARED_CHMAP hold the count.
        table = code[rows:][:32]
        counts = [1 << number for number, high in enumerate(table[5::8]) if high >> 4 == number]
        self.family, self.total, self.pairs = 'TeraScale', max(counts, default=0), False
        self.modules = [key.removesuffix('number_of_channel') for key in values if key.startswith('memory/modules/')
                        and key.endswith('/number_of_channel')]
        if self.total not in COUNTS or not set(COUNTS[self.total]) <= set(counts):
            raise BiosError(_UNSUPPORTED)
        if _SEQ_CNTL in _command(image, 11)[1] and self.modules[0] + 'disabled_channels' not in values:
            raise BiosError('Memory channels cannot be turned off because the memory clock code of this BIOS is damaged '
                            'or unknown.')
        # Some BIOSes keep a module from a larger GPU, whose channel count has no row here.
        if {1 << values[path + 'number_of_channel'] for path in self.modules} & set(counts) != {self.total}:
            raise BiosError(_REDUCED.format(self.total))
        maps = {values[path + 'channel_map_configuration'] for path in self.modules}
        self.map = tuple(min(maps) >> channel * 3 & 7 for channel in range(self.total))
        if len(maps) != 1 or sorted(self.map) != list(range(self.total)):
            raise BiosError(_UNKNOWN_MAP)
        for path in self.modules:
            self._check_size(values[path + 'memory_size'], 1 << values[path + 'number_of_channel'])

    def _check_size(self, stored: int, channels: int) -> None:
        """Reject a stored VRAM size that would be zero or rounded with fewer channels."""
        if not stored or stored * min(COUNTS[self.total]) % channels:
            raise BiosError('The VRAM size of this BIOS cannot be divided between its memory channels.')

    @property
    def groups(self) -> list[tuple[int, ...]]:
        """Channels that depend on each other: those of a memory controller, or those of a letter."""
        if self.family == 'Tahiti':
            return [CONTROLLERS[controller] for controller in self.map]
        return [(i, i + 1) for i in range(0, self.total, 2)]

    def _size(self, module: str) -> int:
        """Return the VRAM of a memory module in MB."""
        size = self.source[module + 'MemorySize'] | self.source.get(module + 'MemorySizeHigh', 0) << 8
        return size if module + 'BankMapCfg' in self.source else size * 64

    def vram(self, count: int) -> str:
        """Return the VRAM of some channels. It is ambiguous if a board strap selects between chips of several sizes."""
        if self.family == 'TeraScale':
            sizes = {self.source[path + 'memory_size'] * 64 >> self.source[path + 'number_of_channel']
                     for path in self.modules}
        else:
            sizes = {self._size(path) // self.total for path in self.modules}
        return ' or '.join(str(size * count) for size in sorted(sizes)) + ' MB'

    def _sets(self, count: int) -> Iterator[tuple[int, ...]]:
        if self.family == 'Tahiti':
            size = 3 if count == 6 else 2
            for groups in combinations(self.groups, count // size):
                for parts in product(*(combinations(group, size) for group in groups)):
                    yield tuple(channel for part in parts for channel in part)
        elif self.pairs:
            for groups in combinations(sorted(self.groups, key=lambda group: self.map.index(group[0])), count // 2):
                kept = {channel for group in groups for channel in group}
                yield tuple(channel for channel in self.map if channel in kept)
        else:
            yield from combinations(self.map, count)

    @cached_property
    def layouts(self) -> list[Layout]:
        """Every supported layout, largest and then fastest first."""
        speeds = {}
        for names, speed in json.loads(Path(__file__).with_name('memory_channel_speeds.json').read_text()).get(
                self.family, {}).items():
            channels = tuple(map(NAMES.index, names.split()))
            speeds[frozenset(channels)] = channels, speed
        result = []
        for count in COUNTS[self.total]:
            for channels in self._sets(count):
                # The order affects the speed, so use the fastest published one. Tahiti orders controllers instead.
                order, speed = speeds.get(frozenset(channels), (channels, None))
                result.append(Layout(channels if self.family == 'Tahiti' else order, speed))
        return sorted(result, key=lambda layout: (-len(layout.channels), -(layout.speed or 0)))

    def without(self, channels: Collection[int]) -> list[Layout]:
        return [layout for layout in self.layouts if not set(channels) & set(layout.channels)]

    def values(self, layout: Layout) -> dict[str, int]:
        """Return the field values that a layout needs."""
        kept, count = set(layout.channels), len(layout.channels)
        mask = sum(1 << channel for channel in kept)
        result = {}
        if self.family == 'Tahiti':
            order = [controller for controller in self.map if kept & set(CONTROLLERS[controller])]
            for row in range(_ROW_COUNT):  # A board strap selects the row.
                path = f'vram/two_channel_rows/{row}/'
                result[path + 'EnableChannels'] = mask
                for controller in order:
                    ports = [i for i, channel in enumerate(CONTROLLERS[controller]) if channel in kept]
                    if len(ports) == 2:
                        result[f'{path}mcc{controller}'] = 1 | ports[0] << 1 | ports[1] << 3
        else:
            order = list(layout.channels)
        order += [channel for channel in range(len(self.map)) if channel not in order]
        if self.family == 'TeraScale':
            unused = -1 << self.total * 3  # Keep the map of channels that the GPU lacks.
            channel_map = sum(channel << i * 3 for i, channel in enumerate(order))
            for path in self.modules:
                source = self.source[path + 'channel_map_configuration']
                # The memory size follows from the number of channels.
                result[path + 'number_of_channel'] = CODES[count]
                result[path + 'channel_map_configuration'] = source & unused | channel_map
                if path + 'disabled_channels' in self.source:
                    result[path + 'disabled_channels'] = 0xff ^ mask
            return result
        if self.family == 'Hawaii':
            result.update({f'vram/channel_map/chan{i}': channel for i, channel in enumerate(order)})
        if self.family == 'Polaris':
            result['vram/header/McPhyTileNum'] = count // 2
        for path in self.modules:
            result.update({f'{path}ChannelMapCfg/chan{i}': channel for i, channel in enumerate(order[:8])})
            result[path + 'ChannelNum'] = CODES[count]
            size = self._size(path) * count // self.total
            if self.family == 'Polaris':
                # EnableChannels stays, as in the published procedure.
                result[path + 'BankMapCfg'] = BANK_MAPS[count]
                result[path + 'MemorySize'] = size
            else:
                result[path + 'EnableChannels'] = mask
                result[path + 'MemorySize'] = size // 64 & 0xff
                if path + 'MemorySizeHigh' in self.source:
                    result[path + 'MemorySizeHigh'] = size // 64 >> 8
        return result

    @cached_property
    def stock(self) -> dict[str, int]:
        """The source value of every field that any layout changes."""
        return {key: self.source[key] for layout in self.layouts for key in self.values(layout)}

    def current(self, values: Mapping[str, object]) -> Layout | None:
        """Return the layout of edited field values, or None if they match no layout."""
        now = {key: values[key] for key in self.stock}
        if now == self.stock:
            return Layout(tuple(range(self.total)), 100.0)
        return next((layout for layout in self.layouts if now == {**self.stock, **self.values(layout)}), None)
