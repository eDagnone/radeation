"""Bounded, conditional explanations of the semantic command-table IR.

This module never rewrites executable IR. PS facts assume enough caller storage;
all other entry context is inherited and hardware read values remain unknown.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace
from functools import lru_cache
import hashlib
from typing import Literal, NamedTuple, cast

from .atom_ir import Expr, Function, Operation, Program, Source, constant, variable
from .atom_values import BitValue
from .atom_rom_data import RomRead, merge_reads


MAX_EXPRESSION_NODES = 40
MAX_PROVENANCE = 24
MAX_PARAMETER_DWORDS = 256
_PARAMETERS = [f'PS[{i}]' for i in range(MAX_PARAMETER_DWORDS)]
_CONTEXT = dict(equal=1, above=1, quotient=32, remainder=32, data_block=16,
                shift=8, fb_base=32, io_attr=16, reg_block=16, io_mode=32)


def _integer(fact: _Fact | ValueFact) -> int | None:
    return fact.known_value if fact.known_mask == (1 << fact.bits) - 1 else None


@dataclass(frozen=True)
class ValueFact:
    bits: int = 32
    known_mask: int = 0
    known_value: int = 0
    expression: Expr | None = None
    provenance: tuple[Source, ...] = ()
    reason: str = ''
    rom_reads: tuple[RomRead, ...] = ()

    integer = property(_integer)


@dataclass(slots=True)
class _Fact:
    """A ValueFact under analysis. Facts are shared between states, so nothing may modify one."""
    bits: int = 32
    known_mask: int = 0
    known_value: int = 0
    expression: Expr | None = None
    provenance: int = 0  # One bit per program source, in _Sources order.
    reason: str = ''
    rom_reads: tuple[RomRead, ...] = ()

    integer = property(_integer)

    @classmethod
    def literal(cls, value: int, bits: int = 32, provenance: int = 0, rom_reads: tuple[RomRead, ...] = ()) -> _Fact:
        mask = (1 << bits) - 1
        value &= mask
        return cls(bits, mask, value, constant(value, bits), provenance, '', rom_reads)

    def with_reads(self, rom_reads: tuple[RomRead, ...]) -> _Fact:
        return self if rom_reads is self.rom_reads else replace(self, rom_reads=rom_reads)


def _merge_sources(a: int, b: int) -> int:
    merged = a | b
    if merged == a:
        return a
    for _ in range(merged.bit_count() - MAX_PROVENANCE):
        merged ^= 1 << merged.bit_length() - 1
    return merged


class _Sources:
    """Numbers the program's sources in (table_index, table_offset) order."""

    def __init__(self, functions: list[Function]) -> None:
        operations = [op.source for f in functions for block in f.blocks for op in block.operations]
        by_position = {(s.table_index, s.table_offset): s for s in operations}
        positions = {position: i for i, position in enumerate(sorted(by_position))}
        self.ordered = [by_position[position] for position in positions]
        self.bits = {id(s): 1 << positions[s.table_index, s.table_offset] for s in operations}


class _Pool:
    """Shares equal facts, reads and expressions within the analysis of one function.

    Results are kept by the ids of their operands, so repeated work is a dictionary lookup and unchanged facts keep
    their identity. Every keyed object stays referenced here, so an id cannot be reused.
    """

    def __init__(self, sources: _Sources) -> None:
        self.sources = sources
        self.results: dict[tuple[int, ...], tuple[_Fact, Expr, tuple[_Fact, ...]]] = {}
        self.sourced_facts: dict[tuple[int, int], tuple[_Fact, _Fact]] = {}
        self.joined: dict[tuple[int, int], tuple[_Fact, _Fact, _Fact]] = {}
        self.reads: dict[RomRead, tuple[RomRead]] = {}
        self.merged_reads: dict[tuple[int, int], tuple[tuple, tuple, tuple]] = {}
        self.nodes: dict[tuple, tuple[Expr, int]] = {}
        self.sizes: dict[int, int] = {}
        self.published: dict[int, tuple[ValueFact, _Fact]] = {}
        self.provenances: dict[int, tuple[Source, ...]] = {}

    def merge_reads(self, a: tuple[RomRead, ...], b: tuple[RomRead, ...]) -> tuple[RomRead, ...]:
        if a is b or not b:
            return a
        if not a:
            return b
        key = id(a), id(b)
        known = self.merged_reads.get(key)
        if known is None:
            result = merge_reads(a, b)
            self.merged_reads[key] = known = a if result == a else result, a, b
        return known[0]

    def expression(self, kind: str, value: str | int, args: tuple[_Fact, ...], bits: int) -> Expr | None:
        parts = tuple([a.expression for a in args])
        for part in parts:
            if part is None:
                return None
        key = (kind, value, bits, *map(id, parts))
        known = self.nodes.get(key)
        if known is None:
            # Facts hold only leaves and nodes made here.
            size = 1 + sum(self.sizes.get(id(part), 1) for part in parts)
            known = self.nodes[key] = Expr(kind, value, parts, bits), size
            self.sizes[id(known[0])] = size
        return known[0] if known[1] <= MAX_EXPRESSION_NODES else None

    def sourced(self, fact: _Fact, source: Source) -> _Fact:
        key = id(fact), id(source)
        known = self.sourced_facts.get(key)
        if known is None:
            provenance = _merge_sources(fact.provenance, self.sources.bits[id(source)])
            result = fact if provenance == fact.provenance else _Fact(
                fact.bits, fact.known_mask, fact.known_value, fact.expression, provenance, fact.reason, fact.rom_reads)
            self.sourced_facts[key] = known = result, fact
        return known[0]

    def join(self, a: _Fact, b: _Fact) -> _Fact:
        if a is b:
            return a
        key = id(a), id(b)
        known = self.joined.get(key)
        if known is None:
            mask = a.known_mask & b.known_mask & ~(a.known_value ^ b.known_value)
            expr = a.expression if a.expression == b.expression else None
            if mask == (1 << a.bits) - 1:
                expr = constant(a.known_value & mask, a.bits)
            result = _Fact(a.bits, mask, a.known_value & mask, expr, _merge_sources(a.provenance, b.provenance),
                           a.reason if a.reason == b.reason else 'control-flow join',
                           self.merge_reads(a.rom_reads, b.rom_reads))
            self.joined[key] = known = a if result == a else result, a, b
        return known[0]

    def publish(self, fact: _Fact) -> ValueFact:
        known = self.published.get(id(fact))
        if known is None:
            provenance = self.provenances.get(fact.provenance)
            if provenance is None:
                provenance = self.provenances[fact.provenance] = tuple(
                    [self.sources.ordered[i] for i in _set_bits(fact.provenance)])
            result = ValueFact(fact.bits, fact.known_mask, fact.known_value, fact.expression, provenance,
                               fact.reason, fact.rom_reads)
            self.published[id(fact)] = known = result, fact
        return known[0]


