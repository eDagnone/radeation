"""Decode immediate register operands in ATOM initialization commands.

Operand widths and opcode numbering follow AMD's atom command interpreter in
Linux amdgpu/atom.c. This reader never executes bytecode or accesses hardware.
Only proven immediate MMIO or audited indirect SMC assignments receive editable
register bitfields.
"""
from collections.abc import Iterator

from .binary import BiosError, Image
from .gcn_fields import Fields


# Linux v6.12 smu_7_0_1, smu_7_1_1 and smu_7_1_3 register headers.
_SMC_CLOCK_DEVICES = {0x6658, 0x67b0, 0x6938, 0x6939, 0x67df}
_CLOCK_MEANING = {
    'XTALIN_DIVIDE': 'Divide the crystal input by two when set.',
    'BCLK_AS_XCLK': 'Select BCLK as the XCLK source when set.',
    'ENABLE_XCLK': 'Enable XCLK when set.',
    'FORCE_BIF_REFCLK_EN': 'Force the BIF reference clock enable when set.',
    'MUX_TCLK_TO_XCLK': 'Control the TCLK-to-XCLK multiplexer.',
}
_CLOCK = {
    0xc05001a0: ('CG_CLKPIN_CNTL', [('XTALIN_DIVIDE', 1, 1), ('BCLK_AS_XCLK', 2, 1)]),
    0xc05001a4: ('CG_CLKPIN_CNTL_2', [('ENABLE_XCLK', 0, 1),
        ('FORCE_BIF_REFCLK_EN', 3, 1), ('MUX_TCLK_TO_XCLK', 8, 1),
        ('XO_IN_OSCIN_EN', 14, 1), ('XO_IN_ICORE_CLK_OE', 15, 1),
        ('XO_IN_CML_RXEN', 16, 1), ('XO_IN_BIDIR_CML_OE', 17, 1),
        ('XO_IN2_OSCIN_EN', 18, 1), ('XO_IN2_ICORE_CLK_OE', 19, 1),
        ('XO_IN2_CML_RXEN', 20, 1), ('XO_IN2_BIDIR_CML_OE', 21, 1),
        ('CML_CTRL', 22, 2)]),
}


def _smc_io(image: Image) -> bool:
    table = next((t for t in image.tables if t['kind'] == 'data' and t['index'] == 23), None)
    if table is None:
        return False
    raw = image.span(table['offset'], table['size'])
    lengths = (1, 2, 3, 3, 3, 3, 4, 4, 4, 3)
    methods, cursor = {}, 4
    while cursor < len(raw) and raw[cursor] == 1:
        if cursor + 2 > len(raw):
            return False
        method = raw[cursor + 1]
        cursor += 2
        start = cursor
        while cursor < len(raw) and raw[cursor] != 9:
            opcode = raw[cursor]
            if opcode >= len(lengths) or opcode == 1 or cursor + lengths[opcode] > len(raw):
                return False
            cursor += lengths[opcode]
        if cursor + 3 > len(raw) or method in methods:
            return False
        methods[method] = raw[start:cursor + 3]
        cursor += 3
    return (methods.get(5) == bytes.fromhex('02820006100000038200028300096000') and
            methods.get(0x85) == bytes.fromhex('0282000610000003820008200000038300097600'))


_ALIGN_SIZE = (4, 2, 2, 2, 1, 1, 1, 1)
_ALIGN_LOW = (0, 0, 8, 16, 0, 8, 16, 24)
_DST_ALIGN = ((0, 0, 0, 0), (1, 2, 3, 0), (1, 2, 3, 0), (1, 2, 3, 0),
              (4, 5, 6, 7), (4, 5, 6, 7), (4, 5, 6, 7), (4, 5, 6, 7))
_FAN = {
    0x1d5: ('CG_FDO_CTRL0', [('FDO_STATIC_DUTY', 0, 8), ('FAN_SPINUP_DUTY', 8, 8),
             ('FDO_PWM_MANUAL', 16, 1), ('FDO_PWM_HYSTER', 17, 6),
             ('FDO_PWM_RAMP_EN', 23, 1), ('FDO_PWM_RAMP', 24, 8)]),
    0x1d6: ('CG_FDO_CTRL1', [('FMAX_DUTY100', 0, 8), ('FMIN_DUTY', 8, 8), ('M', 16, 8)]),
    0x1d7: ('CG_FDO_CTRL2', [('TMIN', 0, 8), ('FAN_SPINUP_TIME', 8, 3),
             ('FDO_PWM_MODE', 11, 3), ('TMIN_HYSTER', 14, 3)]),
    0x1dc: ('CG_TACH_CTRL', [('EDGE_PER_REV', 0, 3), ('TARGET_PERIOD', 3, 29)]),
}


