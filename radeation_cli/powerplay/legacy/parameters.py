"""Parameter values and trusted firmware field descriptions."""
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
from .binary import PowerPlayError, unsigned


@lru_cache(maxsize=1)
def definitions() -> dict[str, dict[str, dict]]:
    return json.loads(Path(__file__).with_name('definitions.json').read_text())


def description(name: str, asic: str) -> dict:
    try:
        return definitions()['SI' if asic == 'SI' else 'nonSI'][name]
    except KeyError as error:
        raise PowerPlayError(f'Parameter {name} is unavailable for {asic}') from error


@dataclass
class Parameter:
    name: str
    label: str
    value: int

    @classmethod
    def create(cls, name: str, label: str, asic: str) -> "Parameter":
        return cls(name, label.lstrip('#'), description(name, asic)['default'])

    def describe(self, asic: str) -> dict:
        spec = description(self.name, asic)
        return dict(name=self.name, label=self.label, value=self.value,
                    **{key: spec[key] for key in ('minimum', 'maximum', 'bit_mask', 'units', 'decimals')})

    def edit(self, value: int, asic: str) -> None:
        unsigned(value, 64, self.name)
        if value == self.value:
            return
        spec = description(self.name, asic)
        if not spec['minimum'] <= value <= spec['maximum'] or value & ~spec['bit_mask']:
            raise PowerPlayError(f'{self.name}: {value} exceeds bounds or bit mask')
        self.value = value

    def extract(self, value: int, asic: str) -> None:
        spec = description(self.name, asic)
        self.value = (value >> spec['shift']) & spec['bit_mask']

    def insert(self, value: int, asic: str) -> int:
        spec = description(self.name, asic)
        mask = spec['bit_mask'] << spec['shift']
        return (value & ~mask) | ((self.value & spec['bit_mask']) << spec['shift'])


def flags_value(parameters: Iterable[Parameter], asic: str) -> int:
    result = 0
    for parameter in parameters:
        result = parameter.insert(result, asic)
    return result
