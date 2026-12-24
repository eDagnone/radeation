"""Bounded, conditional explanations of the semantic command-table IR.

This module never rewrites executable IR. PS facts assume enough caller storage;
all other entry context is inherited and hardware read values remain unknown.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace
from functools import lru_cache
import hashlib
from typing import Literal, cast

from .atom_ir import Expr, Function, Operation, Program, Source, constant, variable
from .atom_values import BitValue
from .atom_rom_data import RomRead, merge_reads


MAX_EXPRESSION_NODES = 40
MAX_PROVENANCE = 24
MAX_PARAMETER_DWORDS = 256
_CONTEXT = dict(equal=1, above=1, quotient=32, remainder=32, data_block=16,
                shift=8, fb_base=32, io_attr=16, reg_block=16, io_mode=32)


@lru_cache(maxsize=4096)
def _sources(*groups: tuple[Source, ...]) -> tuple[Source, ...]:
    """Merge groups that are each already sorted, unique and bounded."""
    groups = tuple(group for group in groups if group)
    if not groups:
        return ()
    if all(group is groups[0] for group in groups):
        return groups[0]
    unique = {(s.table_index, s.table_offset): s for group in groups for s in group}
    return tuple(unique[k] for k in sorted(unique)[:MAX_PROVENANCE])


def _nodes(expr: Expr) -> int:
    return 1 + sum(_nodes(a) for a in expr.args)


# Built constantly, and a frozen dataclass is several times slower to build. Facts are shared, so never modify one.
@dataclass(slots=True)
class ValueFact:
    bits: int = 32
    known_mask: int = 0
    known_value: int = 0
    expression: Expr | None = None
    provenance: tuple[Source, ...] = ()
    reason: str = ''
    rom_reads: tuple[RomRead, ...] = ()

    @property
    def integer(self) -> int | None:
        return self.known_value if self.known_mask == (1 << self.bits) - 1 else None

    @classmethod
    def literal(cls, value: int, bits: int = 32, provenance: tuple[Source, ...] = (), rom_reads: tuple[RomRead, ...] = ()) -> ValueFact:
        value &= (1 << bits) - 1
        return cls(bits, (1 << bits) - 1, value, constant(value, bits), provenance, rom_reads=rom_reads)

    def sourced(self, source: Source) -> ValueFact:
        return ValueFact(self.bits, self.known_mask, self.known_value, self.expression,
                         _sources(self.provenance, (source,)), self.reason, self.rom_reads)

    def join(self, other: ValueFact) -> ValueFact:
        # Provenance and reads are always stored sorted, so a fact joined with itself is unchanged.
        if self is other or self == other:
            return self
        mask = self.known_mask & other.known_mask & ~(self.known_value ^ other.known_value)
        expr = self.expression if self.expression == other.expression else None
        if mask == (1 << self.bits) - 1:
            expr = constant(self.known_value & mask, self.bits)
        return ValueFact(self.bits, mask, self.known_value & mask, expr,
                         _sources(self.provenance, other.provenance),
                         self.reason if self.reason == other.reason else 'control-flow join',
                         merge_reads(self.rom_reads, other.rom_reads))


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

    def rom_reads(self) -> tuple[RomRead, ...]:
        """Return the distinct ROM reads in the order that to_dict() lists them."""
        reads = {}
        for f in self.functions:
            facts = [a.output for a in f.accesses if a.output] + [e.value for e in f.expressions]
            facts += [value for call in f.calls for _, value in call.inputs + call.outputs]
            facts += [value for r in f.registers for value in (r.address, r.value)]
            for group in [fact.rom_reads for fact in facts] + [f.rom_reads]:
                reads.update(dict.fromkeys(group))
        return tuple(reads)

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
                key = f't{value.table_index}+{value.table_offset:#x}'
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
    values: dict[str, ValueFact] = field(default_factory=dict)
    may_input: set[str] = field(default_factory=set)
    must_input: set[str] = field(default_factory=set)
    may_write: set[str] = field(default_factory=set)
    must_write: set[str] = field(default_factory=set)

    def copy(self) -> _State:
        return _State(dict(self.values), set(self.may_input), set(self.must_input),
                      set(self.may_write), set(self.must_write))

    def read(self, name: str, bits: int = 32) -> ValueFact:
        if name.startswith(('PS[', 'ctx.')):
            if name not in self.must_write:
                self.may_input.add(name)
            if name not in self.may_write:
                self.must_input.add(name)
        return self.values.get(name) or _entry(name, bits)

    def write(self, name: str, value: ValueFact) -> None:
        self.values[name] = value
        if name.startswith(('PS[', 'ctx.')):
            self.may_write.add(name)
            self.must_write.add(name)

    def join(self, other: _State) -> _State:
        values = dict(self.values)
        for name in values.keys() | other.values.keys():
            if values.get(name) is other.values.get(name):
                continue
            example = self.values[name] if name in self.values else other.values[name]
            values[name] = self.values.get(name, _entry(name, example.bits)).join(
                other.values.get(name, _entry(name, example.bits)))
        return _State(values, self.may_input | other.may_input, self.must_input & other.must_input,
                      self.may_write | other.may_write, self.must_write & other.must_write)


@lru_cache(maxsize=1024)
def _unknown(reason: str, bits: int = 32) -> ValueFact:
    return ValueFact(bits, reason=reason)


@lru_cache(maxsize=1024)
def _literal(value: int, bits: int = 32) -> ValueFact:
    return ValueFact.literal(value, bits)


@lru_cache(maxsize=1024)
def _entry(name: str, bits: int = 32) -> ValueFact:
    return ValueFact(bits, expression=variable('entry.' + name, bits))


def _shared(name: str) -> bool:
    return name.startswith(('PS[', 'ctx.', 'selector['))


class _Analysis:
    def __init__(self, functions: list[Function], profile: dict | None, max_steps: int,
                 rom: bytes | None, source_sha256: str) -> None:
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
        self.expressions: dict[tuple[int, int, int, str], ExpressionFact] = {}
        self.calls: dict[tuple[int, int], CallsiteFact] = {}
        self.registers: dict[tuple[int, int], RegisterFact] = {}
        self.root = -1
        self.read_scopes: list[set[str]] = []
        self.may_inputs: set[str] = set()
        self.may_outputs: set[str] = set()

    def read(self, state: _State, name: str, bits: int = 32) -> ValueFact:
        if name.startswith(('PS[', 'ctx.')):
            if name not in state.must_write:
                self.may_inputs.add(name)
            for scope in self.read_scopes:
                scope.add(name)
        return state.read(name, bits)

    def lose_shared(self, state: _State, reason: str) -> None:
        self.notes.add(reason)
        for name in list(state.values):
            if _shared(name):
                state.values[name] = _unknown(reason, state.values[name].bits)
        # Future reads of untouched PS/context are unknown too, never fresh inputs.
        for i in range(MAX_PARAMETER_DWORDS):
            state.values[f'PS[{i}]'] = _unknown(reason)
        for name, bits in _CONTEXT.items():
            state.values['ctx.' + name] = _unknown(reason, bits)
        state.must_input.clear()
        state.must_write.clear()

    def bounded(self, expression: Expr | None) -> Expr | None:
        return expression if expression is not None and _nodes(expression) <= MAX_EXPRESSION_NODES else None

    def rom_value(self, address: int | None, size: int, purpose: str,
                  provenance: tuple[Source, ...] = (), rom_reads: tuple[RomRead, ...] = ()) -> ValueFact:
        if address is None:
            return ValueFact(size * 8, provenance=provenance, rom_reads=rom_reads,
                             reason='unresolved ROM address')
        if self.rom is None:
            return ValueFact(size * 8, provenance=provenance, rom_reads=rom_reads,
                             reason='ROM bytes unavailable')
        if address < 0 or address + size > len(self.rom):
            return ValueFact(size * 8, provenance=provenance, rom_reads=rom_reads,
                             reason='ROM read outside supplied image')
        raw = self.rom[address:address + size]
        assert self.source is not None
        references = tuple(sorted(span['id'] for span in self.containers
            if address < span['rom_offset'] + span['size'] and address + size > span['rom_offset']))
        read = RomRead(self.source, self.source_sha256, address, size, raw.hex(),
                       int.from_bytes(raw, 'little'), references, purpose)
        self.rom_reads.add(read)
        return ValueFact.literal(read.value, size * 8, provenance, merge_reads(rom_reads, (read,)))

    def evaluate(self, e: Expr, state: _State, function: Function, base: int) -> ValueFact:
        if e.kind == 'constant':
            return _literal(e.value, e.bits)
        if e.kind == 'variable':
            return self.read(state, str(e.value), e.bits)
        if e.kind == 'intrinsic' and e.value in ('ps_read', 'ws_read'):
            index_fact = self.evaluate(e.args[1], state, function, base)
            index = index_fact.integer
            if index is None or not 0 <= index < MAX_PARAMETER_DWORDS:
                self.lose_shared(state, 'unresolved memory index')
                return ValueFact(e.bits, reason='unresolved memory index')
            if e.value == 'ps_read':
                index += base
                if index >= MAX_PARAMETER_DWORDS:
                    self.lose_shared(state, 'parameter analysis boundary')
                    return ValueFact(e.bits, reason='parameter analysis boundary')
                self.required = max(self.required, index + 1)
                value = self.read(state, f'PS[{index}]')
                return replace(value, rom_reads=merge_reads(value.rom_reads, index_fact.rom_reads))
            if index >= function.workspace_dwords:
                return ValueFact.literal(0xcdcdcdcd)
            value = state.values.get(f'WS[{index}]', ValueFact.literal(0))
            return replace(value, rom_reads=merge_reads(value.rom_reads, index_fact.rom_reads))
        args = tuple(self.evaluate(a, state, function, base) for a in e.args)
        provenance = _sources(*(v.provenance for v in args))
        reads = merge_reads(*(v.rom_reads for v in args))
        ints = [v.integer for v in args]
        mask = (1 << e.bits) - 1
        result = None
        if e.kind == 'select':
            if ints[0] is not None:
                value = args[1 if ints[0] else 2]
                return replace(value, rom_reads=merge_reads(args[0].rom_reads, value.rom_reads))
            value = args[1].join(args[2])
            return replace(value, rom_reads=merge_reads(args[0].rom_reads, value.rom_reads))
        if e.kind == 'unary' and ints[0] is not None:
            result = {'~': lambda: ~ints[0], '!': lambda: int(not ints[0]),
                      '-': lambda: -ints[0]}.get(str(e.value), lambda: None)()
        elif e.kind == 'binary' and all(i is not None for i in ints):
            a, b = ints
            if e.value in ('<<', '>>') and b >= e.bits:
                return ValueFact(e.bits, provenance=provenance, rom_reads=reads, reason='undefined C shift')
            result = {'+': lambda: a + b, '-': lambda: a - b, '*': lambda: a * b,
                      '&': lambda: a & b, '|': lambda: a | b, '^': lambda: a ^ b,
                      '<<': lambda: a << b, '>>': lambda: a >> b,
                      '/': lambda: a // b if b else None, '%': lambda: a % b if b else None,
                      '==': lambda: int(a == b), '!=': lambda: int(a != b),
                      '>': lambda: int(a > b), '<': lambda: int(a < b),
                      '>=': lambda: int(a >= b), '<=': lambda: int(a <= b),
                      '||': lambda: int(bool(a or b)), '&&': lambda: int(bool(a and b))}.get(str(e.value), lambda: None)()
        elif e.kind == 'intrinsic':
            name = str(e.value)
            if name == 'rom_read32le':
                return self.rom_value(ints[0], 4, name, provenance, reads)
            if name == 'rom_data_table_offset':
                if ints[0] is None:
                    return ValueFact(e.bits, provenance=provenance, rom_reads=reads,
                                     reason='unresolved data directory index')
                header = self.rom_value(0x48, 2, 'atom_header_pointer', provenance, reads)
                master = self.rom_value(header.integer + 32 if header.integer is not None else None,
                                        2, 'data_master_pointer', provenance, header.rom_reads)
                return self.rom_value(master.integer + 4 + 2 * ints[0] if master.integer is not None else None,
                                      2, name, provenance, master.rom_reads)
            if name in ('reg_read', 'pll_read', 'mc_read', 'fb_read'):
                if name == 'reg_read' and args[0].integer != 0:
                    for key in list(state.values):
                        if key.startswith('selector['):
                            state.values[key] = ValueFact(reason='unresolved IIO read may change selector')
                return ValueFact(e.bits, provenance=provenance, rom_reads=reads, reason='fresh unknown hardware/scratch read')
            if name.startswith('u') and name[1:].isdigit():
                src = args[0]
                known = src.known_mask & mask
                if e.bits > src.bits:
                    known |= mask ^ ((1 << src.bits) - 1)
                expr = self.bounded(Expr(e.kind, e.value, tuple(a.expression for a in args), e.bits)) if all(a.expression is not None for a in args) else None
                if known == mask:
                    return ValueFact.literal(src.known_value, e.bits, provenance, reads)
                return ValueFact(e.bits, known, src.known_value & mask, expr, provenance, rom_reads=reads)
            if name == 'extract' and ints[1] is not None and ints[2] is not None:
                low, bits = ints[1:]
                if low >= args[0].bits or bits > args[0].bits or bits <= 0:
                    return ValueFact(e.bits, reason='invalid extract')
                field = (1 << bits) - 1
                known = ((args[0].known_mask >> low) & field) | (mask ^ field)
                value = (args[0].known_value >> low) & field
                if known == mask:
                    return ValueFact.literal(value, e.bits, provenance, reads)
                expr = self.bounded(Expr(e.kind, e.value, tuple(a.expression for a in args), e.bits)) if all(a.expression is not None for a in args) else None
                return ValueFact(e.bits, known, value, expr, provenance, rom_reads=reads)
            if name == 'insert' and ints[2] is not None and ints[3] is not None:
                low, bits = ints[2:]
                if low + bits > e.bits or bits <= 0:
                    return ValueFact(e.bits, reason='invalid insert')
                field = ((1 << bits) - 1) << low
                known = (args[0].known_mask & ~field) | ((args[1].known_mask << low) & field)
                value = (args[0].known_value & ~field) | ((args[1].known_value << low) & field)
                if known & mask == mask:
                    return ValueFact.literal(value, e.bits, provenance, reads)
                expr = self.bounded(Expr(e.kind, e.value, tuple(a.expression for a in args), e.bits)) if all(a.expression is not None for a in args) else None
                return ValueFact(e.bits, known & mask, value & mask, expr, provenance, rom_reads=reads)
            if name in ('shl32', 'shr32'):
                return self.calculate('<<' if name == 'shl32' else '>>', args, e.bits)
            if name == 'ws_bit' and ints[0] is not None and ints[0] < 31:
                result = 1 << ints[0]
            elif name == 'ws_bit':
                self.notes.add('ws_bit may have undefined signed C shift')
                return ValueFact(e.bits, provenance=provenance, rom_reads=reads, reason='undefined or unresolved signed C shift')
        if result is not None:
            return ValueFact.literal(result, e.bits, provenance, reads)
        if e.kind == 'binary':
            return self.calculate(str(e.value), args, e.bits)
        expr = self.bounded(Expr(e.kind, e.value, tuple(a.expression for a in args), e.bits)) if all(a.expression is not None for a in args) else None
        return ValueFact(e.bits, expression=expr, provenance=provenance, rom_reads=reads,
                         reason='unresolved intrinsic' if e.kind == 'intrinsic' else '')

    def calculate(self, op: str, args: tuple[ValueFact, ...], bits: int) -> ValueFact:
        a, b = args
        provenance = _sources(a.provenance, b.provenance)
        reads = merge_reads(a.rom_reads, b.rom_reads)
        known, value = 0, 0
        if bits == 32 and op in ('&', '|', '^', '+', '-', '*', '/', '%', '<<', '>>'):
            # BitValue supplies the finite known-bit lattice, never its string expressions.
            bv = BitValue(a.known_mask, a.known_value).binary(op, BitValue(b.known_mask, b.known_value))
            # Raw division by zero is undefined; guarded IR selects handle ATOM's zero case.
            if op in ('/', '%') and b.integer == 0:
                return ValueFact(bits, provenance=provenance, rom_reads=reads, reason='division by zero')
            known, value = bv.known_mask, bv.known_value
        if known == (1 << bits) - 1:
            return ValueFact.literal(value, bits, provenance, reads)
        identity = (b.integer == 0 and op in ('|', '^', '+', '-', '<<', '>>')) or (b.integer == 1 and op == '*')
        if identity and a.bits == bits:
            return ValueFact(bits, a.known_mask, a.known_value, a.expression, provenance, a.reason, reads)
        expr = self.bounded(Expr('binary', op, (a.expression, b.expression), bits)) if a.expression is not None and b.expression is not None else None
        return ValueFact(bits, known, value, expr, provenance, rom_reads=reads)

    def explain(self, op: Operation, index: int, role: str, value: ValueFact) -> None:
        if op.source.table_index != self.root:
            return
        key = (op.source.table_index, op.source.table_offset, index, role)
        if key in self.expressions:
            value = self.expressions[key].value.join(value)
        self.expressions[key] = ExpressionFact(op.source, index, role, value)

    def register(self, op: Operation, args: tuple[ValueFact, ...], state: _State) -> None:
        domain = {'reg_write': 'MMIO', 'pll_write': 'PLL', 'mc_write': 'MC'}[op.name]
        address, value = (args[1], args[-1]) if op.name == 'reg_write' else (args[0], args[-1])
        if op.name == 'reg_write':
            if args[0].integer != 0:
                domain = 'unresolved register IO'
                for key in list(state.values):
                    if key.startswith('selector['):
                        state.values[key] = ValueFact(reason='unresolved IIO may change selector')
            else:
                physical = address.integer
                if physical == 0:
                    value = self.calculate('<<', (value, ValueFact.literal(2)), 32)
                elif physical is None:
                    value = value.join(self.calculate('<<', (value, ValueFact.literal(2)), 32))
                pairs = self.profile.get('indirect_pairs', [])
                if physical is None:
                    for key in list(state.values):
                        if key.startswith('selector['):
                            state.values[key] = ValueFact(reason='possibly aliased selector write')
                for pair in pairs:
                    if physical == pair['index']:
                        state.values[f"selector[{physical}]"] = value.sourced(op.source)
                    if physical == pair['data']:
                        domain = pair['domain']
                        address = state.values.get(f"selector[{pair['index']}]", ValueFact(reason='unknown indirect selector'))
        address, value = address.sourced(op.source), value.sourced(op.source)
        key = (op.source.table_index, op.source.table_offset)
        old = self.registers.get(key)
        if old:
            if old.domain != domain:
                domain = 'unresolved register IO'
            address, value = old.address.join(address), old.value.join(value)
        definition = self.profile.get('registers', {}).get(domain, {}).get(str(address.integer), {})
        fields = []
        for definition_field in definition.get('fields', []):
            mask, shift = definition_field['mask'], definition_field['shift']
            fields.append(dict(name=definition_field['name'], mask=mask, shift=shift,
                               value=(value.known_value & mask) >> shift if value.known_mask & mask == mask else None))
        sources = tuple((name, record.get('url', '')) for name, record in self.profile.get('sources', {}).items())
        self.registers[key] = RegisterFact(op.source, domain, address, value, definition.get('name'), tuple(fields), sources)

    def run(self, function: Function, incoming: _State, base: int, stack: tuple[int, ...]) -> _State | None:
        if not function.blocks:
            self.lose_shared(incoming, 'function has no blocks')
            return incoming
        if not function.complete:
            self.lose_shared(incoming, 'incomplete semantic function')
            return incoming
        local = incoming.copy()
        local.values = {k: v for k, v in local.values.items() if _shared(k)}
        local.values.update((f'WS[{i}]', ValueFact.literal(0)) for i in range(function.workspace_dwords))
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
                    value = self.evaluate(op.value, state, function, base).sourced(op.source)
                    state.write(str(op.target.value), value)
                    if str(op.target.value).startswith('ctx.'):
                        self.may_outputs.add(str(op.target.value))
                    self.explain(op, index, str(op.target.value), value)
                elif op.kind == 'write':
                    args = tuple(self.evaluate(a, state, function, base) for a in op.arguments)
                    value = args[-1].sourced(op.source)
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
                        state.values.update((k, v.sourced(op.source) if v != before.values.get(k, _entry(k, v.bits)) else v)
                                            for k, v in child.values.items() if _shared(k))
                        state.may_input, state.must_input = child.may_input, child.must_input
                        state.may_write, state.must_write = child.may_write, child.must_write
                    # The status is unknown; abort policy is an execution precondition.
                    if op.target:
                        state.values[str(op.target.value)] = ValueFact(reason='callee execution status')
                    ps_names = {k for k in state.values if k.startswith('PS[')} | {k for k in before.values if k.startswith('PS[')}
                    outputs = {k: state.values.get(k, _entry(k)) for k in ps_names
                               if state.values.get(k, _entry(k)) != before.values.get(k, _entry(k))}
                    self.read_scopes.pop()
                    inputs = {k: before.values.get(k, _entry(k, _CONTEXT.get(k.removeprefix('ctx.'), 32)))
                              for k in read_scope}
                    outputs.update((k, v) for k, v in state.values.items() if k.startswith('ctx.') and v != before.values.get(k, _entry(k, v.bits)))
                    key = (op.source.table_index, op.source.table_offset)
                    previous = self.calls.get(key)
                    if previous:
                        inputs = _join_facts(dict(previous.inputs), inputs)
                        outputs = _join_facts(dict(previous.outputs), outputs)
                    limitations = tuple(sorted(self.notes | set(previous.limitations if previous else ())))
                    if op.source.table_index == self.root:
                        self.calls[key] = CallsiteFact(op.source, target if isinstance(target, int) else -1,
                            shift if isinstance(shift, int) else 0, tuple(sorted(inputs.items())), tuple(sorted(outputs.items())),
                            not limitations, limitations)
                elif op.kind == 'unlifted':
                    self.lose_shared(state, 'unlifted operation')
                elif op.kind == 'effect' and op.name not in ('discard', 'abort_on_error', 'delay_ms', 'delay_us', 'post_card', 'debug_output', 'beep'):
                    self.lose_shared(state, 'unsupported effect: ' + op.name)
            if dead_path:
                continue
            term = block.terminator
            if term.kind == 'return':
                returned = state if returned is None else returned.join(state)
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
                merged = entries[target].join(state) if target in entries else state.copy()
                if target not in entries or merged != entries[target]:
                    entries[target] = merged
                    queue.append(target)
        return returned


def _join_facts(a: dict[str, ValueFact], b: dict[str, ValueFact]) -> dict[str, ValueFact]:
    result = {}
    for name in a.keys() | b.keys():
        example = a[name] if name in a else b[name]
        result[name] = a.get(name, ValueFact(example.bits)).join(b.get(name, ValueFact(example.bits)))
    return result


class _BudgetExceeded(Exception):
    def __init__(self, state: _State) -> None:
        self.state = state


def analyze_meaning(program: Program, *, profile: dict | None = None, max_steps: int = 2000,
                    table_indices: set[int] | None = None,
                    entry_context: dict[str, int] | None = None,
                    rom: bytes | None = None) -> Meaning:
    """Infer independent routine contracts and contextual calls from existing IR.

    Entry context is symbolic, not the public execute_table reset context. Each
    summary has its own budget, so one complex table cannot suppress the rest.
    """
    if rom is not None:
        rom = bytes(rom)
        if hashlib.sha256(rom).hexdigest() != program.source_sha256:
            raise ValueError('ROM SHA256 does not match Program.source_sha256')
    if max_steps <= 0:
        raise ValueError('meaning max_steps must be positive')
    if any(name not in _CONTEXT for name in entry_context or {}):
        raise ValueError('unknown entry context field')
    summaries = []
    for function in program.functions:
        if table_indices is not None and function.table['index'] not in table_indices:
            continue
        analysis = _Analysis(program.functions, profile, max_steps, rom, program.source_sha256)
        analysis.root = function.table['index']
        initial = _State(values={'ctx.' + name: _entry('ctx.' + name, bits) for name, bits in _CONTEXT.items()})
        initial.values.update(('ctx.' + name, ValueFact.literal(value, _CONTEXT[name]))
                              for name, value in (entry_context or {}).items())
        try:
            result = analysis.run(function, initial, 0, (function.table['index'],))
            has_return = result is not None
        except _BudgetExceeded as exceeded:
            result = exceeded.state
            has_return = False
            analysis.lose_shared(result, 'block/call analysis budget exhausted')
        accesses = []
        for name in sorted(analysis.may_inputs | analysis.may_outputs):
            accesses.append(AccessFact(name, name in analysis.may_inputs,
                result is not None and not analysis.notes and name in result.must_input,
                name in analysis.may_outputs,
                result is not None and not analysis.notes and name in result.must_write,
                result.values.get(name) if result is not None and name in analysis.may_outputs else None))
        summaries.append(FunctionSummary(function.table['index'], function.name, not analysis.notes,
            has_return, analysis.required, accesses, list(analysis.expressions.values()),
            list(analysis.calls.values()), list(analysis.registers.values()), sorted(analysis.notes),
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