def _set_bits(value: int) -> Iterator[int]:
    while value:
        lowest = value & -value
        yield lowest.bit_length() - 1
        value ^= lowest


@dataclass(frozen=True)
class AccessFact:
    location: str
    may_read_input: bool
    must_read_input_on_return: bool
    may_write: bool
    must_write_on_return: bool
    output: ValueFact | None


@dataclass(frozen=True)
class ExpressionFact:
    source: Source
    operation_index: int
    role: str
    value: ValueFact
    claim: Literal['conditional-may'] = 'conditional-may'


@dataclass(frozen=True)
class RegisterFact:
    source: Source
    domain: str
    address: ValueFact
    value: ValueFact
    name: str | None = None
    fields: tuple[dict, ...] = ()
    definition_sources: tuple[tuple[str, str], ...] = ()
    claim: Literal['conditional-may-write'] = 'conditional-may-write'


@dataclass(frozen=True)
class CallsiteFact:
    source: Source
    callee: int
    parameter_shift_dwords: int
    inputs: tuple[tuple[str, ValueFact], ...]
    outputs: tuple[tuple[str, ValueFact], ...]
    complete: bool
    limitations: tuple[str, ...]
    claim: Literal['conditional-may-call'] = 'conditional-may-call'


@dataclass
class FunctionSummary:
    table_index: int
    name: str
    complete: bool
    has_analyzed_return: bool
    required_ps_dwords: int
    accesses: list[AccessFact]
    expressions: list[ExpressionFact]
    calls: list[CallsiteFact]
    registers: list[RegisterFact]
    limitations: list[str]
    entry_context: tuple[tuple[str, int], ...] = ()
    rom_reads: tuple[RomRead, ...] = ()
    assumptions: tuple[str, ...] = (
        'Conditional on caller PS_count >= required_ps_dwords and successful, defined execution.',
        'Must claims concern all analyzed returning paths; termination and hardware outcomes are not promised.',
        'Entry context is inherited; WS starts zero. Explanations never replace executable IR.',
    )


@dataclass
class Meaning:
    functions: list[FunctionSummary]
    schema: str = 'atombios-command-meaning-v1'
    kind: str = 'conditional-static-explanation'
    limits: dict[str, int] = field(default_factory=dict)
    source_sha256: str | None = None
    classified_spans: list[dict] = field(default_factory=list)
    settings: tuple = ()
    setting_uses: tuple[dict, ...] = ()
    settings_diagnostics: tuple[str, ...] = ()
    routine_returns: tuple = ()
    clock_mode3: tuple = ()
    ir_routine_summaries: tuple = ()

    def to_dict(self) -> dict:
        sources, reads = {}, {}

        def encode(value: object) -> object:
            if value is None or type(value) in (int, str, bool):
                return value
            if isinstance(value, RomRead):
                key = value.key
                reads[key] = {f.name: encode(getattr(value, f.name)) for f in fields(value)}
                return key
            if isinstance(value, Source):
                key = value.key
                if key not in sources:
                    sources[key] = asdict(value)
                return key
            if is_dataclass(value):
                result = {f.name: encode(getattr(value, f.name)) for f in fields(value)}
                if getattr(value, 'schema', None) == 'atombios-ir-routine-summary-v1':
                    result['complete'] = value.complete
                return result
            if isinstance(value, (tuple, list)):
                return [encode(v) for v in value]
            if isinstance(value, dict):
                return {k: encode(v) for k, v in value.items()}
            return value

        result = cast(dict, encode(self))
        result['sources'] = sources
        result['rom_reads'] = reads
        result['rom_read_reference_format'] = 'rom_reads entries in values and functions refer to keys in rom_reads.'
        result['source_reference_format'] = 'Source and provenance strings refer to keys in sources.'
        return result


