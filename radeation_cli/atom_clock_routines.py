from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from functools import lru_cache
from .atom_disasm import disassemble_table

from .atom_capabilities import require
from .atom_descriptors import DescriptorReport, RawRange
from .atom_ir import Expr, constant, variable
from .setting_expr import choose, evaluate, low, op, render, rom_word, variables

MASK = 0xffffffff


@dataclass(frozen=True)
class ClockRead:
    table: int
    table_offset: int
    address: int
    expression: Expr
    source: RawRange
    domain: str = 'MMIO'


@dataclass(frozen=True)
class ClockRow:
    source: RawRange
    condition: Expr
    divisor: Expr
    fields: tuple[RawRange, ...]


@dataclass(frozen=True)
class RoutineReturn:
    table: int
    source: RawRange
    expression: Expr
    reads: tuple[ClockRead, ...]
    rows: tuple[ClockRow, ...]
    context_effects: tuple[tuple[str, Expr], ...]
    requirements: tuple[str, ...]
    return_source: RawRange
    writes: tuple = ()


@dataclass(frozen=True)
class ClockEffect:
    table: int
    table_offset: int
    domain: str
    address: int
    expression: Expr
    source: RawRange
    callsite_path: tuple[RawRange, ...] = ()
    value: int | None = None
    known_mask: int = 0
    known_value: int = 0
    dependencies: tuple[str, ...] = ()
    unknown_mask: int = MASK
    name: str | None = None
    fields: tuple = ()
    data_source: RawRange | None = None
    read_inputs: tuple = ()
    field_known_bits: tuple = ()


@dataclass(frozen=True)
class Mode3Effects:
    source: RawRange
    condition_source: RawRange
    condition: Expr
    reads: tuple[ClockRead, ...]
    writes: tuple[ClockEffect, ...]
    context_effects: tuple[tuple[str, Expr], ...]
    indirect_methods: tuple[RawRange, ...]
    requirements: tuple[str, ...]


def source_range(source: RawRange, offset: int, size: int) -> RawRange:
    raw = bytes.fromhex(source.raw)
    if len(raw) != source.size or sha256(raw).hexdigest() != source.sha256:
        raise ValueError('clock source bytes/hash do not match')
    if offset < 0 or offset + size > len(raw):
        raise ValueError('clock field exceeds bounded source')
    raw = raw[offset:offset + size]
    return RawRange(source.rom_offset + offset, size, raw.hex(), sha256(raw).hexdigest())


@lru_cache(maxsize=128)
def instruction_ranges(source: RawRange) -> dict[int, RawRange]:
    source_range(source, 0, source.size)
    decoded = disassemble_table(bytes.fromhex(source.raw))
    if decoded['errors']:
        raise ValueError('clock instruction decoding failed')
    return {item['offset']: source_range(source, item['offset'], item['size'])
            for item in decoded['instructions']}


def instruction_source(source: RawRange, offset: int) -> RawRange:
    try:
        return instruction_ranges(source)[offset]
    except KeyError:
        raise ValueError('clock source does not name an instruction boundary') from None


def command(report: DescriptorReport, table: int, capability: str) -> RawRange:
    require(report, capability)
    return next(c.command for c in report.consumers if c.table == table)


def read_input(scope: str, table: int, site: int, address: int, source: RawRange) -> ClockRead:
    return ClockRead(table, site, address, variable(f'{scope}.t{table}+{site:#x}.MMIO[{address:#x}]'),
                     instruction_source(source, site))


def return_rows(source: RawRange) -> tuple[tuple[RawRange, tuple[RawRange, ...]], ...]:
    """Decode and validate the one bounded PROCESS_DS row payload."""
    framing = bytes.fromhex(source_range(source, 0x80, 3).raw)
    if framing != b'\x7a\x28\x00' or source.size < 0xab or source.rom_offset + 0xab > 0x10000:
        raise ValueError('table48 embedded rows are absent or wrap their u16 data pointer')
    rows, previous = [], -1
    for offset in range(0x83, 0xab, 8):
        row = source_range(source, offset, 8)
        fields = tuple(source_range(row, n, 2) for n in range(0, 8, 2))
        limit = int.from_bytes(bytes.fromhex(fields[1].raw), 'little')
        if limit <= previous or limit > 255:
            raise ValueError('table48 lookup thresholds are not ordered u8 bounds')
        rows.append((row, fields))
        previous = limit
    return tuple(rows)


