"""Nonclock state and fan components for the legacy PowerPlay model."""
from functools import lru_cache
import json
import math
from pathlib import Path
import struct
from .binary import PowerPlayError, put, read, span
from .parameters import Parameter, flags_value, description


@lru_cache(maxsize=1)
def templates() -> dict[str, list[dict]]:
    return json.loads(Path(__file__).with_name('templates.json').read_text())


def template_parameters(asic: str, kind: str) -> dict[str, Parameter]:
    return {p['field']: Parameter(p['name'], p['label'], p['default'])
            for p in templates()[f'{asic}/{kind}']}


class NonClock:
    def __init__(self, asic: str, data: bytes | bytearray | None = None) -> None:
        self.parameters = template_parameters(asic, 'NonClockInfo')
        if data is None:
            return
        span(data, 0, 12)
        caps = read(data, 4, 4)
        for path, p in self.parameters.items():
            if path.startswith('classification['):
                p.extract(read(data, 0, 2), asic)
            elif path.startswith('caps['):
                p.extract(caps & 0xf007, asic)
            elif path == 'pcieLanes':
                p.extract(caps // 8 + 1, asic)
            elif path == 'm3arb':
                p.extract((caps // 131072) & 3, asic)
            elif path == 'powerBudget':
                p.extract(data[8], asic)
            elif len(data) != 12:
                if path.startswith('classification2['):
                    p.extract(read(data, 9, 2), asic)
                elif path in ('VCLK', 'DCLK'):
                    p.extract(read(data, 11 if path == 'VCLK' else 15, 4), asic)

    def by_name(self, name: str) -> Parameter:
        return next(p for p in self.parameters.values() if p.name == name)

    @property
    def is_boot(self) -> bool:
        return any((p.name == 'ClassificationFlagBootState' and p.value != 0) or
                   (p.name == 'ClassificationFlagSpecialState' and p.value == 8)
                   for p in self.parameters.values())

    def encode(self, asic: str) -> bytes:
        output = bytearray(24)
        try:
            for parameter in self.parameters.values():
                description(parameter.name, asic)
        except PowerPlayError:
            return bytes(output)
        for prefix, offset, size in (('classification[', 0, 2), ('classification2[', 9, 2), ('caps[', 4, 4)):
            value = flags_value([p for path, p in self.parameters.items() if path.startswith(prefix)], asic)
            if prefix == 'caps[':
                lanes = self.parameters['pcieLanes'].insert(0, asic)
                arb = self.parameters['m3arb'].insert(0, asic)
                value |= ((lanes - 1) * 8) | (arb * 131072)
                value &= 0xffffffff
            put(output, offset, size, value)
        for path, offset, size in (('powerBudget', 8, 1), ('VCLK', 11, 4), ('DCLK', 15, 4)):
            put(output, offset, size, self.parameters[path].value & ((1 << (size * 8)) - 1))
        return bytes(output)


def float32(value: float) -> float:
    return struct.unpack('<f', struct.pack('<f', value))[0]


def float_to_ulong(value: float) -> int:
    # Match the unchecked CLR conversion used by PPGen, including negative slopes.
    if math.isnan(value) or math.isinf(value):
        return 0
    return int(value) % (1 << 64)


class Fan:
    def __init__(self, asic: str, revision: int = 1, data: bytes | bytearray | None = None) -> None:
        self.revision = revision
        self.parameters = template_parameters(asic, 'FanTableConfig')
        if data is None:
            return
        span(data, 0, 16 if revision == 2 else 14)
        self.revision = data[0]
        self.parameter(8).value = data[1]
        if self.revision == 2:
            self.parameter(9).value = read(data, 14, 2)
        values = [0.0] * 6
        for i, offset in enumerate((2, 8, 4, 10, 6, 12)):
            values[i] = float32(read(data, offset, 2) / 100.0)
            self.parameter(i).value = int(float32(values[i] * 100.0))
        points = [int(value) for value in values]
        for i in range(2):
            dy = points[i * 2 + 3] - points[i * 2 + 1]
            dx = points[i * 2 + 2] - points[i * 2]
            ratio = float32(dy / dx) if dx else (math.copysign(math.inf, dy) if dy else math.nan)
            slope = float32(float32(math.atan(ratio)) * float32(180 / float32(math.pi)))
            self.parameter(6 + i).value = float_to_ulong(slope)

    def parameter(self, index: int) -> Parameter:
        return self.parameters[f'FanTableparameters[{index}]']

    def encode(self, asic: str) -> bytes:
        output = bytearray(16 if self.revision == 2 else 14)
        output[0] = self.revision
        output[1] = self.parameter(8).value & 255
        for i, offset in enumerate((2, 8, 4, 10, 6, 12)):
            put(output, offset, 2, self.parameter(i).value)
        if self.revision == 2:
            put(output, 14, 2, self.parameter(9).value)
        return bytes(output)