@dataclass
class _State:
    values: dict[str, _Fact] = field(default_factory=dict)
    may_input: set[str] = field(default_factory=set)
    must_input: set[str] = field(default_factory=set)
    may_write: set[str] = field(default_factory=set)
    must_write: set[str] = field(default_factory=set)

    def copy(self) -> _State:
        return _State(dict(self.values), set(self.may_input), set(self.must_input),
                      set(self.may_write), set(self.must_write))

    def write(self, name: str, value: _Fact) -> None:
        self.values[name] = value
        if name.startswith(('PS[', 'ctx.')):
            self.may_write.add(name)
            self.must_write.add(name)

    def join(self, other: _State, pool: _Pool) -> _State:
        # Facts are immutable, so only names that hold different objects need a join.
        values = dict(self.values)
        for name, fact in other.values.items():
            mine = values.get(name)
            if mine is not fact:
                values[name] = pool.join(mine or _entry(name, fact.bits), fact)
        for name in self.values.keys() - other.values.keys():
            values[name] = pool.join(values[name], _entry(name, values[name].bits))
        return _State(values, self.may_input | other.may_input, self.must_input & other.must_input,
                      self.may_write | other.may_write, self.must_write & other.must_write)


@lru_cache(maxsize=1024)
def _unknown(reason: str, bits: int = 32) -> _Fact:
    return _Fact(bits, reason=reason)


@lru_cache(maxsize=4096)
def _constant(value: int, bits: int) -> _Fact:
    return _Fact.literal(value, bits)


@lru_cache(maxsize=4096)
def _known_bits(op: str, a_mask: int, a_value: int, b_mask: int, b_value: int) -> tuple[int, int]:
    """BitValue supplies the finite known-bit lattice, never its string expressions."""
    result = BitValue(a_mask, a_value).binary(op, BitValue(b_mask, b_value))
    return result.known_mask, result.known_value


@lru_cache(maxsize=1024)
def _entry(name: str, bits: int = 32) -> _Fact:
    return _Fact(bits, expression=variable('entry.' + name, bits))


_UNARY = {'~': lambda a: ~a, '!': lambda a: int(not a), '-': lambda a: -a}
_BINARY = {'+': lambda a, b: a + b, '-': lambda a, b: a - b, '*': lambda a, b: a * b,
           '&': lambda a, b: a & b, '|': lambda a, b: a | b, '^': lambda a, b: a ^ b,
           '<<': lambda a, b: a << b, '>>': lambda a, b: a >> b,
           '/': lambda a, b: a // b if b else None, '%': lambda a, b: a % b if b else None,
           '==': lambda a, b: int(a == b), '!=': lambda a, b: int(a != b),
           '>': lambda a, b: int(a > b), '<': lambda a, b: int(a < b),
           '>=': lambda a, b: int(a >= b), '<=': lambda a, b: int(a <= b),
           '||': lambda a, b: int(bool(a or b)), '&&': lambda a, b: int(bool(a and b))}


# These record ROM reads or limitations, so every evaluation must run.
_RECORDED = ('rom_read32le', 'rom_data_table_offset', 'ws_bit')


def _shared(name: str) -> bool:
    return name.startswith(('PS[', 'ctx.', 'selector['))


class _Register(NamedTuple):
    source: Source
    domain: str
    address: _Fact
    value: _Fact


class _Call(NamedTuple):
    source: Source
    callee: int
    shift: int
    inputs: dict[str, _Fact]
    outputs: dict[str, _Fact]
    limitations: set[str]