def routine_return(report: DescriptorReport, *, scope: str = 'table48', reg_block: int = 0) -> RoutineReturn:
    """Table48 PS0 and shared context. No output parameter is an input."""
    source = command(report, 48, 'table48-return')
    variant = require(report, 'table48-return').variant
    reads, rows = [], []
    def read(site: int, address: int) -> Expr:
        item = read_input(scope, 48, site, reg_block + address, source)
        reads.append(item)
        return item.expression
    if variant == 'tahiti':
        initial = op('*', op('>>', low(read(9, 0x182), 0x3ffffff), 4), 2700)
        test = low(op('>>', read(0x27, 0x180), 16), 0x7f0)
        divisor = op('>>', low(op('>>', read(0x33, 0x180), 16), 0x7f0), 4)
        divided = choose(op('==', test, 0), initial, op('/', initial, divisor))
        expression = op('>>', divided, 10)
        context = (('io_mode', constant(0)), ('fb_base', op('>>', low(reads[0].expression, 0x3ffffff), 4)),
                   ('quotient', expression), ('remainder', choose(op('==', test, 0), constant(0), op('%', initial, divisor))),
                   ('equal', op('==', test, 0)), ('above', variable(f'{scope}.entry.above')))
        return RoutineReturn(48, source, expression, tuple(reads), (), context,
            ('sufficient parameter storage', 'reg_block addresses direct MMIO',
             't48+0x33 read is conditional on nonzero t48+0x27 test'), source_range(source, 0x49, 4))
    first = read(0x11, 0x83)
    selector = low(op('>>', read(0x3e, 0x83), 8), 255)
    initial = op('/', op('*', op('>>', low(first, 0x3ffffff), 4), 2700), 1024)
    divisor = variable(f'{scope}.unsupported-row-divisor')
    pointer = variable(f'{scope}.unsupported-row-pointer')
    previous = -1
    for row, fields in return_rows(source):
        base, limit, start, slope = map(rom_word, fields)
        limit_value = int.from_bytes(bytes.fromhex(fields[1].raw), 'little')
        condition = op('==', op('>', selector, limit), 0)
        if previous >= 0:
            condition = op('&', op('>', selector, previous), condition)
        row_divisor = low(op('+', low(op('*', low(op('-', selector, start), 0xffff), slope), 0xffff), base), 0xffff)
        rows.append(ClockRow(row, condition, row_divisor, fields))
        previous = limit_value
    for row in reversed(rows):
        divisor = choose(row.condition, row.divisor, divisor)
        pointer = choose(row.condition, constant(row.source.rom_offset), pointer)
    numerator = op('*', initial, 100)
    expression = op('/', numerator, divisor)
    # A completed bounded row scan has selector <= limit, so above is false.
    limit = variable(f'{scope}.unsupported-row-limit')
    for row in reversed(rows):
        limit = choose(row.condition, rom_word(row.fields[1]), limit)
    context = (('io_mode', constant(0)), ('fb_base', divisor), ('data_block', pointer),
               ('quotient', expression), ('remainder', op('%', numerator, divisor)),
               ('equal', op('==', selector, limit)), ('above', constant(0)))
    return RoutineReturn(48, source, expression, tuple(reads), tuple(rows), context,
        ('sufficient parameter storage', 'reg_block addresses direct MMIO',
         f'selector <= {previous}; larger selectors escape bounded PROCESS_DS rows'), source_range(source, 0x7b, 4),
        tuple(ClockEffect(48, site, 'MMIO', reg_block + 0x82, constant(value), source_range(source, site, 8))
              for site, value in ((9, 0xc0500148), (0x33, 0xc05000b4))))


def indirect_methods(source: RawRange) -> tuple[RawRange, RawRange]:
    """Decode method boundaries, then require the audited index/data port shape."""
    raw = bytes.fromhex(source_range(source, 0, source.size).raw)
    lengths = (1, 2, 3, 3, 3, 3, 4, 4, 4, 3)
    methods, offset = {}, 4
    while offset < len(raw) and raw[offset] == 1:
        if offset + 2 > len(raw):
            raise ValueError('truncated IIO method header')
        start, method = offset, raw[offset + 1]
        offset += 2
        records = []
        while offset < len(raw) and raw[offset] != 9:
            opcode = raw[offset]
            if opcode >= len(lengths) or opcode in (1, 9):
                raise ValueError('unsupported IIO opcode')
            size = lengths[opcode]
            if offset + size > len(raw):
                raise ValueError('truncated IIO instruction')
            records.append(tuple(raw[offset:offset + size]))
            offset += size
        if offset + 3 > len(raw):
            raise ValueError('unterminated IIO method')
        offset += 3
        if method in methods:
            raise ValueError('duplicate IIO method')
        methods[method] = (tuple(records), source_range(source, start, offset - start))
    read = ((4, 32, 0), (6, 32, 0, 0), (3, 0x91, 0xa), (2, 0x92, 0xa))
    write = ((4, 32, 0), (6, 32, 0, 0), (3, 0x91, 0xa), (8, 32, 0, 0), (3, 0x92, 0xa))
    if methods.get(2, (None,))[0] != read or methods.get(0x82, (None,))[0] != write:
        raise ValueError('IIO2/82 index/data method shape is unsupported')
    return methods[2][1], methods[0x82][1]


