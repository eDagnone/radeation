"""Lift COMBIOS scripts into ordered register effects and editable literals."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
import hashlib

from . import combios_power
from .binary import BiosError
from .combios import NATIVE_CODE, Instruction, Script, discover, native_interpreters
from .combios_controls import clock_bytes

PLL_NAMES = {
    0x01: 'CLK_PIN_CNTL', 0x02: 'PPLL_CNTL', 0x03: 'PPLL_REF_DIV',
    0x04: 'PPLL_DIV_0', 0x05: 'PPLL_DIV_1', 0x06: 'PPLL_DIV_2', 0x07: 'PPLL_DIV_3',
    0x08: 'VCLK_ECP_CNTL', 0x0a: 'M_SPLL_REF_FB_DIV', 0x0b: 'AGP_PLL_CNTL', 0x0c: 'SPLL_CNTL',
    0x0d: 'SCLK_CNTL', 0x0e: 'MPLL_CNTL', 0x10: 'MCLK_DYN_CNTL',
    0x12: 'MCLK_CNTL', 0x14: 'CLK_PWRMGT_CNTL', 0x15: 'PLL_PWRMGT_CNTL',
    0x1e: 'SCLK_CNTL2', 0x1f: 'MCLK_MISC', 0x21: 'TV_PLL_CNTL',
    0x2a: 'P2PLL_CNTL', 0x2b: 'P2PLL_REF_DIV', 0x2d: 'PIXCLKS_CNTL', 0x35: 'SCLK_MORE_CNTL',
}
MMIO_NAMES = {
    0x08: 'CLOCK_CNTL_INDEX', 0x0c: 'CLOCK_CNTL_DATA',
    0x50: 'CRTC_GEN_CNTL', 0x54: 'CRTC_EXT_CNTL', 0x58: 'DAC_CNTL', 0x7c: 'DAC_CNTL2',
    0x60: 'GPIO_VGA_DDC', 0x64: 'GPIO_DVI_DDC', 0x68: 'GPIO_MONID', 0x6c: 'GPIO_CRT2_DDC',
    0xf0: 'RBBM_SOFT_RESET', 0xf8: 'CONFIG_MEMSIZE', 0x120: 'TEST_DEBUG_CNTL', 0x130: 'HOST_PATH_CNTL',
    0x140: 'MEM_CNTL', 0x144: 'MEM_TIMING_CNTL', 0x148: 'MEM_ADDR_CONFIG',
    0x14c: 'MEM_INTF_CNTL', 0x150: 'MEM_STR_CNTL', 0x154: 'MEM_INIT_LAT_TIMER',
    0x158: 'MEM_SDRAM_MODE_REG', 0x170: 'AGP_BASE', 0x174: 'AGP_CNTL',
    0x178: 'MEM_REFRESH_CNTL', 0x17c: 'MC_READ_CNTL_AB', 0x180: 'MC_INIT_MISC_LAT_TIMER',
    0x198: 'GPIOPAD_MASK', 0x19c: 'GPIOPAD_A', 0x1a0: 'GPIOPAD_EN', 0x1a4: 'GPIOPAD_Y',
    0x1a8: 'MDGPIO_MASK', 0x1ac: 'MDGPIO_A', 0x1b0: 'MDGPIO_EN', 0x1c0: 'SEPROM_CNTL1', 0x1d0: 'AIC_CNTL',
    0x1f8: 'MC_IND_INDEX', 0x1fc: 'MC_IND_DATA', 0x23c: 'DISPLAY_BASE_ADDR', 0x27c: 'CRTC_MORE_CNTL',
    0x280: 'DAC_EXT_CNTL', 0x284: 'FP_GEN_CNTL', 0x288: 'FP2_GEN_CNTL',
    0x28c: 'FP_HORZ_STRETCH', 0x290: 'FP_VERT_STRETCH', 0x2a4: 'TMDS_TRANSMITTER_CNTL', 0x2a8: 'TMDS_PLL_CNTL',
    0x2d0: 'LVDS_GEN_CNTL', 0x2d4: 'LVDS_PLL_CNTL', 0x2f0: 'GRPH_BUFFER_CNTL', 0x3f0: 'GRPH2_BUFFER_CNTL',
    0x420: 'OV0_SCALE_CNTL', 0x4dc: 'OV0_FLAG_CNTL', 0x800: 'TV_MASTER_CNTL', 0x888: 'TV_PRE_DAC_MUX_CNTL',
    0x88c: 'TV_DAC_CNTL', 0x910: 'FCP_CNTL', 0xd00: 'DISP_MISC_CNTL', 0xd04: 'DAC_MACRO_CNTL',
    0xd14: 'DISP_HW_DEBUG', 0xd64: 'DISP_OUTPUT_CNTL',
}
# Data registers of the indirect banks: bank, index register, index mask and write enable bit.
BANKS = {
    0x0c: ('pll', 0x08, 0x3f, 1 << 7),
    0x1fc: ('mc', 0x1f8, 0x3f, 1 << 8),
}
# Linux v6.12 radeon_reg.h, with R300 names where older Radeon names alias.
PARAMETERS = (
    ('pll', 0x0d, 'dynamic_stop_latency', 'SCLK dynamic stop latency encoding', 3, 12),
    *(('pll', 0x0d, 'force_' + key, 'Force SCLK on for ' + label, bit, 1)
      for bit, key, label in (
          (15, 'disp2', 'display 2'), (16, 'cp', 'command processor'),
          (17, 'hdp', 'host data path'), (18, 'disp1', 'display 1'),
          (19, 'top', 'TOP'), (20, 'e2', 'E2'), (21, 'vap', 'VAP'),
          (22, 'idct', 'IDCT'), (23, 'vip', 'VIP'), (24, 're', 'raster engine'),
          (25, 'sr', 'SR'), (26, 'px', 'PX'), (27, 'tx', 'texture unit'),
          (28, 'us', 'US'), (29, 'tv', 'TV'), (30, 'su', 'SU'), (31, 'ov0', 'overlay'))),
    *(('pll', 0x12, 'force_' + key, 'Force memory clock on for ' + key.upper(), bit, 1)
      for bit, key in ((16, 'mclka'), (17, 'mclkb'), (18, 'yclka'), (19, 'yclkb'), (20, 'mc'))),
    ('pll', 0x1f, 'mc_stop_latency', 'MC MCLK maximum dynamic stop latency', 12, 1),
    ('pll', 0x1f, 'io_stop_latency', 'I/O MCLK maximum dynamic stop latency', 13, 1),
    ('pll', 0x1f, 'mc_dynamic_enable', 'MC MCLK dynamic clock enable', 14, 1),
    ('pll', 0x1f, 'io_dynamic_enable', 'I/O MCLK dynamic clock enable', 15, 1),
    ('pll', 0x35, 'maximum_stop_latency', 'SCLK_MORE maximum dynamic stop latency encoding', 0, 3),
    ('pll', 0x35, 'force_on', 'SCLK_MORE force-on encoding', 8, 3),
    ('mmio', 0x180, 'display0_read_latency', 'Display 0 initial memory read latency encoding', 8, 4),
    ('mmio', 0x180, 'display1_read_latency', 'Display 1 initial memory read latency encoding', 12, 4),
)


def register_name(space: str, address: int) -> str:
    names = PLL_NAMES if space == 'pll' else MMIO_NAMES if space in ('mmio', 'io') else {}
    return f'{space}[{names.get(address, f"0x{address:04x}")}]'


def _statement(instruction: Instruction, target: str, profile: str | None) -> str:
    i = instruction
    if i.operation == 'write':
        return f'{target} = 0x{i.value:08x};'
    if i.operation == 'mask':
        return f'{target} = ({target} & 0x{i.and_mask:08x}) | 0x{i.value:08x};'
    if i.operation == 'delay_ticks':
        return f'{"pit_delay" if profile else "delay"}(0x{i.value:04x});'
    if i.operation == 'special_mmio':
        return f'opaque_mmio_special(0x{i.opcode:04x}, 0x{i.value:04x});'
    if i.operation == 'special_pll':
        statements = {
            1: 'short_delay();', 2: 'long_delay();',
            3: 'while (pll[CLK_PWRMGT_CNTL] & 0x00010000) {}',
            4: 'while (!(pll[CLK_PWRMGT_CNTL] & 0x00080000)) {}',
        }
        if profile:
            statements.update({
                1: 'pit_delay(0x0168);',
                2: 'repeat(5) { pit_delay(0x0952); }',
                5: ('if (pll[CLK_PWRMGT_CNTL] & 0x01000000) { '
                    'pll[MCLK_CNTL] = (pll[MCLK_CNTL] & 0xffff0000) | 0x1111; '
                    'repeat(10) { pit_delay(0x0952); } '
                    'pll[CLK_PWRMGT_CNTL] &= 0xfeffffff; '
                    'repeat(10) { pit_delay(0x0952); } }'),
            })
        return statements.get(i.address, f'opaque_pll_special(0x{i.opcode:02x});')
    if i.operation == 'ram_reset':
        return (f'{target} = ({target} & 0xffff0000) | 0x{i.value:04x}; '
                f'{target} = ({target} & 0x6fffffff) | 0x{i.opcode << 24:08x};')
    if i.operation == 'ram_wait':
        return 'wait_memory_powerup(); /* mask and timeout depend on interpreter */'
    return 'return;'


def lift_script(script: Script, profile: str | None = 'R300') -> dict:
    """Propagate known bits within one stream; never assume inter-table order."""
    states = {}
    selected = {}
    statements = []
    unknowns = []
    for i in script.instructions:
        space, address = i.space, i.address
        if i.operation in ('write', 'mask') and space in ('mmio', 'io') and address in BANKS and address in selected:
            space, address = BANKS[address][0], selected[address]
        target = register_name(space, address) if space else ''
        statements.append(dict(offset=i.offset, text=_statement(i, target, profile)))
        if i.operation in ('write', 'mask'):
            if i.space in ('mmio', 'io'):
                other = 'io' if i.space == 'mmio' else 'mmio'
                states = {key: value for key, value in states.items() if key[0] != other}
                for data, (bank, index, _, _) in BANKS.items():
                    if i.address == index:
                        selected.pop(data, None)
                        states.pop((i.space, data), None)
                    elif i.address == data and space == i.space:  # The selected register is unknown.
                        states = {key: value for key, value in states.items() if key[0] != bank}
                if i.space == 'io' and i.address < 8:  # MM_INDEX and MM_DATA can write any register.
                    selected.clear()
                    states = {key: value for key, value in states.items() if key[0] == 'io'}
            key = (space, address)
            previous = states.get(key, dict(known_mask=0, value=0, source_offsets=[]))
            mask = 0 if i.operation == 'write' else i.and_mask
            known = ((previous['known_mask'] & mask) | (~mask & 0xffffffff) | i.value)
            value = ((previous['value'] & mask) | i.value) & known
            states[key] = dict(known_mask=known, value=value,
                               source_offsets=previous['source_offsets'] + [i.offset])
            for data, (_, index, mask, enable) in BANKS.items():
                if i.space in ('mmio', 'io') and i.address == index and known & mask == mask and value & enable:
                    selected[data] = value & mask
        elif i.operation == 'ram_reset':
            states.pop(('mmio', 0x158), None)
        elif i.operation == 'special_pll' and i.address == 5:
            states.pop(('pll', 0x12), None)
            states.pop(('pll', 0x14), None)
        elif i.operation == 'special_mmio' or (i.operation == 'special_pll' and i.address not in (1, 2, 3, 4)):
            states.clear()
            selected.clear()
            unknowns.append(f'Opaque side effects at {i.offset:#x}; prior register state discarded')
    return dict(name=script.name, kind=script.kind, offset=script.offset,
                end=script.end, terminated=script.terminated, diagnostic=script.diagnostic,
                statements=statements, unknowns=unknowns,
                registers=[dict(space=space, address=address, name=register_name(space, address), **state)
                           for (space, address), state in sorted(states.items())])


def _has_known_effects(script: Script) -> bool:
    return script.terminated and not any(
        i.operation == 'special_mmio' or
        (i.operation == 'special_pll' and i.address not in (1, 2, 3, 4))
        for i in script.instructions)


def recover_parameters(scripts: Iterable[Script]) -> list[dict]:
    """Find a single literal defining every bit at the end of its own stream."""
    parameters = []
    for script in scripts:
        if not _has_known_effects(script):
            continue
        for space, address, key, label, low, bits in PARAMETERS:
            if space == 'mmio' and any(i.space == 'io' for i in script.instructions):
                continue
            mask = ((1 << bits) - 1) << low
            for i in reversed(script.instructions):
                if (i.space, i.address) != (space, address) or i.operation not in ('write', 'mask'):
                    continue
                if i.operation == 'mask' and i.and_mask & mask == mask and i.value & mask == 0:
                    continue
                if i.operation == 'mask' and i.and_mask & mask:
                    break
                storage_low = low - i.shift
                if storage_low < 0 or storage_low + bits > i.operand_size * 8:
                    break
                parameters.append(dict(path=f'combios.{script.name}.{address:04x}.{key}',
                    name=label, group=f'COMBIOS {script.name}', offset=i.operand_offset,
                    size=i.operand_size, low=storage_low, bits=bits,
                    value=(i.value & mask) >> low, instruction_offset=i.offset,
                    register=register_name(space, address), register_low=low,
                    source='Linux v6.12 radeon_reg.h; native R300/RV370 stream interpreters'))
                break
    return parameters


def _occupied_bits(fields: Iterable[dict], scripts: Sequence[Script]) -> set[int]:
    """Return the ROM bits that fields store, omitting any outside the scripts."""
    start = min((script.offset for script in scripts), default=0)
    end = max((script.end for script in scripts), default=0)
    occupied = set()
    for field in fields:
        for target in (field, *field.get('aliases', []),
                       *(dict(offset=item['offset'], size=16) for item in field.get('glyph_aliases', []))):
            if target['offset'] < end and target['offset'] + target['size'] > start:
                low = target['offset'] * 8 + target.get('low', 0)
                occupied.update(range(low, low + target.get('bits', target['size'] * 8)))
    return occupied


def recover_operands(scripts: Iterable[Script], occupied_fields: Iterable[dict] = (), *,
                     protected_regions: Sequence[dict] = ()) -> list[dict]:
    """Partition PLL stream storage into source-mapped, independent rows."""
    scripts = [script for script in scripts
               if script.name in ('pll_init', 'dyn_clk_1') and _has_known_effects(script)]
    occupied = _occupied_bits(occupied_fields, scripts)
    rows = []
    for script in scripts:
        for i in script.instructions:
            named_mask = 0
            preserve_mask = 0
            for space, address, _, _, low, bits in PARAMETERS:
                if (space, address) == (i.space, i.address):
                    mask = ((1 << bits) - 1) << low
                    named_mask |= mask
                    if i.operation == 'mask' and i.and_mask & mask == mask:
                        preserve_mask |= mask
            operands = [('opcode', i.offset, 1, 0,
                         'Instruction opcode and register selector determine script structure.')]
            if i.operation == 'mask':
                operands.extend((
                    ('selector', i.offset + 1, 1, 0,
                     'Byte selector determines which register byte the masked write changes.'),
                    ('and_mask', i.offset + 2, 1, i.shift, None),
                    ('or_literal', i.operand_offset, 1, i.shift, None)))
            elif i.operation == 'write':
                operands.append(('write_literal', i.operand_offset, i.operand_size, 0, None))
            for kind, offset, size, shift, reason in operands:
                labels = []
                for bit in range(size * 8):
                    if offset * 8 + bit in occupied:
                        labels.append('occupied')
                        continue
                    register_bit = shift + bit
                    blocked = reason
                    if kind in ('and_mask', 'or_literal', 'write_literal'):
                        if i.address == 0x0a and register_bit < 8:
                            blocked = 'PLL reference divider must remain 4 for the Boot clocks backend.'
                        elif i.address == 0x0a and register_bit < 24:
                            blocked = 'Stored feedback bytes are coupled to PLL metadata. Edit Boot clocks. The stored operand updates on save and reopen.'
                        elif i.address in (0x0d, 0x12) and register_bit < 3:
                            blocked = 'Clock source bits must remain compatible with the Boot clocks backend. Final source encoding is 2.'
                        elif kind == 'and_mask' and named_mask & (1 << register_bit):
                            blocked = 'AND mask bits control named parameter recovery and cannot be edited independently.'
                        elif kind == 'or_literal' and preserve_mask & (1 << register_bit):
                            blocked = 'OR bits in a preserved named parameter can change its source and cannot be edited independently.'
                        for region in protected_regions:
                            if region['offset'] <= offset + bit // 8 < region['offset'] + region['size']:
                                blocked = region.get('reason', 'Operand storage overlaps verified native interpreter code.')
                    labels.append(blocked)
                low = 0
                while low < len(labels):
                    high = low + 1
                    while high < len(labels) and labels[high] == labels[low]:
                        high += 1
                    blocked = labels[low]
                    if blocked != 'occupied':
                        relative = i.offset - script.offset
                        rows.append(dict(
                            path=f'combios.operands.{script.name}.{relative:04x}.{kind}.{low}',
                            group=f'COMBIOS {script.name} operands',
                            name=f'+{relative:#06x} {register_name(i.space, i.address) if i.space else i.operation} {kind.replace("_", " ")} [{high - 1}:{low}]',
                            offset=offset, size=size, low=low, bits=high - low,
                            editable=blocked is None, reason=blocked,
                            script=script.name, instruction_offset=i.offset,
                            instruction_relative_offset=relative, operand_kind=kind,
                            register_low=shift + low))
                        occupied.update(range(offset * 8 + low, offset * 8 + high))
                    low = high
    return rows


def _recover(data: bytes | bytearray, scripts: Sequence[Script], routines: Sequence[dict],
             fields: Iterable[dict], clock: Iterable[int] = ()) -> tuple[list[dict], list[dict]]:
    parameters = recover_parameters(scripts)
    protected = [NATIVE_CODE, *routines,
                 *(dict(offset=at, size=1, reason='Boot clocks uses these bits to calculate the memory PLL.')
                   for at in clock)]
    header = int.from_bytes(data[0x48:0x4a], 'little')
    integrity = int.from_bytes(data[header + 14:header + 16], 'little')
    if integrity:
        protected.append(dict(offset=integrity, size=64,
                              reason='Operand storage overlaps generated ROM integrity data.'))
    return parameters, recover_operands(scripts, (*fields, *parameters), protected_regions=protected)


def decompile(data: bytes | bytearray) -> dict:
    data = bytes(data)
    scripts, diagnostics = discover(data)
    from .rabit import _parse
    try:
        layout, fields, _ = _parse(data)
    except BiosError as error:
        layout, fields = {}, []
        diagnostics.append(str(error))
    controls = [field for field in fields if field['path'].startswith(('display.', 'radedit.', 'features.fan.'))
                or field['path'] in ('features.crt_enabled', 'boot.sclk', 'boot.mclk')]
    profile, routines = native_interpreters(data) or (None, [])
    if profile is None:
        diagnostics.append('Unrecognized native interpreter; its delays and special operations are not established, and only bounded editor controls are editable')
    parameters, operands = ([], []) if diagnostics else _recover(
        data, scripts, routines, fields, clock_bytes(layout.get('radedit')))
    for row in operands:
        raw = int.from_bytes(data[row['offset']:row['offset'] + row['size']], 'little')
        row['value'] = (raw >> row['low']) & ((1 << row['bits']) - 1)
    lifted = [lift_script(script, profile) for script in scripts]
    power = combios_power.discover(data)
    power['gpio_outputs'] = combios_power.gpio_outputs(scripts, power['states'])
    return dict(format='atombios-combios-decompilation-v1',
                source_sha256=hashlib.sha256(data).hexdigest(),
                native_profile=profile,
                scope='Per-stream register effects. Table execution order, x86 callers and hardware outcomes are not inferred.',
                semantics=('Native R300/RV370 interpreter profile; delay operands are PIT counts, not microseconds.'
                           if profile else 'Native interpreter semantics are unverified.'),
                scripts=lifted, power=power,
                parameters=parameters, operands=operands, controls=controls, diagnostics=diagnostics)


def add_fields(data: bytes | bytearray, existing_fields: Sequence[dict],
               add: Callable[..., dict], *, device_class: int | None,
               controls: dict | None = None) -> None:
    """Add script fields."""
    # R300 register names also require the native-profile check.
    if device_class not in (5, 6, 7):
        return
    interpreters = native_interpreters(data)
    if interpreters is None:
        return
    try:
        scripts, diagnostics = discover(data)
    except BiosError:
        return
    if diagnostics:
        return
    parameters, operands = _recover(data, scripts, interpreters[1], existing_fields, clock_bytes(controls))
    occupied = _occupied_bits(existing_fields, scripts)
    for parameter in parameters:
        start = parameter['offset'] * 8 + parameter['low']
        locations = set(range(start, start + parameter['bits']))
        if locations & occupied:
            continue
        occupied.update(locations)
        field = add(parameter['path'], parameter['group'], parameter['name'],
                    parameter['offset'], parameter['size'], low=parameter['low'], bits=parameter['bits'],
                    unit='register encoding', description=parameter['name'] + '.')
        if parameter['bits'] == 1:
            field['choices'] = [dict(value=0, label='Disabled'), dict(value=1, label='Enabled')]
    for row in operands:
        field = add(row['path'], row['group'], row['name'], row['offset'], row['size'],
                    low=row['low'], bits=row['bits'], editable=row['editable'],
                    reason=row['reason'], unit='raw script encoding',
                    description='Raw instruction encoding for PLL routine control.')
        field.update({key: row[key] for key in ('script', 'instruction_offset',
                      'instruction_relative_offset', 'operand_kind', 'register_low')})


def format_disassembly(result: dict) -> str:
    lines = [result['semantics']]
    for script in result['scripts']:
        lines.append(f"\n{script['name']} ({script['kind']}) @ {script['offset']:#06x}")
        for item in script['instructions']:
            operands = ' '.join(f'{key}={item[key]:#x}' for key in ('address', 'value', 'and_mask')
                                if item[key] is not None)
            lines.append(f"  {item['offset']:04x}  {item['raw']:<20}  {item['operation']} {item['space']} {operands}")
        if script['diagnostic']:
            lines.append('  INCOMPLETE: ' + script['diagnostic'])
    lines.extend(result['diagnostics'])
    return '\n'.join(lines)


def format_decompilation(result: dict) -> str:
    lines = [result['scope'], result['semantics']]
    for script in result['scripts']:
        lines.append(f"\nvoid {script['name']}() {{")
        for item in script['statements']:
            lines.append(f"  /* ROM {item['offset']:#06x} */ {item['text']}")
        lines.append('}')
        if script['diagnostic']:
            lines.append('INCOMPLETE: ' + script['diagnostic'])
        lines.extend(script['unknowns'])
    lines.extend(combios_power.format_power(result['power']))
    lines.append('\nRecovered editor controls (hardware effects unverified):')
    for field in result.get('controls', []):
        value = field['value'] if field['kind'] != 'bytes' else f"{field['size']} bytes"
        lines.append(f"  {field['path']} = {value} (ROM {field['offset']:#x})")
    lines.append('\nRecovered literal parameters:')
    for parameter in result['parameters']:
        lines.append(f"  {parameter['path']} = {parameter['value']} (ROM {parameter['offset']:#x}, bits {parameter['low']}+{parameter['bits']})")
    lines.extend(result['diagnostics'])
    return '\n'.join(lines)