class _Analysis:
    def __init__(self, functions: list[Function], profile: dict | None, max_steps: int,
                 rom: bytes | None, source_sha256: str, pool: _Pool) -> None:
        self.pool = pool
        self.rom = rom
        self.source_sha256 = source_sha256
        self.containers = [span for f in functions for span in f.classified_spans]
        self.rom_reads: set[RomRead] = set()
        self.source: Source | None = None
        self.functions = {f.table['index']: f for f in functions}
        self.profile = profile or {}
        self.max_steps = max_steps
        self.steps = 0
        self.required = 0
        self.notes: set[str] = set()
        self.expressions: dict[tuple[int, int, str], tuple[Source, _Fact]] = {}
        self.calls: dict[int, _Call] = {}
        self.registers: dict[tuple[int, int], _Register] = {}
        self.root = -1
        self.read_scopes: list[set[str]] = []
        self.may_inputs: set[str] = set()
        self.may_outputs: set[str] = set()

    def read(self, state: _State, name: str, bits: int = 32) -> _Fact:
        if name.startswith(('PS[', 'ctx.')):
            if name not in state.must_write:
                self.may_inputs.add(name)
                state.may_input.add(name)
            if name not in state.may_write:
                state.must_input.add(name)
            for scope in self.read_scopes:
                scope.add(name)
        return state.values.get(name) or _entry(name, bits)

    def lose_shared(self, state: _State, reason: str) -> None:
        self.notes.add(reason)
        for name in list(state.values):
            if _shared(name):
                state.values[name] = _unknown(reason, state.values[name].bits)
        # Future reads of untouched PS/context are unknown too, never fresh inputs.
        state.values.update(dict.fromkeys(_PARAMETERS, _unknown(reason)))
        for name, bits in _CONTEXT.items():
            state.values['ctx.' + name] = _unknown(reason, bits)
        state.must_input.clear()
        state.must_write.clear()

    def lose_selectors(self, state: _State, reason: str) -> None:
        if self.profile.get('indirect_pairs'):  # Only these writes create selectors.
            for name in state.values:
                if name.startswith('selector['):
                    state.values[name] = _unknown(reason)

    def rom_value(self, address: int | None, size: int, purpose: str,
                  provenance: int = 0, rom_reads: tuple[RomRead, ...] = ()) -> _Fact:
        if address is None:
            return _Fact(size * 8, provenance=provenance, rom_reads=rom_reads,
                         reason='unresolved ROM address')
        if self.rom is None:
            return _Fact(size * 8, provenance=provenance, rom_reads=rom_reads,
                         reason='ROM bytes unavailable')
        if address < 0 or address + size > len(self.rom):
            return _Fact(size * 8, provenance=provenance, rom_reads=rom_reads,
                         reason='ROM read outside supplied image')
        raw = self.rom[address:address + size]
        assert self.source is not None
        references = tuple(sorted(span['id'] for span in self.containers
            if address < span['rom_offset'] + span['size'] and address + size > span['rom_offset']))
        read = RomRead(self.source, self.source_sha256, address, size, raw.hex(),
                       int.from_bytes(raw, 'little'), references, purpose)
        reads = self.pool.reads.setdefault(read, (read,))
        self.rom_reads.add(reads[0])
        return _Fact.literal(read.value, size * 8, provenance, self.pool.merge_reads(rom_reads, reads))

    def evaluate(self, e: Expr, state: _State, function: Function, base: int) -> _Fact:
        if e.kind == 'constant':
            return _constant(e.value, e.bits)
        if e.kind == 'variable':
            return self.read(state, str(e.value), e.bits)
        if e.kind == 'intrinsic' and e.value in ('ps_read', 'ws_read'):
            index_fact = self.evaluate(e.args[1], state, function, base)
            index = index_fact.integer
            if index is None or not 0 <= index < MAX_PARAMETER_DWORDS:
                self.lose_shared(state, 'unresolved memory index')
                return _Fact(e.bits, reason='unresolved memory index')
            if e.value == 'ps_read':
                index += base
                if index >= MAX_PARAMETER_DWORDS:
                    self.lose_shared(state, 'parameter analysis boundary')
                    return _Fact(e.bits, reason='parameter analysis boundary')
                self.required = max(self.required, index + 1)
                value = self.read(state, f'PS[{index}]')
                return value.with_reads(self.pool.merge_reads(value.rom_reads, index_fact.rom_reads))
            if index >= function.workspace_dwords:
                return _constant(0xcdcdcdcd, 32)
            value = state.values.get(f'WS[{index}]', _constant(0, 32))
            return value.with_reads(self.pool.merge_reads(value.rom_reads, index_fact.rom_reads))
        args = tuple([_constant(a.value, a.bits) if a.kind == 'constant' else self.evaluate(a, state, function, base)
                      for a in e.args])
        if e.kind == 'intrinsic':
            if e.value == 'reg_read' and args[0].integer != 0:
                self.lose_selectors(state, 'unresolved IIO read may change selector')
            elif e.value in _RECORDED:
                return self.apply(e, args)
        key = (id(e), *map(id, args))
        known = self.pool.results.get(key)
        if known is None:
            self.pool.results[key] = known = self.apply(e, args), e, args
        return known[0]

    def apply(self, e: Expr, args: tuple[_Fact, ...]) -> _Fact:
        """Combine argument facts. Only the _RECORDED intrinsics have effects besides the result."""
        provenance, reads = args[0].provenance if args else 0, args[0].rom_reads if args else ()
        for value in args[1:]:
            provenance = _merge_sources(provenance, value.provenance)
            reads = self.pool.merge_reads(reads, value.rom_reads)
        ints = [v.integer for v in args]
        mask = (1 << e.bits) - 1
        result = None
        if e.kind == 'select':
            if ints[0] is not None:
                value = args[1 if ints[0] else 2]
            else:
                value = self.pool.join(args[1], args[2])
            return value.with_reads(self.pool.merge_reads(value.rom_reads, args[0].rom_reads))
        if e.kind == 'unary' and ints[0] is not None:
            operator = _UNARY.get(str(e.value))
            result = operator(ints[0]) if operator else None
        elif e.kind == 'binary' and all(i is not None for i in ints):
            a, b = ints
            if e.value in ('<<', '>>') and b >= e.bits:
                return _Fact(e.bits, provenance=provenance, rom_reads=reads, reason='undefined C shift')
            operator = _BINARY.get(str(e.value))
            result = operator(a, b) if operator else None
        elif e.kind == 'intrinsic':
            name = str(e.value)
            if name == 'rom_read32le':
                return self.rom_value(ints[0], 4, name, provenance, reads)
            if name == 'rom_data_table_offset':
                if ints[0] is None:
                    return _Fact(e.bits, provenance=provenance, rom_reads=reads,
                                 reason='unresolved data directory index')
                header = self.rom_value(0x48, 2, 'atom_header_pointer', provenance, reads)
                master = self.rom_value(header.integer + 32 if header.integer is not None else None,
                                        2, 'data_master_pointer', provenance, header.rom_reads)
                return self.rom_value(master.integer + 4 + 2 * ints[0] if master.integer is not None else None,
                                      2, name, provenance, master.rom_reads)
            if name in ('reg_read', 'pll_read', 'mc_read', 'fb_read'):
                return _Fact(e.bits, provenance=provenance, rom_reads=reads, reason='fresh unknown hardware/scratch read')
            if name.startswith('u') and name[1:].isdigit():
                src = args[0]
                known = src.known_mask & mask
                if e.bits > src.bits:
                    known |= mask ^ ((1 << src.bits) - 1)
                expr = self.pool.expression(e.kind, e.value, args, e.bits)
                if known == mask:
                    return _Fact.literal(src.known_value, e.bits, provenance, reads)
                return _Fact(e.bits, known, src.known_value & mask, expr, provenance, rom_reads=reads)
            if name == 'extract' and ints[1] is not None and ints[2] is not None:
                low, bits = ints[1:]
                if low >= args[0].bits or bits > args[0].bits or bits <= 0:
                    return _Fact(e.bits, reason='invalid extract')
                field = (1 << bits) - 1
                known = ((args[0].known_mask >> low) & field) | (mask ^ field)
                value = (args[0].known_value >> low) & field
                if known == mask:
                    return _Fact.literal(value, e.bits, provenance, reads)
                expr = self.pool.expression(e.kind, e.value, args, e.bits)
                return _Fact(e.bits, known, value, expr, provenance, rom_reads=reads)
            if name == 'insert' and ints[2] is not None and ints[3] is not None:
                low, bits = ints[2:]
                if low + bits > e.bits or bits <= 0:
                    return _Fact(e.bits, reason='invalid insert')
                field = ((1 << bits) - 1) << low
                known = (args[0].known_mask & ~field) | ((args[1].known_mask << low) & field)
                value = (args[0].known_value & ~field) | ((args[1].known_value << low) & field)
                if known & mask == mask:
                    return _Fact.literal(value, e.bits, provenance, reads)
                expr = self.pool.expression(e.kind, e.value, args, e.bits)
                return _Fact(e.bits, known & mask, value & mask, expr, provenance, rom_reads=reads)
            if name in ('shl32', 'shr32'):
                return self.calculate('<<' if name == 'shl32' else '>>', args, e.bits)
            if name == 'ws_bit' and ints[0] is not None and ints[0] < 31:
                result = 1 << ints[0]
            elif name == 'ws_bit':
                self.notes.add('ws_bit may have undefined signed C shift')
                return _Fact(e.bits, provenance=provenance, rom_reads=reads, reason='undefined or unresolved signed C shift')
        if result is not None:
            return _Fact.literal(result, e.bits, provenance, reads)
        if e.kind == 'binary':
            return self.calculate(str(e.value), args, e.bits)
        expr = self.pool.expression(e.kind, e.value, args, e.bits)
        return _Fact(e.bits, expression=expr, provenance=provenance, rom_reads=reads,
                         reason='unresolved intrinsic' if e.kind == 'intrinsic' else '')

    def calculate(self, op: str, args: tuple[_Fact, ...], bits: int) -> _Fact:
        a, b = args
        provenance = _merge_sources(a.provenance, b.provenance)
        reads = self.pool.merge_reads(a.rom_reads, b.rom_reads)
        known, value = 0, 0
        if bits == 32 and op in ('&', '|', '^', '+', '-', '*', '/', '%', '<<', '>>'):
            # Raw division by zero is undefined; guarded IR selects handle ATOM's zero case.
            if op in ('/', '%') and b.integer == 0:
                return _Fact(bits, provenance=provenance, rom_reads=reads, reason='division by zero')
            known, value = _known_bits(op, a.known_mask, a.known_value, b.known_mask, b.known_value)
        if known == (1 << bits) - 1:
            return _Fact.literal(value, bits, provenance, reads)
        identity = (b.integer == 0 and op in ('|', '^', '+', '-', '<<', '>>')) or (b.integer == 1 and op == '*')
        if identity and a.bits == bits:
            return _Fact(bits, a.known_mask, a.known_value, a.expression, provenance, a.reason, reads)
        expr = self.pool.expression('binary', op, args, bits)
        return _Fact(bits, known, value, expr, provenance, rom_reads=reads)

    def explain(self, op: Operation, index: int, role: str, value: _Fact) -> None:
        if op.source.table_index == self.root:
            key = (op.source.table_offset, index, role)
            known = self.expressions.get(key)
            self.expressions[key] = op.source, self.pool.join(known[1], value) if known else value

    def register(self, op: Operation, args: tuple[_Fact, ...], state: _State) -> None:
        domain = {'reg_write': 'MMIO', 'pll_write': 'PLL', 'mc_write': 'MC'}[op.name]
        address, value = (args[1], args[-1]) if op.name == 'reg_write' else (args[0], args[-1])
        if op.name == 'reg_write':
            if args[0].integer != 0:
                domain = 'unresolved register IO'
                self.lose_selectors(state, 'unresolved IIO may change selector')
            else:
                physical = address.integer
                if physical == 0:
                    value = self.calculate('<<', (value, _constant(2, 32)), 32)
                elif physical is None:
                    value = self.pool.join(value, self.calculate('<<', (value, _constant(2, 32)), 32))
                pairs = self.profile.get('indirect_pairs', [])
                if physical is None:
                    self.lose_selectors(state, 'possibly aliased selector write')
                for pair in pairs:
                    if physical == pair['index']:
                        state.values[f"selector[{physical}]"] = self.pool.sourced(value, op.source)
                    if physical == pair['data']:
                        domain = pair['domain']
                        address = state.values.get(f"selector[{pair['index']}]", _Fact(reason='unknown indirect selector'))
        address, value = self.pool.sourced(address, op.source), self.pool.sourced(value, op.source)
        key = (op.source.table_index, op.source.table_offset)
        old = self.registers.get(key)
        if old:
            if old.domain != domain:
                domain = 'unresolved register IO'
            address, value = self.pool.join(old.address, address), self.pool.join(old.value, value)
        self.registers[key] = _Register(op.source, domain, address, value)

    def reads(self, result: _State | None) -> Iterator[RomRead]:
        """Yield ROM reads in the order that Meaning.to_dict() first lists them, with repeats."""
        facts = [result.values[name] for name in sorted(self.may_outputs) if name in result.values] if result else []
        facts += [value for _, value in self.expressions.values()]
        for call in self.calls.values():
            facts += [group[name] for group in (call.inputs, call.outputs) for name in sorted(group)]
        for register in self.registers.values():
            facts += register.address, register.value
        for fact in facts:
            yield from fact.rom_reads
        yield from merge_reads(tuple(self.rom_reads))

    def published_registers(self) -> list[RegisterFact]:
        sources = tuple((name, record.get('url', '')) for name, record in self.profile.get('sources', {}).items())
        result = []
        for register in self.registers.values():
            address, value = register.address, register.value
            definition = self.profile.get('registers', {}).get(register.domain, {}).get(str(address.integer), {})
            fields = []
            for definition_field in definition.get('fields', []):
                mask, shift = definition_field['mask'], definition_field['shift']
                fields.append(dict(name=definition_field['name'], mask=mask, shift=shift,
                                   value=(value.known_value & mask) >> shift if value.known_mask & mask == mask else None))
            result.append(RegisterFact(register.source, register.domain, self.pool.publish(address),
                                       self.pool.publish(value), definition.get('name'), tuple(fields), sources))
        return result

    def published_calls(self) -> list[CallsiteFact]:
        def publish(facts: dict[str, _Fact]) -> tuple[tuple[str, ValueFact], ...]:
            return tuple((name, self.pool.publish(facts[name])) for name in sorted(facts))

        return [CallsiteFact(call.source, call.callee, call.shift, publish(call.inputs), publish(call.outputs),
                             not call.limitations, tuple(sorted(call.limitations))) for call in self.calls.values()]

    def run(self, function: Function, incoming: _State, base: int, stack: tuple[int, ...]) -> _State | None:
        if not function.blocks:
            self.lose_shared(incoming, 'function has no blocks')
            return incoming
        if not function.complete:
            self.lose_shared(incoming, 'incomplete semantic function')
            return incoming
        local = incoming.copy()
        local.values = {k: v for k, v in local.values.items() if _shared(k)}
        local.values.update((f'WS[{i}]', _constant(0, 32)) for i in range(function.workspace_dwords))
        blocks = {b.offset: b for b in function.blocks}
        entries = {function.blocks[0].offset: local}
        queue = deque(entries)
        returned = None
        while queue:
            offset = queue.popleft()
            state = entries[offset].copy()
            block = blocks[offset]
            self.steps += 1
            if self.steps > self.max_steps:
                raise _BudgetExceeded(state)
            dead_path = False
            for index, op in enumerate(block.operations):
                self.source = op.source
                if op.kind in ('assign', 'read'):
                    value = self.pool.sourced(self.evaluate(op.value, state, function, base), op.source)
                    state.write(str(op.target.value), value)
                    if str(op.target.value).startswith('ctx.'):
                        self.may_outputs.add(str(op.target.value))
                    self.explain(op, index, str(op.target.value), value)
                elif op.kind == 'write':
                    args = tuple(self.evaluate(a, state, function, base) for a in op.arguments)
                    value = self.pool.sourced(args[-1], op.source)
                    self.explain(op, index, op.name + '.value', value)
                    if op.name in ('ps_write', 'ws_write'):
                        slot = args[1].integer
                        if slot is None or not 0 <= slot < MAX_PARAMETER_DWORDS:
                            self.lose_shared(state, 'unresolved memory write')
                            continue
                        if op.name == 'ps_write':
                            slot += base
                            if slot >= MAX_PARAMETER_DWORDS:
                                self.lose_shared(state, 'parameter analysis boundary')
                                continue
                            self.required = max(self.required, slot + 1)
                            state.write(f'PS[{slot}]', value)
                            self.may_outputs.add(f'PS[{slot}]')
                        elif slot < function.workspace_dwords:
                            state.write(f'WS[{slot}]', value)
                    elif op.name in ('reg_write', 'pll_write', 'mc_write'):
                        self.register(op, args, state)
                    elif op.name != 'fb_write':
                        self.lose_shared(state, 'unsupported write effect: ' + op.name)
                elif op.kind == 'call':
                    target = op.details.get('callee')
                    shift = op.details.get('parameter_shift_dwords')
                    before = state.copy()
                    read_scope: set[str] = set()
                    self.read_scopes.append(read_scope)
                    if isinstance(shift, int):
                        self.required = max(self.required, base + shift)
                    if op.name != 'call_table' or target not in self.functions or not isinstance(shift, int):
                        self.lose_shared(state, 'unsupported or unavailable callee')
                    elif target in stack or len(stack) >= 16:
                        self.lose_shared(state, 'recursive call or call depth boundary')
                    else:
                        child = self.run(self.functions[target], state, base + shift, stack + (target,))
                        if child is None:
                            self.read_scopes.pop()
                            dead_path = True
                            break
                        for k in list(state.values):
                            if _shared(k):
                                del state.values[k]
                        state.values.update((k, self.pool.sourced(v, op.source) if v != before.values.get(k, _entry(k, v.bits)) else v)
                                            for k, v in child.values.items() if _shared(k))
                        state.may_input, state.must_input = child.may_input, child.must_input
                        state.may_write, state.must_write = child.may_write, child.must_write
                    # The status is unknown; abort policy is an execution precondition.
                    if op.target:
                        state.values[str(op.target.value)] = _unknown('callee execution status')
                    self.read_scopes.pop()
                    if op.source.table_index == self.root:
                        inputs = {k: before.values.get(k, _entry(k, _CONTEXT.get(k.removeprefix('ctx.'), 32)))
                                  for k in read_scope}
                        outputs = {}
                        for k in state.values.keys() | before.values.keys():
                            if k.startswith('PS['):
                                after, old = state.values.get(k, _entry(k)), before.values.get(k, _entry(k))
                            elif k.startswith('ctx.') and k in state.values:
                                after = state.values[k]
                                old = before.values.get(k, _entry(k, after.bits))
                            else:
                                continue
                            if after != old:
                                outputs[k] = after
                        limitations = set(self.notes)
                        previous = self.calls.get(op.source.table_offset)
                        if previous:
                            inputs = _join_facts(previous.inputs, inputs, self.pool)
                            outputs = _join_facts(previous.outputs, outputs, self.pool)
                            limitations |= previous.limitations
                        self.calls[op.source.table_offset] = _Call(
                            op.source, target if isinstance(target, int) else -1,
                            shift if isinstance(shift, int) else 0, inputs, outputs, limitations)
                elif op.kind == 'unlifted':
                    self.lose_shared(state, 'unlifted operation')
                elif op.kind == 'effect' and op.name not in ('discard', 'abort_on_error', 'delay_ms', 'delay_us', 'post_card', 'debug_output', 'beep'):
                    self.lose_shared(state, 'unsupported effect: ' + op.name)
            if dead_path:
                continue
            term = block.terminator
            if term.kind == 'return':
                returned = state if returned is None else returned.join(state, self.pool)
                continue
            targets = term.targets
            if term.kind == 'branch':
                condition = self.evaluate(term.condition, state, function, base).integer
                if condition is not None:
                    targets = (targets[0 if condition else 1],)
            elif term.kind == 'switch':
                choice = self.evaluate(term.condition, state, function, base).integer
                if choice is not None:
                    default = block.instructions[-1].table_offset + block.instructions[-1].size
                    targets = (next((target for value, target in term.cases if value == choice), default),)
            elif term.kind not in ('goto',):
                self.lose_shared(state, 'invalid control flow')
                return state
            for target in targets:
                if target not in blocks:
                    self.lose_shared(state, 'unavailable control-flow target')
                    return state
                merged = entries[target].join(state, self.pool) if target in entries else state.copy()
                if target not in entries or merged != entries[target]:
                    entries[target] = merged
                    queue.append(target)
        return returned