def mode3_effects(report: DescriptorReport, *, scope: str = 'table63', reg_block: int = 0,
                  profile: dict | None = None, bindings: Mapping[str, int] | None = None) -> Mode3Effects:
    """Ordered physical effects, including table59 reached at the source callsite."""
    from .atom_settings import _profile_identity, RegisterField
    _profile_identity(report, profile)
    source = command(report, 63, 'table63-mode3')
    callee = command(report, 59, 'table59')
    methods = indirect_methods(report.indirect_source)
    delta = -0x3f if require(report, 'table63-mode3').variant == 'tonga' else 0
    reads, writes = [], []
    def read(table: int, site: int, address: int, src: RawRange) -> Expr:
        item = read_input(scope, table, site, address, src)
        reads.append(item)
        return item.expression
    test = low(read(63, 0x136 + delta, reg_block + 0xaec, source), 0x2000)
    condition = op('>', test, 0)
    remainder = choose(condition, constant(0x20002008), constant(0x40000))
    quotient = choose(condition, constant(0x1010101), constant(0x3030303))
    def effect(table: int, site: int, address: int, expression: Expr, src: RawRange,
               path: tuple[RawRange, ...] = ()) -> None:
        definition = (profile or {}).get('registers', {}).get('MMIO', {}).get(str(address), {})
        known, value = evaluate(expression, bindings)
        fields, covered, field_bits = [], 0, []
        for item in definition.get('fields', []):
            mask, shift = item['mask'], item['shift']
            if not 0 <= mask <= MASK or not 0 <= shift < 32:
                raise ValueError('invalid register definition mask/shift')
            covered |= mask
            field_bits.append(dict(name=item['name'], mask=mask, known_mask=known & mask, known_value=value & mask))
            if known & mask == mask:
                fields.append(RegisterField(item['name'], mask, shift, (value & mask) >> shift))
        writes.append(ClockEffect(table, site, 'MMIO', address, expression, instruction_source(src, site), path,
            value if known == MASK else None, known, value, variables(expression), MASK & ~covered, definition.get('name'),
            tuple(fields), field_known_bits=tuple(field_bits)))
    for site, address, shift, mask, byte in ((0x15d, 0xa27, 0, 0xf7, 0),
            (0x163, 0xa2f, 24, 0xdf, 8), (0x169, 0xa30, 24, 0xdf, 8),
            (0x16f, 0xa57, 16, 0xf3, 16), (0x175, 0xa4b, 0, 0xdf, 24), (0x17b, 0xa51, 0, 0xdf, 24)):
        site += delta
        address += reg_block
        expression = op('|', low(read(63, site, address, source), MASK ^ ((255 ^ mask) << shift)),
                        op('<<', low(op('>>', remainder, byte), 255), shift))
        effect(63, site, address, expression, source)
    for site, index in zip(range(0x184, 0x1b2 + 1, 9), (0xcc, 0xdc, 0xcd, 0xdd, 0xce, 0xde)):
        site += delta
        index += reg_block
        effect(63, site, 0xa91, constant(index), source)
        data = read(63, site, 0xa92, source)
        effect(63, site, 0xa91, constant(index), source)
        effect(63, site, 0xa92, op('|', low(data, 0xf8f8f8f8), quotient), source)
    callsite = source_range(source, 0x1bd + delta, 2)
    for site, mask, value in ((6, 0xf3, 4), (12, 0x33, 0x40), (18, 0x3f, 0)):
        address = reg_block + 0xa57
        expression = op('|', low(read(59, site, address, callee), 0xffffff00 | mask), constant(value))
        effect(59, site, address, expression, callee, (callsite,))
    return Mode3Effects(source, source_range(source, 0x136 + delta, 5), condition,
        tuple(reads), tuple(writes), (('io_mode', constant(0)), ('quotient', quotient),
        ('remainder', remainder), ('equal', op('==', test, 0)), ('above', variable(f'{scope}.entry.above'))),
        methods, ('mode byte3 = 3', 'sufficient parameter storage', 'all writes are physical MMIO; fields unknown unless profile supplied'))


def bind_reads(summary: RoutineReturn | Mode3Effects,
               observations: Iterable[tuple[int, int, int, int]]) -> dict[str, int]:
    """Bind only raw read evidence with exact table/site/address identity."""
    bindings = {}
    expected = {(r.table, r.table_offset, r.address): r for r in summary.reads}
    for table, site, address, value in observations:
        key = table, site, address
        if key not in expected:
            continue
        name = expected[key].expression.value
        if name in bindings:
            raise ValueError('duplicate volatile clock read evidence')
        if not isinstance(value, int) or not 0 <= value <= MASK:
            raise ValueError('clock read evidence must be u32')
        bindings[name] = value
    return bindings


def render_routine(summary: RoutineReturn) -> str:
    lines = [f' * source-linked table48 return PS0 = {render(summary.expression)}',
             f' * command ROM {summary.source.rom_offset:#x}; return ROM {summary.return_source.rom_offset:#x}']
    for row in summary.rows:
        lines.append(f' * row ROM {row.source.rom_offset:#x}+8 when {render(row.condition)}; divisor {render(row.divisor)}')
    for name, expression in summary.context_effects:
        lines.append(f' * context {name} = {render(expression)}')
    lines.extend(' * requirement: ' + item for item in summary.requirements)
    return '\n'.join(lines)
