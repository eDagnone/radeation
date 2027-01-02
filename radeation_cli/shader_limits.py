"""Experimental: remove the shader limits that the startup code of some HD 5000 to RX 500 cards sets.

Each limit is a constant in the code that writes GC_USER_SHADER_ARRAY_CONFIG, or GC_USER_SHADER_PIPE_CONFIG on older cards.
These registers can only add restrictions to those in the fuses of the GPU. docs/shader-limits.md lists the evidence.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping
import hashlib
import re

from .binary import Image
from .gcn_fields import Fields
from .memory_channels import _command

UNITS = 'shader/units_per_engine'
ENGINE = 'shader/engine_'  # Followed by the number of the shader engine or array
UNIT = 'shader/unit_off'
DOUBLE = 'shader/double_precision_rate'
GROUP = 'Shader limits (experimental)'


def _pattern(text: str) -> re.Pattern:
    """Compile a pattern with bytes in uppercase hexadecimal. A dot is any byte."""
    return re.compile(re.sub('[0-9A-F]{2}', r'\\x\g<0>', text.replace(' ', '')).encode(), re.DOTALL)


# ASIC_Init of GCN cards, from the parameter size in its header to the limits. Most delays (51) are editable.
# The double precision limit: if the fuses leave CC_GC_SHADER_ARRAY_CONFIG.DPFP_RATE at zero, set the one of the user register
# for all engines. The limit of units: MOVE PS[2], imm32; CALL_TABLE 32.
_INIT = _pattern('0008 02010200 5247 5202 02650207 520D (?P<select> 550002 520D 5223 2C250201 3D2502. 451700 51.)?(?:523D)?'
                 '(?:4A256F2206 493E00 010500C2000000E0 5C257022F9 (?P<rate>00|04))?'
                 '(?:0205020000 (?P<keep>.)(?P<total>.) 5220)?')
# Table 32 reads the fused-off units of each engine and turns off more until PS[0][23:16] are left of PS[0][31:24]. It looks for
# a working unit from the last one down (33) or from the first one up (2D). Its data ends with the engines to limit.
_HARVEST = _pattern('370000 66FF 2D0D42(?:BD|C1)00 560041 03214100 150D4102 2D0A4241 0304010000 66FF 2D0D42(?:C9|CD)00'
                    '03050000000040 560040 54000000 034C000000 010200C200 010A000001 0398410100 560841 03224341 4C8A4144 495F00'
                    '2D654101 2D254101 3E394100 455000 3E714100 47(?:A1|A5)00 33714100 (?:03394100)?03(?P<first>394100|2541.)'
                    '(?P<step>33|2D)254101 03224341 4C8A4144 49(?:79|7D)00 0F8A4144 33654101 3E654100 49(?:79|7D)00 011A000001'
                    '019A010041 2D0D420200 2D254001 3E2540(?P<count>.) 493900 010500C2000000E0 5B'
                    '7A1400 6F2270223D26DF2640224122 (?P<engines>(?:00[00-03]){4})')
# Table 35 of the R9 285 and R9 290X. It runs just before the limit and selects the register block of the registers below.
_SELECTS_BLOCK_0 = ('868b0179fa94b11813f2712ffd77d92f10a61a9b7678694cefddaa32e7ab072d',
                    '00676ed34295a1a1b3021e3275f598809d94b281f30704ae70a082e79917fb09')
# The end of ASIC_RegistersInit of the FirePro M4000. For both shader arrays, it turns off as many of the 5 units as its data
# says, less those that the fuses turned off. It starts with the unit in a mask.
_ARRAYS = _pattern('560040 03054600000040 03054739000000 66FF 2D0D42.. 0102400047 03B0414100 03F24141 03654105 562041 43..'
                   '1B3D4101 3E654100 44.. 33654101 4CE54101 44.. 2D254101 43.. 03F24141 03654105 032540(?P<first>.) 0364400000'
                   '3E624041 47.. 33624041 43.. 1B3D4101 15254001 3E654100 44.. 33654101 4CE54101 49.. 0FA24140 33654001'
                   '3E654000 49.. 01020B2046 01B2702241 2DA54001 2D054701000000 3EA54002 45.. 03A54601 69654601 2D0D420100'
                   '3EA54002 49.. 01050B20000000E0 5B 7A0400 (?P<arrays>[0001]{2})..\\Z')
# In ASIC_RegistersInit of HD 5000 and 6000 cards: if the fuses turned off none of the SIMD units, turn off some in each engine.
_SIMDS = _pattern('4A8D5422(?P<all>FF03|7F00|FF0F) 49(?P<end>..) (?:01050B20000000. (?:0105F10F000000.)?)?0D0555220000(?P<mask0>..)'
                  '(?:01050B20000001. (?:0105F10F000001.)? 0D0555220000(?P<mask1>..) 01050B20000000C0 (?:0105F10F000000C0)?)?')


def append_fields(image: Image, fields: Fields) -> None:
    """Add the limits of a GCN card."""
    start, code = _command(image, 0)
    init = _INIT.match(code, 4)
    if init and (not init['select'] or hashlib.sha256(_command(image, 35)[1]).hexdigest() in _SELECTS_BLOCK_0):
        if init['keep'] and init['total'][0] - init['keep'][0] in (0, 1):
            _append_harvest(image, fields, start + init.start('keep'), init['total'][0])
        if init['rate']:
            field = fields.add(DOUBLE, GROUP, 'Double precision limit', start + init.start('rate'), 1, low=1, bits=2,
                               description='DPFP_RATE of GC_USER_SHADER_ARRAY_CONFIG, for GPUs whose fuses do not set it.')
            field['choices'] = [dict(value=0, label='None'), dict(value=2, label='1/8 rate')]
            field['allowed_values'] = sorted({0, field['value']})
    start, code = _command(image, 2)
    if arrays := _ARRAYS.search(code):
        _set_choices(fields.add(UNIT, GROUP, 'Unit that stays off', start + arrays.start('first'), 1),
                     [(1 << unit, f'Unit {unit}') for unit in range(5)])
        for index in range(2):
            _set_choices(fields.add(f'{ENGINE}{index}', GROUP, f'Shader array {index}', start + arrays.start('arrays') + index, 1),
                         [(0, 'All units on'), (1, 'One unit off')])


def _append_harvest(image: Image, fields: Fields, keep: int, total: int) -> None:
    start, code = _command(image, 32)
    match = _HARVEST.fullmatch(code, 6)
    if not match:
        return
    field = fields.add(UNITS, GROUP, 'Compute units per shader engine', keep, 1,
                       description=f'The BIOS turns off working units above this number. The GPU has {total}.')
    field['allowed_values'] = [total - 1, total]
    engines = range(match['count'][0])
    for index in engines:
        field = fields.add(f'{ENGINE}{index}', GROUP, f'Engine to limit {index}', start + match.start('engines') + 2 * index + 1, 1,
                           description='The BIOS limits the engines in this list. An engine that is missing keeps all its units.')
        field['allowed_values'] = list(engines)
    # MOVE WS[0x41].b0, PS[0].b3 starts below the total. An immediate operand has the same size, and can start anywhere.
    down = match['step'] == b'\x33'
    values = [bytes((0x25, 0x41, unit + 1 if down else unit - 1 & 255)) for unit in range(total)]
    if down:
        values[-1] = bytes.fromhex('394100')
    _set_choices(fields.add(UNIT, GROUP, 'Unit that stays off', start + match.start('first'), 3,
                            description='The first unit that the BIOS tries to turn off in each engine that it limits.'),
                 [(int.from_bytes(value, 'little'), f'Unit {unit}') for unit, value in enumerate(values)])


def _set_choices(field: dict, choices: list[tuple[int, str]]) -> None:
    field['choices'] = [dict(value=value, label=label) for value, label in choices]
    field['allowed_values'] = [value for value, _ in choices]


def append_legacy(data: bytes, schema: dict) -> dict:
    """Add the limits of an HD 5000 or 6000 card."""
    start, code = _command(Image(data, strict=False), 2)
    match = _SIMDS.search(code)
    if match and int.from_bytes(match['end'], 'little') == match.end():
        choices = [(0, 'None'), *((1 << unit, f'Unit {unit}') for unit in range(int.from_bytes(match['all'], 'little').bit_count()))]
        masks = [name for name in ('mask0', 'mask1') if match[name]]
        if all(int.from_bytes(match[name], 'little') in dict(choices) for name in masks):
            for index, name in enumerate(masks):
                field = dict(path=[106, index, 0], tab='Shader', function='Limits', name=f'Engine {index}',
                             offset=start + match.start(name), kind='u16', bits=16, radix=16, length=0, low_bit=0, high_bit=0,
                             ext_flags=0, supported=True, unsupported_reason='', read_only=False,
                             description='The SIMD unit that the BIOS turns off, if the fuses turned off none.')
                _set_choices(field, choices)
                schema['fields'].append(field)
    return schema


class Units:
    """The shader units that a BIOS turns off. entries holds its fields with the source values."""

    def __init__(self, entries: Mapping[str, dict]) -> None:
        self.entries = {key: entry for key, entry in entries.items() if key == UNITS or key == UNIT or key.startswith(ENGINE)}
        self.stock = {key: entry['value'] for key, entry in self.entries.items()}
        self.engines = [key for key in self.stock if key.startswith(ENGINE)]
        self.shared = UNIT in self.stock  # Whether the same unit stays off in each engine that is limited
        self.arrays = self.shared and UNITS not in self.stock  # Whether the BIOS limits shader arrays, not shader engines
        self.pickers = [UNIT] if self.shared else self.engines  # The fields that choose a unit
        self.total = len(self.units(self.pickers[0])) if self.pickers else 0
        # Only the HD 5000 and 6800 have 80 shaders in a unit. The HD 6900 has 12 units in each engine, and they have fewer.
        self.shaders = 80 if not self.shared and self.total < 12 else 64

    def units(self, key: str) -> list[dict]:
        """Return the units that a picker can turn off."""
        return [choice for choice in self.entries[key]['choices'] if choice['value']]

    def limited(self, values: Mapping[str, int]) -> set[int]:
        """Return the engines in which one unit is off."""
        if UNITS in values:
            return {values[key] for key in self.engines} if values[UNITS] < self.total else set()
        return {index for index, key in enumerate(self.engines) if values[key]}

    def limit(self, values: Mapping[str, int], engines: Collection[int]) -> dict[str, int]:
        """Return the field values that turn off a unit in these engines only."""
        if UNITS in self.stock:
            return {UNITS: self.total - bool(engines), **{
                key: index if index in engines or not engines else min(engines) for index, key in enumerate(self.engines)}}
        return {key: (values[key] or self.stock[key] or self.entries[key]['allowed_values'][-1]) if index in engines else 0
                for index, key in enumerate(self.engines)}

    def count(self, limited: Collection[int]) -> int:
        """Return the shaders of a GPU whose fuses turned off no unit."""
        return (len(self.engines) * self.total - len(limited)) * self.shaders
