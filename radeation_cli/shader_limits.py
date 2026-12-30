"""Experimental: remove the shader limits that ASIC_Init sets on some GCN cards.

Each limit is a constant in the code that writes GC_USER_SHADER_ARRAY_CONFIG. That register can only add restrictions
to those in the fuses of the GPU. docs/shader-limits.md lists the evidence.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import re

from .binary import Image
from .gcn_fields import Fields
from .memory_channels import _command

UNITS = 'shader/units_per_engine'
DOUBLE = 'shader/double_precision_rate'
ENGINES = 4  # Table 32 loops over four shader engines.
SHADERS_PER_UNIT = 64

# Table 32 of the R9 285. It reads the fused-off units of each shader engine and turns off more until PS[0][23:16] are
# left of PS[0][31:24].
_HARVEST = '0e88923ed77047fa342598fc65bc08622fa2d7425ee963039a8e9c9b2ac623f4'
# Table 35 of the R9 285 and R9 290X. It runs just before the limit and selects the register block of the registers below.
_SELECTS_BLOCK_0 = ('868b0179fa94b11813f2712ffd77d92f10a61a9b7678694cefddaa32e7ab072d',
                    '00676ed34295a1a1b3021e3275f598809d94b281f30704ae70a082e79917fb09')
# The start of ASIC_Init, from the parameter size in its header to a delay, which is editable. The limit follows at once.
_START = re.escape(bytes.fromhex('0008' '02010200' '5247' '5202' '02650207' '520d' '550002' '520d' '5223' '2c250201'
                                 '3d250206' '451700' '51')) + b'.'
# MOVE PS[2], imm32; CALL_TABLE 32
_HARVEST_CALL = re.compile(_START + rb'\x02\x05\x02\x00\x00([\x07\x08])\x08\x52\x20', re.DOTALL)
# If the fuses leave CC_GC_SHADER_ARRAY_CONFIG.DPFP_RATE at zero, set the one of the user register for all engines.
_DOUBLE = re.compile(_START + re.escape(bytes.fromhex(
    '4a256f2206' '493e00' '010500c2000000e0' '5c257022f9')) + rb'([\x00\x04])', re.DOTALL)


def append_fields(image: Image, fields: Fields) -> None:
    start, code = _command(image, 0)
    group = 'Shader limits (experimental)'
    if hashlib.sha256(_command(image, 35)[1]).hexdigest() not in _SELECTS_BLOCK_0:
        return
    match = _HARVEST_CALL.match(code, 4)
    if match and hashlib.sha256(_command(image, 32)[1]).hexdigest() == _HARVEST:
        field = fields.add(UNITS, group, 'Compute units per shader engine', start + match.start(1), 1,
                           description='The BIOS turns off working units above this number. The GPU has 8.')
        field['allowed_values'] = sorted({field['value'], 8})
    match = _DOUBLE.match(code, 4)
    if match:
        field = fields.add(DOUBLE, group, 'Double precision limit', start + match.start(1), 1, low=1, bits=2,
                           description='DPFP_RATE of GC_USER_SHADER_ARRAY_CONFIG, for GPUs whose fuses do not set it.')
        field['choices'] = [dict(value=0, label='None'), dict(value=2, label='1/8 rate')]
        field['allowed_values'] = sorted({0, field['value']})


@dataclass(frozen=True)
class Limit:
    key: str
    stock: int
    unlocked: int


def limits(entries: Mapping[str, dict]) -> list[Limit]:
    """Return the limits of a BIOS from its fields. entries must hold the source values."""
    return [Limit(key, entry['value'], entry['allowed_values'][-1] if key == UNITS else 0)
            for key in (UNITS, DOUBLE) if (entry := entries.get(key))]


def shaders(limit: int, total: int, fused: int) -> int:
    """Return the shaders of a GPU with the same number of fused-off units in each engine."""
    return ENGINES * min(limit, total - fused) * SHADERS_PER_UNIT
