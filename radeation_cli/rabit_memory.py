"""Memory controls recovered from RaBiT 2.2.1's register getters and setters."""
from .binary import BiosError, Image
from .memory_timing_names import timing_name

# 0x408250/0x408580, selected by ASIC classes 5 to 7. Labels are the
# native slider labels, retained as evidence, not authoritative hardware units.
COMBIOS_TIMINGS = (
    ('twl', 'Write latency', 0x158, 16, 4, ('0', '0.5', '1.0', '1.5', '2.0', '2.5', '3.0', '3.5', '4.0', '4.5', '5.0', '5.5', '6.0', '6.5', '7.0', '7.5')),
    ('tcl', 'CAS latency', 0x158, 20, 3, ('Res', '1', '2', '3', '4', '5', '6', '7')),
    ('trcdr', 'RAS to CAS read', 0x144, 0, 3, ('3', '4', '5', '6', '7', '8', '9', '10')),
    ('trcdw', 'RAS to CAS write', 0x144, 4, 3, ('1', '2', '3', '4', '5', '6', '7', '8')),
    ('trp', 'Row precharge time', 0x144, 8, 3, ('3', '4', '5', '6', '7', '8', '9', '10')),
    ('tras', 'RAS latency', 0x144, 11, 4, ('6', '7', '8', '9', '10', '11', '12', '13', '14', '15', '16', '17', '18', '19', '20', '21')),
    ('trrd', 'Row activate to row active command time', 0x144, 15, 3, ('1', '2', '3', '4', '5', '6', '7', '8')),
    ('tr2w', 'Read to write turnaround time', 0x144, 18, 2, ('CL + 1', 'CL + 2', 'CL + 3', 'CL + 4')),
    ('twr', 'Write recovery time', 0x144, 20, 3, ('1', '2', '3', '4', '5', '6', '7', '8')),
    ('trr', 'Refresh interval (tREFI)', 0x178, 0, 8, ()),
    ('trfc', 'Refresh row cycle time', 0x178, 12, 4, ('13', '14', '15', '16', '17', '18', '19', '20', '21', '22', '23', '24', '25', '26', '27', '28')),
    ('trbs', 'Shift of RBS signal for read data', 0x17c, 0, 3, ('CL + 1', 'CL + 1.5', 'CL + 2', 'CL + 2.5', 'CL + 3', 'CL + 3.5', 'CL + 4', 'CL + 4.5')),
)

# Linux r100.c reads these fields to estimate memory latency.
R200_TIMINGS = (
    ('tcl', 0x158, 20, 3, 'value'), ('trcd', 0x144, 0, 3, '(value + 1)'),
    ('trp', 0x144, 8, 3, '(value + 1)'), ('tras', 0x144, 12, 4, '(value + 4)'),
)
# r100.c names this layout for RV100 only. Both Radeon 7200 (R100) ROMs hold plausible SDRAM timings
# in it, and impossible ones in the R200 layout.
R100_TIMINGS = (
    ('tcl', 0x158, 20, 3, 'value'), ('trp', 0x144, 0, 2, '(value + 1)'),
    ('trcd', 0x144, 2, 2, '(value + 1)'), ('tras', 0x144, 4, 3, '(value + 1)'),
)
R100_DEVICES = {0x5144, 0x5145, 0x5146, 0x5147, 0x5159, 0x515a}  # R100 and RV100
R200_DEVICES = {0x4242, 0x5148, 0x514c, 0x514d, 0x5157, 0x5158, 0x4966, 0x4967,  # R200, RV200 and RV250
                0x5960, 0x5961, 0x5962, 0x5964, 0x5965}  # RV280

ATOM_TIMINGS = (
    ('tcl', 'CAS latency', 0x62, 24, 5, 2),
    ('trcdr', 'RAS to CAS read', 0x61, 10, 5, 1),
    ('trcdw', 'RAS to CAS write', 0x61, 0, 5, 1),
    ('trp', 'Row precharge time', 0x63, 16, 4, 1),
    ('trrd', 'Row activate to row active command time', 0x61, 20, 4, 1),
    ('tr2w', 'Read to write turnaround time', 0x62, 4, 5, 1),
    ('trfc', 'Refresh row cycle time', 0x63, 20, 7, 0),
)

# DynamicMemorySettings 2.1. The prefix reads the memory type and PLL
# feedback before selecting one of four frequency ranges.
_ATOM_PROFILE_PREFIX = bytes.fromhex(
    '370200032800f1fe3701000300400400370200090d40e01f1b0d4005'
    '3e250001445a003e250040445a003e25000244c5013e25008044c501'
    '3e250006444c033e2500904487043e25000f44b4053e2500f044b405'
    '3e0d406e004775003e0d40890047c9003e0d409d00471d01437101')