def _join_facts(a: dict[str, _Fact], b: dict[str, _Fact], pool: _Pool) -> dict[str, _Fact]:
    result = {}
    for name in a.keys() | b.keys():
        example = a[name] if name in a else b[name]
        result[name] = pool.join(a.get(name, _Fact(example.bits)), b.get(name, _Fact(example.bits)))
    return result


class _BudgetExceeded(Exception):
    def __init__(self, state: _State) -> None:
        self.state = state


def _analyze_functions(program: Program, *, profile: dict | None = None, max_steps: int = 2000,
                       table_indices: set[int] | None = None, entry_context: dict[str, int] | None = None,
                       rom: bytes | None = None) -> Iterator[tuple[Function, _Analysis, _State | None, bool]]:
    """Yield each function with its analysis, its joined return state and whether a return was reached."""
    if rom is not None:
        rom = bytes(rom)
        if hashlib.sha256(rom).hexdigest() != program.source_sha256:
            raise ValueError('ROM SHA256 does not match Program.source_sha256')
    if max_steps <= 0:
        raise ValueError('meaning max_steps must be positive')
    if any(name not in _CONTEXT for name in entry_context or {}):
        raise ValueError('unknown entry context field')
    sources = _Sources(program.functions)
    for function in program.functions:
        if table_indices is not None and function.table['index'] not in table_indices:
            continue
        analysis = _Analysis(program.functions, profile, max_steps, rom, program.source_sha256, _Pool(sources))
        analysis.root = function.table['index']
        initial = _State(values={'ctx.' + name: _entry('ctx.' + name, bits) for name, bits in _CONTEXT.items()})
        initial.values.update(('ctx.' + name, _constant(value, _CONTEXT[name]))
                              for name, value in (entry_context or {}).items())
        try:
            result = analysis.run(function, initial, 0, (function.table['index'],))
            has_return = result is not None
        except _BudgetExceeded as exceeded:
            result = exceeded.state
            has_return = False
            analysis.lose_shared(result, 'block/call analysis budget exhausted')
        yield function, analysis, result, has_return


