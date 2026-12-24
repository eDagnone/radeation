"""Thermal controller parameter aliases and PPGen binary normalization."""
from functools import lru_cache
import json
from pathlib import Path
from .binary import PowerPlayError, span
from .parameters import Parameter

TYPES = {'None': 0, 'LM63': 1, 'LM64': 5, 'Internal': 7, 'Internal770': 8,
         'ADT7473': 9, 'InternalKong': 10, 'ExternalGPIO': 11, 'Evergreen': 12,
         'Sumo': 14, 'Nislands': 15, 'Sislands': 16,
         'ADT7473WithInternal': 137, 'EMC2103WithInternal': 141}


@lru_cache(maxsize=1)
def layouts() -> dict[str, dict]:
    return json.loads(Path(__file__).with_name('thermal.json').read_text())


class Thermal:
    def __init__(self, asic: str, kind: str = 'None', data: bytes | bytearray | None = None) -> None:
        if kind not in TYPES:
            raise PowerPlayError(f'Unknown thermal controller {kind}')
        if data is not None:
            span(data, 0, 8)
            kind = next((name for name, value in TYPES.items() if value == data[0]), 'None')
            if kind == 'InternalKong':
                kind = 'None'
        self.kind = kind
        key = 'ThermalController' if kind in ('None', 'Sislands') else kind + 'ThermalController'
        self.base = bytes.fromhex(layouts()[key]['zero'])
        self.specs = layouts()[key]['parameters']
        self.parameters = {p['field']: Parameter(p['name'], p['label'], p['default']) for p in self.specs}
        if data is not None:
            for spec in self.specs:
                p = self.parameters[spec['field']]
                if spec['offset'] == 0 or (kind == 'LM63' and spec['field'] == 'fanNotPresent'):
                    continue
                value = data[spec['offset']] * spec['scale']
                if spec['field'] in ('i2cLine', 'i2cAddress'):
                    p.value = value
                else:
                    p.extract(value, asic)

    def encode(self, asic: str) -> bytes:
        output = bytearray(self.base)
        absent = self.parameters.get('fanNotPresent')
        for spec in self.specs:
            p = self.parameters[spec['field']]
            if spec.get('requires_fan_present') and absent and absent.value:
                continue
            if spec['offset'] == 0 or spec['field'] in ('i2cLine', 'i2cAddress'):
                value = p.value if p.value <= 255 else 0
            else:
                value = p.insert(0, asic) // spec['scale']
            output[spec['offset']] |= value & 255
        return bytes(output)