def _atom_memory(data, add, table) -> dict:
    image = Image(data)
    commands = {t['index']: t for t in image.tables if t['kind'] == 'command'}
    dynamic = commands.get(63)
    if dynamic and (dynamic['format'], dynamic['revision'], dynamic['size']) == (2, 1, 1493):
        base = dynamic['offset']
        raw = data[base:base + dynamic['size']]
        starts = (117, 201, 285, 369)
        valid = raw[6:117] == _ATOM_PROFILE_PREFIX
        for start in starts:
            valid &= (raw[start:start + 4] == bytes.fromhex('010513fe')
                      and raw[start + 8:start + 12] == bytes.fromhex('010514fe')
                      and raw[start + 16:start + 20] == bytes.fromhex('012515fe')
                      and raw[start + 21:start + 25] == bytes.fromhex('010561fe')
                      and raw[start + 29:start + 33] == bytes.fromhex('010562fe')
                      and raw[start + 37:start + 41] == bytes.fromhex('010563fe')
                      and raw[start + 81:start + 84] == bytes.fromhex('43b705'))
        if valid:
            table('DynamicMemorySettings', base, dynamic['size'], format=2, revision=1)
            for profile, start in enumerate(starts):
                offsets = {0x61: base + start + 25, 0x62: base + start + 33,
                           0x63: base + start + 41}
                for key, name, register, low, bits, bias in ATOM_TIMINGS:
                    cycles = f'(value + {bias})' if bias else 'value'
                    mapping = f'time_seconds = {cycles} / MCLK_Hz. Conversion unverified.'
                    add(f'memory.profiles.{profile}.timings.{key}',
                        f'Memory timings profile {profile}', timing_name(key),
                        offsets[register], 4, low=low, bits=bits,
                        unit='register encoding',
                        description=mapping)
    init = commands.get(5)
    if init and (init['format'], init['revision']) == (1, 1):
        base, length = init['offset'], init['size']
        raw = data[base:base + length]
        # MemoryControllerInit writes these full MC values before selecting
        # the dynamic profile. Its refresh slider has no native save effect.
        if length >= 33 and raw[25:29] == bytes.fromhex('01050afe'):
            refresh = add('memory.timings.trr', 'Memory timings', 'Initial memory refresh rate',
                base + 29, 4, bits=8, editable=False, unit='register encoding',
                reason='RaBiT changes this slider in memory but does not save it',
                description='Initial refresh setting; operating interval is unknown.')
            gfx = commands.get(61)
            gfx_body = bytes.fromhex(
                '370200560000032000f1fe210d0034005600003701000308000000090d00e01f1b0d0005'
                '2d0d000100210a40000305000004000037020003200108fe092501073e250100446700'
                '150500013e250101446700150500013e250102446700150500010302014027020100'
                '3305400100000001220afe4001620afe405b')
            # The calculation also depends on the PLL arithmetic and its
            # reference-clock divisor, not only on Gfx_Init's register reads.
            pll = commands.get(60)
            pll_command = bytes.fromhex(
                'b70001010408080500ffffff00030100003d25010244260002e5010221050002000000'
                '43310002e5010221050002000000030200403d25010244460021050003000000434d00'
                '210500040000002705408c0a00004c2540014962003305400100000002a201402d0540'
                '010000002105408c0a00003d250102448c002705400300000027054002000000439a00'
                '27054004000000270540020000003d02004048b2005600400331400133054002000000'
                '436200020200405b')
            if (pll and data[pll['offset']:pll['offset'] + pll['size']] == pll_command
                    and gfx and (gfx['format'], gfx['revision'], gfx['size']) == (1, 1, 129)
                    and data[gfx['offset'] + 6:gfx['offset'] + gfx['size']] == gfx_body
                    and length >= 530
                    and raw[522:526] == bytes.fromhex('0105f1fe')
                    and raw[9:13] == bytes.fromhex('010508fe')):
                firmware = image.table('data', 4)['offset']
                clock = int.from_bytes(data[firmware + 8:firmware + 12], 'little')
                feedback = ((clock * 8 // 2700) & ~1) - 1
                multiplier = raw[526]
                divider = min(raw[13] & 7, 3)
                refresh['name'] = 'Memory refresh rate'
                refresh['value'] = (multiplier * 52 * (feedback + 1) // (1024 << divider) - 1) & 255
                refresh['description'] = 'Initial memory refresh setting.'
        if length >= 17 and raw[9:13] == bytes.fromhex('010508fe'):
            offset = base + 13
            value = int.from_bytes(data[offset:offset + 4], 'little')
            bus = 32 << ((value >> 24) & 3) << ((value >> 23) & 1)
            field = add('memory.bus_width', 'Memory configuration', 'Memory bus width',
                        offset, 4, editable=False, unit='bits')
            field['value'] = bus
        if length >= 539 and raw[533:537] == bytes.fromhex('018d3e00'):
            field = add('memory.size_mb', 'Memory configuration', 'Memory size',
                        base + 537, 2, low=4, bits=12, unit='MiB')
            field['allowed_values'] = [32, 64, 128, 256, 512, 1024]
            field['choices'] = [dict(value=v, label=str(v)) for v in field['allowed_values']]
    cursor = 0x94
    for _ in range(2):
        end = data.find(b'\0', cursor, min(cursor + 80, len(data)))
        if end < 0:
            return {}
        cursor = end + 1
    if data[cursor:cursor + 4] in (b'DDR2', b'DDR3', b'DDRX'):
        field = add('memory.type', 'Memory configuration', 'Memory type',
                    cursor, 4, editable=False)
        field['choices'] = [dict(value=field['value'], label=data[cursor:cursor + 4].decode('ascii'))]
    return {}


def _combios_registers(data, header, table):
    registers = {}
    size = len(data)
    for relative, name in ((0x0c, 'ASIC_Init'), (0x4e, 'Memory_Init')):
        if relative + 2 > data[header + 6]:
            continue
        start = int.from_bytes(data[header + relative:header + relative + 2], 'little')
        if not start:
            continue
        position = start
        indirect = None
        while True:
            if position + 2 > size:
                raise BiosError('COMBIOS memory initialization script is unterminated')
            operation = int.from_bytes(data[position:position + 2], 'little')
            if not operation:
                position += 2
                break
            width = 4 if operation & 0x8000 else 10 if operation & 0x4000 else 6
            if position + width > size:
                raise BiosError('COMBIOS memory initialization operand exceeds the PCI image')
            if not operation & 0x8000:
                register = operation & 0x1ff
                offset = position + (6 if operation & 0x4000 else 2)
                registers[register] = (offset, 4)
                if register == 0x1f8:
                    indirect = int.from_bytes(data[offset:offset + 4], 'little')
                elif register == 0x1fc and indirect is not None:
                    registers[0x40000000 | (indirect & 0xff)] = (offset, 4)
            position += width
        table(name, start, position - start)
    return registers


def _timings(data, registers, definitions, add, device_id) -> None:
    # Native class 5 also includes RV350 Mobility (0x4e50), so use PCI identity.
    r300 = device_id & 0xfff8 in (0x4140, 0x4148, 0x4e40, 0x4e48)
    cycles = {
        'twl': '(value / 2)', 'tcl': 'value',
        'trcdr': '(value + 1)' if r300 else '(value + 3)',
        'trcdw': '(value + 1)',
        'trp': '(value + 1)' if r300 else '(value + 3)',
        'tras': '(value + 4)' if r300 else '(value + 6)',
        'trrd': '(value + 1)', 'tr2w': '(CL + value + 1)',
        'twr': '(value + bias)', 'trfc': '(value + 13)',
        'trbs': '(CL + 1 + value / 2)',
    }
    for key, name, register, low, bits, _labels in definitions:
        operand = registers.get(register)
        if operand is None:
            continue
        offset, width = operand
        # Native omits a timing whose discovered register is zero.
        if not int.from_bytes(data[offset:offset + width], 'little'):
            continue
        if key == 'trr':
            mapping = (
                'time_seconds = 64 * (value + bias) / MCLK_Hz.'
                ' Bias is 0 or 1; unknown. Interval between refresh commands.')
        else:
            mapping = f'time_seconds = {cycles[key]} / MCLK_Hz.'
            if key in ('twl', 'trcdw', 'trrd', 'tr2w', 'trfc'):
                mapping += ' Conversion unverified.'
            if key == 'twr':
                mapping += ' Bias is 0 or 1; unknown.'
            if key == 'tcl':
                mapping += ' Value 0 is reserved.'
            if key in ('tr2w', 'trbs'):
                mapping += ' CL is CAS latency in cycles.'
        field = add('memory.timings.' + key, 'Memory timings',
                    name if key == 'trr' else timing_name(key),
                    offset, width, low=low, bits=bits, unit='register encoding',
                    description=mapping)
        if key == 'trbs' and 0x40000024 in registers:
            alias, width = registers[0x40000024]
            field['aliases'] = [dict(offset=alias, size=width, low=16, bits=3)]
        if register == 0x158 and key == 'tcl':
            field['aliases'] = [dict(offset=offset, size=width, low=4, bits=3)]


def _early_timings(data, registers, add, device_id) -> None:
    definitions = (R100_TIMINGS if device_id in R100_DEVICES else
                   R200_TIMINGS if device_id in R200_DEVICES else ())
    for key, register, low, bits, cycles in definitions:
        if register in registers:
            offset, width = registers[register]
            field = add('memory.timings.' + key, 'Memory timings', timing_name(key), offset, width,
                        low=low, bits=bits, unit='register encoding',
                        description=f'time_seconds = {cycles} / MCLK_Hz. Conversion unverified.')
            if key == 'tcl':
                field['aliases'] = [dict(offset=offset, size=width, low=4, bits=3)]


def parse_timings(data, *, header, device_class, device_id, add, table):
    """Add the timings of a COMBIOS initialization script and return its register operands."""
    registers = _combios_registers(data, header, table)
    if device_class in (5, 6, 7):
        _timings(data, registers, COMBIOS_TIMINGS, add, device_id)
    else:
        _early_timings(data, registers, add, device_id)
    return registers


def parse_memory(data, *, atom, header, device_class, device_id, add, table):
    if atom:
        return _atom_memory(data, add, table) if device_class == 10 else {}
    registers = parse_timings(data, header=header, device_class=device_class,
                              device_id=device_id, add=add, table=table)
    dram_info = int.from_bytes(data[header + 0x14:header + 0x16], 'little')
    if dram_info:
        table('Memory_Info', dram_info, 12)
        signature = data[dram_info + 8:dram_info + 12]
        types = {b'SGS1': 'SGRAM', b'SGS2': 'SGRAM', b'SDS1': 'SDRAM',
                 b'SDS2': 'SDRAM', b'ELP1': 'ELPIDA', b'DDR2': 'DDR2',
                 b'DDR3': 'DDR3', b'DDRX': 'DDR3'}
        field = add('memory.type', 'Memory configuration', 'Memory type',
                    dram_info + 8, 4, editable=False)
        field['choices'] = [dict(value=field['value'], label=types.get(signature, 'DDR'))]
    if device_class in (5, 6) and 0x140 in registers:
        offset, width = registers[0x140]
        raw = int.from_bytes(data[offset:offset + width], 'little')
        bus = 64 << (raw & 3) if raw & 3 < 3 else 32
        field = add('memory.bus_width', 'Memory configuration', 'Memory bus width',
                    offset, width, editable=False, unit='bits')
        field['value'] = bus
    config = int.from_bytes(data[header + 0x48:header + 0x4a], 'little') if data[header + 6] >= 0x4a else 0
    if config:
        table('Memory_Config', config, 2)
    dram = int.from_bytes(data[header + 0x5e:header + 0x60], 'little') if data[header + 6] >= 0x60 else 0
    if dram:
        if dram + 22 > len(data):
            raise BiosError('COMBIOS DRAM metadata exceeds the PCI image')
        operand = registers.get(0x140)
        raw = int.from_bytes(data[operand[0]:operand[0] + operand[1]], 'little') if operand else None
        for relative, size_relative in ((16, 20), (14, 18), (10, 14)):
            value = int.from_bytes(data[dram + relative:dram + relative + 4], 'little')
            memory_size = int.from_bytes(data[dram + size_relative:dram + size_relative + 2], 'little')
            if raw is not None and (value ^ raw) & 0xfffffff7 == 0 and memory_size <= 256:
                table('DRAM_Info', dram, max(relative + 4, size_relative + 2))
                field = add('memory.size_mb', 'Memory configuration', 'Memory size',
                            dram + size_relative, 2, unit='MiB')
                field['choices'] = [dict(value=v, label=str(v)) for v in (32, 64, 128, 256)]
                field['allowed_values'] = [32, 64, 128, 256]
                if config:
                    field['aliases'] = [dict(offset=config, size=1, low=0, bits=8, divisor=2)]
                return registers
    if config and device_class is not None and device_class >= 3:
        field = add('memory.size_mb', 'Memory configuration', 'Memory size',
                    config, 1, unit='MiB')
        field['value'] *= 2
        field['divisor'] = 2
        field['allowed_values'] = [32, 64, 128, 256]
        field['choices'] = [dict(value=v, label=str(v)) for v in field['allowed_values']]
    return registers