def _operands(image: Image, table: dict) -> Iterator[dict[str, int | None]]:
    """Walk an instruction prefix, stopping at control flow or unknown opcodes."""
    start, end = table['offset'], table['offset'] + table['size']
    cursor, port, register_base = start + 6, 0, 0
    selector = None

    def read(size: int) -> tuple[int, int]:
        nonlocal cursor
        if cursor + size > end:
            raise BiosError('ATOM command operand exceeds its containing table')
        offset = cursor
        value = int.from_bytes(image.span(cursor, size), 'little')
        cursor += size
        return offset, value

    while cursor < end:
        instruction, opcode = read(1)
        if opcode == 91:
            return
        if opcode in (55, 56, 57):
            _, port = read(2 if opcode == 55 else 1)
            port = port if opcode == 55 else -1
            if port not in (0, 5):
                selector = None
            continue
        if opcode == 58:
            _, register_base = read(2)
            continue
        if opcode in (80, 81, 98, 102):
            read(1)
            continue
        if opcode in (90, 99):
            continue
        if 1 <= opcode <= 54:
            destination = (opcode - 1) % 6
        elif 60 <= opcode <= 65:
            destination = opcode - 60
        elif 74 <= opcode <= 79:
            destination = opcode - 74
        elif 84 <= opcode <= 89:
            destination = opcode - 84
        elif 92 <= opcode <= 97:
            destination = opcode - 92
        elif 103 <= opcode <= 120:
            destination = (opcode - 103) % 6
        else:
            # Calls, jumps and switches may change the register or port context.
            # A byte pattern in the rest of the table is not an instruction proof.
            yield dict(unparsed=instruction, end=end)
            return
        _, attr = read(1)
        _, register = read(2 if destination == 0 else 1)
        if destination == 0 and port == 0 and register + register_base == 0x82:
            selector = None
        alignment = (attr >> 3) & 7
        if 84 <= opcode <= 89:
            continue
        if 19 <= opcode <= 30:
            read(1)
            continue
        if 92 <= opcode <= 97:
            read(_ALIGN_SIZE[alignment])
        source = attr & 7
        width = (2 if source in (0, 4) else _ALIGN_SIZE[alignment] if source == 5 else 1)
        offset, value = read(width)
        if destination == 0 and port == 0 and register + register_base == 0x82:
            selector = value if opcode == 1 and source == 5 and width == 4 and not (attr >> 6) else None
        if opcode == 1 and source == 5 and port in (0, 5):
            destination_alignment = _DST_ALIGN[alignment][attr >> 6]
            yield dict(offset=offset, size=width, register=register + register_base,
                       register_low=_ALIGN_LOW[destination_alignment],
                       instruction=instruction, port=port,
                       smc_address=((selector & 0xffff0000) | ((register + register_base) & 0xffff))
                       if port == 5 and selector is not None else None)


def parse(image: Image, fields: Fields) -> None:
    smc_io = (image.u16(image.pcir + 4) == 0x1002 and
              image.u16(image.pcir + 6) in _SMC_CLOCK_DEVICES and _smc_io(image))
    for table in image.tables:
        if table['kind'] != 'command' or table['index'] not in (57, 71):
            continue
        if table['size'] < 6:
            raise BiosError('ATOM command table lacks its attribute header')
        index = table['index']
        expected = (1, 2) if index == 57 else (1, 1)
        if (table['format'], table['revision']) != expected:
            if table['size'] == 6:
                continue
            fields.add(f'commands/{index}/unparsed', 'Initialization commands',
                       'Unparsed command bytecode', table['offset'] + 6, table['size'] - 6,
                       kind='bytes', editable=False, reason='Unknown command table revision')
            continue
        for operand in _operands(image, table):
            if 'unparsed' in operand:
                fields.add(f'commands/{index}/unparsed', 'Initialization commands',
                           'Unparsed command bytecode', operand['unparsed'],
                           operand['end'] - operand['unparsed'], kind='bytes', editable=False,
                           reason='Control flow or opcode requires execution context; bytes are preserved')
                continue
            register, width = operand['register'], operand['size']
            if operand['port'] == 0 and index == 57 and register in _FAN and width == 4 and not operand['register_low']:
                name, children = _FAN[register]
                prefix = f'commands/{index}/registers/{register:x}/{operand["instruction"] - table["offset"]}'
                fields.add(prefix, 'Fan initialization registers', name,
                           operand['offset'], width,
                           description=f'Immediate MMIO {name} initialization value at register index {register:#x}. Named subfields are encoded register controls.')
                for child, low, bits in children:
                    fields.add(prefix + '/' + child, 'Fan initialization registers', child,
                               operand['offset'], width, low=low, bits=bits,
                               description=f'{name}.{child}: encoded register bits {low + bits - 1}:{low} in the fan initialization operand.')
            elif operand['port'] == 0 and index == 71 and register == 0x198 and operand['register_low'] == 0:
                fields.add(f'commands/{index}/clock_source/{operand["instruction"] - table["offset"]}',
                           'Clock source', 'CG_CLKPIN_CNTL_OSC_EN', operand['offset'],
                           width, low=0, bits=1,
                           description='Oscillator enable bit in the immediate CG_CLKPIN_CNTL initialization operand at MMIO register index 0x198. Other bits in the encoded byte are preserved.')
            elif index == 71 and smc_io and operand['smc_address'] in _CLOCK:
                address = operand['smc_address']
                name, children = _CLOCK[address]
                prefix = f'commands/{index}/smc/{address:x}/{operand["instruction"] - table["offset"]}'
                fields.add(prefix + '/raw', 'Clock initialization registers', name,
                           operand['offset'], width, editable=False,
                           description=f'Immediate initialization operand for SMC {name} ({address:#x}), accessed through audited ATOM IIO5/85. Only the encoded destination bit slice is replaced; other register bits are preserved.',
                           reason='Raw alias; edit the named bitfields')
                for child, low, bits in children:
                    encoded_low = low - operand['register_low']
                    if encoded_low < 0 or encoded_low + bits > width * 8:
                        continue
                    fields.add(prefix + '/' + child, 'Clock initialization registers', child,
                               operand['offset'], width, low=encoded_low, bits=bits,
                               unit='register encoding',
                               description=(_CLOCK_MEANING.get(child, f'{name}.{child} control encoding.') +
                                            f' Encoded bits {low + bits - 1}:{low} of SMC {address:#x}, written during ASIC initialization; this is not a clock frequency.'))