@dataclass(frozen=True)
class RomReadAnalysis:
    functions: tuple[tuple[int, tuple[str, ...]], ...]  # Table index and limitations, none if complete.
    reads: tuple[RomRead, ...]


def analyze_rom_reads(program: Program, *, rom: bytes, max_steps: int,
                      entry_context: dict[str, int]) -> RomReadAnalysis:
    """Return the limitations and distinct ROM reads of analyze_meaning() without building its other facts."""
    functions, reads = [], {}
    for function, analysis, result, _ in _analyze_functions(program, max_steps=max_steps, rom=rom,
                                                            entry_context=entry_context):
        functions.append((function.table['index'], tuple(sorted(analysis.notes))))
        reads.update(dict.fromkeys(analysis.reads(result)))
    return RomReadAnalysis(tuple(functions), tuple(reads))


def analyze_meaning(program: Program, *, profile: dict | None = None, max_steps: int = 2000,
                    table_indices: set[int] | None = None,
                    entry_context: dict[str, int] | None = None,
                    rom: bytes | None = None) -> Meaning:
    """Infer independent routine contracts and contextual calls from existing IR.

    Entry context is symbolic, not the public execute_table reset context. Each
    summary has its own budget, so one complex table cannot suppress the rest.
    """
    summaries = []
    for function, analysis, result, has_return in _analyze_functions(
            program, profile=profile, max_steps=max_steps, table_indices=table_indices,
            entry_context=entry_context, rom=rom):
        publish = analysis.pool.publish
        accesses = []
        for name in sorted(analysis.may_inputs | analysis.may_outputs):
            output = result.values.get(name) if result is not None and name in analysis.may_outputs else None
            accesses.append(AccessFact(name, name in analysis.may_inputs,
                result is not None and not analysis.notes and name in result.must_input,
                name in analysis.may_outputs,
                result is not None and not analysis.notes and name in result.must_write,
                publish(output) if output is not None else None))
        expressions = [ExpressionFact(source, index, role, publish(value))
                       for (_, index, role), (source, value) in analysis.expressions.items()]
        summaries.append(FunctionSummary(function.table['index'], function.name, not analysis.notes,
            has_return, analysis.required, accesses, expressions,
            analysis.published_calls(), analysis.published_registers(), sorted(analysis.notes),
            tuple(sorted((entry_context or {}).items())), merge_reads(tuple(analysis.rom_reads))))
    return Meaning(summaries, limits=dict(block_visits_per_function=max_steps,
        expression_nodes=MAX_EXPRESSION_NODES, provenance_sources=MAX_PROVENANCE,
        parameter_dwords=MAX_PARAMETER_DWORDS, call_depth=16),
        source_sha256=program.source_sha256 if rom is not None else None,
        classified_spans=[span for f in program.functions for span in f.classified_spans])


