"""Experimental: disable or enable each shader unit on HD 5000 to RX 500 cards whose startup code disables some.

The code writes GC_USER_SHADER_ARRAY_CONFIG, or GC_USER_SHADER_PIPE_CONFIG on older cards.
These registers can only add restrictions to those in the fuses of the GPU. docs/shader-limits.md lists the evidence.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import re

from .binary import BiosError, Image
from .gcn_fields import Fields

ENGINE = 'shader/engine_'  # Followed by the number of the shader engine or array. Each set bit is a disabled unit.
FUSES = 'shader/disabled_units_and_fuses'
DOUBLE = 'shader/double_precision_rate'
GROUP = 'Shader limits (experimental)'
DESCRIPTION = 'Each set bit is a unit that the BIOS turns off.'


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
# An edit replaces the count of the working units (edited) and the addresses of registers that this table never uses (masks).
_HARVEST = _pattern('370000 66FF 2D0D42(?:BD|C1)00 560041 03214100 150D4102 2D0A4241 0304010000 66FF 2D0D42(?P<data>.)00'
                    '03050000000040 560040 54000000 034C00(?:00|08)00 010200C200 010A000001 0398410100'
                    '(?P<count>560841 03224341 4C8A4144 495F00 2D654101 2D254101 3E394100 455000 3E714100'
                    '|(?P<edited>030C41(?:.{6}){5}))'
                    '47(?:A1|A5)00 33714100 (?:03394100)?03(?:394100|2541FF)(?P<step>33|2D)254101 03224341 4C8A4144 49(?:79|7D)00'
                    '0F8A4144 33654101 3E654100 49(?:79|7D)00 (?P<write>)011A000001 019A010041 2D0D420200 2D254001'
                    '3E2540(?P<total>.) 493900 010500C2000000E0 5B 7A1400 6F227022(?P<masks>.{8})(?P<engines>0000 0001 0002 0003)')
# Table 35 of the R9 285 and R9 290X. It runs just before the limit and selects the register block of the registers below.
_SELECTS_BLOCK_0 = ('868b0179fa94b11813f2712ffd77d92f10a61a9b7678694cefddaa32e7ab072d',
                    '00676ed34295a1a1b3021e3275f598809d94b281f30704ae70a082e79917fb09')
# The end of ASIC_RegistersInit of the FirePro M4000. For both shader arrays, it turns off as many of the 5 units as its data
# says, less those that the fuses turned off. It starts with the first unit. An edit replaces the count here too.
_ARRAYS = _pattern('560040 03054600000040 03054739000000 66FF 2D0D42.. 0102400047 03B0414100'
                   '(?P<count>03F24141 03654105 562041 43.. 1B3D4101 3E654100 44.. 33654101 4CE54101|(?P<edited>560841(?:.{6}){5}))'
                   '44.. 2D254101 43.. 03F24141 03654105 03254001 0364400000'
                   '3E624041 47.. 33624041 43.. 1B3D4101 15254001 3E654100 44.. 33654101 4CE54101 49.. 0FA24140 33654001'
                   '3E654000 49.. (?P<write>)01020B2046 01B2702241 2DA54001 2D054701000000 3EA54002 45.. 03A54601 69654601'
                   '2D0D420100 3EA54002 49.. 01050B20000000E0 5B 7A0400 (?P<masks>..)..\\Z')
# In ASIC_RegistersInit of HD 5000 and 6000 cards: if the fuses turned off none of the SIMD units, turn off some in each engine.
_SIMDS = _pattern('4A8D5422(?P<all>FF03|7F00|FF0F) 49(?P<end>..) (?:01050B20000000. (?:0105F10F000000.)?)?0D0555220000(?P<mask0>..)'
                  '(?:01050B20000001. (?:0105F10F000001.)? 0D0555220000(?P<mask1>..) 01050B20000000C0 (?:0105F10F000000C0)?)?')




class _Limits:
    """The units that a GCN card turns off. masks has the disabled units of each engine."""

    def __init__(self, image: Image, init: re.Match | None) -> None:
        self.masks: list[int] = []
        self.kind = 'Engine'
        start, code = image.command(32)
        if init and init['keep'] and init['total'][0] - init['keep'][0] in (0, 1) and (match := _HARVEST.fullmatch(code, 6)) \
                and 0 < init['total'][0] < 16 and 0 < match['total'][0] <= 4 \
                and match['data'][0] == match.start('masks' if match['edited'] else 'engines'):
            self.total, self.size = init['total'][0], 2
            unit = self.total - 1 if match['step'] == b'\x33' else 0
            limited = match['engines'][1::2] if init['keep'] != init['total'] else ()
            stock = [(index in limited) << unit for index in range(match['total'][0])]
        else:
            self.kind = 'Array'
            start, code = image.command(2)
            match = _ARRAYS.search(code)
            if not match:
                return
            self.total, self.size = 5, 1
            stock = list(match['masks'])
            if not match['edited'] and max(stock) > 1:
                return
        self.start, self.code, self.match = start, code, match
        # The highest bit keeps the original rule for an engine: turn off nothing if the fuses already turned off a unit.
        self.rule = 1 << 8 * self.size - 1
        self.stored = [mask | self.rule for mask in stock]
        if match['edited']:
            self.stored = [int.from_bytes(match['masks'][at:at + self.size], 'little')
                           for at in range(0, len(stock) * self.size, self.size)]
            if self.write(self.stored) != code:
                return
        self.masks = [value & ~self.rule for value in self.stored]

    def offset(self, engine: int) -> int:
        return self.start + self.match.start('masks') + engine * self.size

    def write(self, stored: list[int]) -> bytes:
        """Return the table with code that turns off the units in its data."""
        match, result = self.match, bytearray(self.code)
        at, end = match.start('count'), match.start('write').to_bytes(2, 'little').hex()
        if self.size == 2:
            # Get the mask of the engine. If it has the rule and the fuses turned off a unit, skip it. Else add it to the fuses.
            apply = (at + 20).to_bytes(2, 'little').hex()
            code = f'030C410000 4C654180 44{apply} 4C8D41{((1 << self.total) - 1).to_bytes(2, "little").hex()} 49{end}' \
                   f'0965417F 0F8A4141 43{end} 66FF'
            data = match.start('masks')
            result[match.start('data')] = data
            result[match.start('count') - 17] = match.start('engines') - data
        else:
            apply = (at + 22).to_bytes(2, 'little').hex()
            code = f'560841 0324410000 4C254180 44{apply} 4CA5411F 49{end} 0925417F 0FA24141 43{end}'
        result[at:match.end('count')] = bytes.fromhex(code)
        masks = b''.join(value.to_bytes(self.size, 'little') for value in stored)
        result[match.start('masks'):match.start('masks') + len(masks)] = masks
        return bytes(result)


def append_fields(image: Image, fields: Fields) -> None:
    """Add the disabled units of a GCN card."""
    start, init = _init(image)
    if init and init['rate']:
        field = fields.add(DOUBLE, GROUP, 'Double precision limit', start + init.start('rate'), 1, low=1, bits=2,
                           description='DPFP_RATE of GC_USER_SHADER_ARRAY_CONFIG, for GPUs whose fuses do not set it.')
        field['choices'] = [dict(value=0, label='None'), dict(value=2, label='1/8 rate')]
        field['allowed_values'] = sorted({0, field['value']})
    limits = _Limits(image, init)
    for index, mask in enumerate(limits.masks):
        field = fields.add(f'{ENGINE}{index}', GROUP, f'{limits.kind} {index}', limits.offset(index), limits.size,
                           bits=limits.total, description=DESCRIPTION)
        field.update(value=mask, maximum=(1 << limits.total) - 2)


def _init(image: Image) -> tuple[int, re.Match | None]:
    """Return the offset of ASIC_Init and the limits in it."""
    start, code = image.command(0)
    init = _INIT.match(code, 4)
    if init and init['select'] and hashlib.sha256(image.command(35)[1]).hexdigest() not in _SELECTS_BLOCK_0:
        init = None
    return start, init


def patches(data: bytes, values: Mapping[str, int]) -> list[tuple[int, bytes]]:
    """Return the bytes to change for new values of the disabled units of a GCN card."""
    if not values:
        return []
    image = Image(data)
    limits = _Limits(image, _init(image)[1])
    stored = list(limits.stored)
    for key, mask in values.items():
        if mask == (1 << limits.total) - 1:
            raise BiosError(f'{key} must leave a unit on')
        stored[int(key.removeprefix(ENGINE))] = mask
    return [(limits.start + at, bytes([new])) for at, (old, new) in enumerate(zip(limits.code, limits.write(stored))) if old != new]


def append_legacy(data: bytes, schema: dict) -> dict:
    """Add the disabled units of an HD 5000 or 6000 card."""
    start, code = Image(data, strict=False).command(2)
    match = _SIMDS.search(code)
    if match and int.from_bytes(match['end'], 'little') in (match.end(), match.end('end')):
        common = dict(tab='Shader', function='Limits', radix=16, length=0, low_bit=0, ext_flags=0, supported=True,
                      unsupported_reason='', read_only=False, choices=[])
        total = int.from_bytes(match['all'], 'little').bit_count()
        for index, name in enumerate(name for name in ('mask0', 'mask1') if match[name]):
            schema['fields'].append(dict(common, path=[106, index, 0], name=f'Engine {index}', offset=start + match.start(name) - 2,
                                         kind='bits', bits=total, low_bit=16, high_bit=15 + total, description=DESCRIPTION,
                                         maximum=(1 << total) - 2))
        choices = [(match.end(), 'Only if the fuses turned off no unit'), (match.end('end'), 'Always')]
        schema['fields'].append(dict(
            common, path=[106, 2, 0], name='Disabled units and fuses', offset=start + match.start('end'), kind='u16', bits=16, high_bit=0,
            description='When the BIOS turns off the disabled units.', allowed_values=[value for value, _ in choices],
            choices=[dict(value=value, label=label) for value, label in choices]))
    return schema


class Units:
    """The shader units that a BIOS can disable. entries holds its fields with the source values."""

    def __init__(self, entries: Mapping[str, dict]) -> None:
        self.engines = {key: entry for key, entry in entries.items() if key.startswith(ENGINE)}
        self.total = next((entry['bits'] for entry in self.engines.values()), 0)
        self.fuses = entries.get(FUSES)
        # Only the HD 5000 and 6800 have 80 shaders in a unit. The HD 6900 has 12 units in each engine, and they have fewer.
        self.shaders = 80 if self.fuses and self.total < 12 else 64

    def edit(self, masks: Mapping[str, int], values: Mapping[str, int] | None = None) -> dict[str, int]:
        """Return the field values for the disabled units of each engine. values holds the current ones."""
        if not self.fuses:
            return dict(masks)
        if values and values[FUSES] != self._policy(values):  # The user chose it in Registers.
            return {**masks, FUSES: values[FUSES]}
        return {**masks, FUSES: self._policy(masks)}

    def _policy(self, masks: Mapping[str, int]) -> int:
        """Do not skip a newly disabled unit on a chip with fused-off units."""
        new = any(masks[key] & ~entry['value'] for key, entry in self.engines.items())
        return self.fuses['allowed_values'][1] if new else self.fuses['value']

    def count(self, masks: Mapping[str, int]) -> int:
        """Return the shaders that the BIOS leaves on."""
        return sum(self.total - mask.bit_count() for mask in masks.values()) * self.shaders
