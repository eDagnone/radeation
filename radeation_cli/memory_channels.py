"""Turn off memory channels of GCN cards, to work around a bad memory chip or to keep only the best ones.

A GDDR5 channel is 32 bits wide and drives one chip, or two on boards with chips on both sides. The memory controller
only supports some channel counts, so turning off one channel usually means turning off more. docs/memory-channels.md
lists the evidence for each field written here.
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
CODES = {2: 1, 4: 2, 6: 5, 8: 3, 12: 7, 16: 8}
COUNTS = {4: (2,), 8: (4, 2), 12: (8, 6, 4, 2), 16: (8, 4, 2)}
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

_FIELDS = re.compile(r'vram/(modules/\d+/(ChannelMapCfg1?/|EnableChannels|ChannelNum|MemorySize|BankMapCfg)'
                     r'|header/McPhyTileNum|channel_map/|two_channel_rows/)')


def is_channel_field(key: str) -> bool:
    return bool(_FIELDS.match(key))


def _init_code(image: Image) -> tuple[int, bytes]:
    table = next((t for t in image.tables if (t['kind'], t['index']) == ('command', 5)), None)
    return (table['offset'], image.span(table['offset'], table['size'])) if table else (0, b'')


def append_fields(image: Image, fields: Fields) -> None:
    """Add the channel settings outside the memory modules: Hawaii's second map and Tahiti's controller table."""
    start, code = _init_code(image)
    if _TWO_MAPS in code:
        vram = image.table('data', 28)
        pointer = image.u16(vram['offset'] + 10)
        if pointer + 8 > vram['size']:
            raise BiosError('VRAM channel map points outside its table')
        for channel in range(16):
            fields.add(f'vram/channel_map/chan{channel}', 'Memory channel map', f'chan{channel}',
                       vram['offset'] + pointer + channel // 8 * 4, 4, low=channel % 8 * 4, bits=4)
    rows = _ROWS.search(code)
    if rows:
        at = int.from_bytes(rows[1], 'little')
        if at + _ROW_COUNT * 6 > len(code):
            raise BiosError('Memory controller table points outside its command')
        for row in range(_ROW_COUNT):
            path, group = f'vram/two_channel_rows/{row}/', f'Two-channel controller row {row}'
            offset = start + at + row * 6
            for controller in range(4):
                fields.add(f'{path}mcc{controller}', group, f'MC_XBAR_TWOCHAN MCC{controller}', offset + controller, 1)
            fields.add(path + 'EnableChannels', group, 'EnableChannels', offset + 4, 2)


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
        if 'vram/modules/0/EnableChannels' not in values:
            raise BiosError('Memory channels can be turned off on GCN cards with GDDR5 memory, from the HD 7000 to '
                            'the RX 500 series.')
        code = _init_code(Image(data, strict=False))[1]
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
            raise BiosError('The memory initialization of this BIOS is not supported. Turning off channels works on '
                            'the HD 7700 to 7900, R7 260 and 370, R9 270, 280, 290 and 390, and RX 470 to 590.')
        self.map = tuple(fields)
        if any(values[path + 'ChannelNum'] != CODES[self.total]
               or values[path + 'EnableChannels'] != (1 << self.total) - 1 for path in self.modules):
            raise BiosError(f'This BIOS does not use all {self.total} memory channels of its GPU. If they were turned '
                            'off by an edit, open the original BIOS to choose other channels.')
        if sorted(self.map) != list(range(len(self.map))) or any(
                values[f'{path}ChannelMapCfg/chan{i}'] != values[f'{module}ChannelMapCfg/chan{i}']
                for path in self.modules for i in range(min(8, len(self.map)))):
            raise BiosError('The memory channel map of this BIOS is not supported.')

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

    @property
    def megabytes(self) -> int:
        """VRAM of each channel."""
        return self._size(self.modules[0]) // self.total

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