def render_meaning(meaning: Meaning) -> str:
    """Render explanatory comments only, separate from executable pseudocode."""
    from .atom_decompile import render_expression

    def show(value: ValueFact) -> str:
        if value.integer is not None:
            return hex(value.integer)
        if value.expression is not None:
            return render_expression(value.expression)
        return f'unknown(mask={value.known_mask:#x}, value={value.known_value:#x})'

    lines = ['/* Static meaning. Conditional explanations only; executable IR is unchanged.',
             ' * PS facts require the stated caller storage. Must claims apply to returning paths.',
             ' * Hardware read values are unknown. Entry context is inherited. */']
    from .atom_routine_summary import render_summary
    lines.extend(render_summary(summary) for summary in meaning.ir_routine_summaries)
    if meaning.source_sha256 is not None:
        lines.append(f'/* ROM read source SHA256 {meaning.source_sha256}. */')
    for summary in meaning.functions:
        lines.append(f'/* Routine {summary.table_index} {summary.name}; PS_count >= {summary.required_ps_dwords}; '
                     f'{"analyzed" if summary.complete else "INCOMPLETE"}')
        if summary.entry_context:
            lines.append(' * Entry context: ' + ', '.join(f'{k}={v:#x}' for k, v in summary.entry_context))
        for access in summary.accesses:
            roles = []
            if access.may_read_input:
                roles.append('must-input-on-return' if access.must_read_input_on_return else 'may-input')
            if access.may_write:
                roles.append('must-output-on-return' if access.must_write_on_return else 'may-output')
            lines.append(f' * {access.location}: {", ".join(roles)}'
                         + (f' = {show(access.output)}' if access.output else ''))
        for call in summary.calls:
            lines.append(f' * may-call table {call.callee} @ t{call.source.table_index}+{call.source.table_offset:#x}; '
                         f'PS shift {call.parameter_shift_dwords}; fresh WS')
            for name, value in call.inputs:
                lines.append(f' *   input {name} = {show(value)}')
            for name, value in call.outputs:
                lines.append(f' *   returned {name} = {show(value)}')
        constants = [e for e in summary.expressions if e.value.integer is not None]
        for expression in constants[:32]:
            lines.append(f' * explain @t{expression.source.table_index}+{expression.source.table_offset:#x} '
                         f'{expression.role} = {show(expression.value)}')
        if len(constants) > 32:
            lines.append(f' * {len(constants) - 32} more constant expression facts in JSON.')
        for register in summary.registers:
            fields = ', '.join(f"{f['name']}={f['value']:#x}" for f in register.fields if f['value'] is not None)
            lines.append(f' * may-write {register.domain} {register.name or show(register.address)} = {show(register.value)}'
                         + (f'; {fields}' if fields else '')
                         + f' @ t{register.source.table_index}+{register.source.table_offset:#x}')
        for read in summary.rom_reads:
            lines.append(f' * ROM read {read.rom_offset:#x}+{read.size} = {read.value:#x}; '
                         f'bytes {read.raw}; {read.purpose} '
                         f'@ t{read.source.table_index}+{read.source.table_offset:#x}'
                         + (f'; containers {", ".join(read.containers)}' if read.containers else ''))
        for note in summary.limitations:
            lines.append(' * limitation: ' + note)
        lines.append(' */')
    if meaning.setting_uses:
        from .atom_setting_callers import render_callers
        lines.append(render_callers(meaning.setting_uses))
    if meaning.settings:
        from .atom_settings import render_settings
        lines.append(render_settings(meaning.settings))
    from .atom_clock_routines import render_routine
    from .setting_expr import render as render_setting_expression
    for summary in meaning.routine_returns:
        lines.append('/* Clock routine return.\n' + render_routine(summary) + '\n */')
    for summary in meaning.clock_mode3:
        lines.append('/* Conditional table63 mode3; no descriptor selection. Branch ' + render_setting_expression(summary.condition))
        lines.append(f' * condition ROM {summary.condition_source.rom_offset:#x}; IIO methods ' + str([m.rom_offset for m in summary.indirect_methods]))
        for effect in summary.writes:
            lines.append(f' * @t{effect.table}+{effect.table_offset:#x} MMIO[{effect.address:#x}] = ' + render_setting_expression(effect.expression) + '; source ROM ' + hex(effect.source.rom_offset) + '; callsites ' + str([s.rom_offset for s in effect.callsite_path]) + '; register ' + str(effect.name) + '; fields ' + str(effect.field_known_bits) + '; unknown field mask ' + hex(effect.unknown_mask))
        lines.append(' */')
    for diagnostic in meaning.settings_diagnostics:
        lines.append('/* Memory settings: ' + diagnostic + ' */')
    return '\n'.join(lines)
