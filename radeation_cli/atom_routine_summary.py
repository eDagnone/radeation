"""Guarded, composable routine summaries built only from semantic IR.

This is a bounded path analysis, not a command decoder or an executor. Hardware
values are fresh symbolic inputs. Unexplored paths remain explicit residuals.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from functools import lru_cache
from typing import Mapping

from .atom_ir import Expr, Function, Program, Source, binary, constant, intrinsic, variable
from .atom_rom_data import RomRead
from .atom_descriptors import RawRange
from .binary import Image


CONTEXT_BITS = dict(equal=1, above=1, quotient=32, remainder=32, data_block=16,
                    shift=8, fb_base=32, io_attr=16, reg_block=16, io_mode=32)


@dataclass(frozen=True)
class SummaryLimits:
    steps: int = 4000
    paths: int = 128
    call_depth: int = 16
    expression_nodes: int = 4096
    parameter_dwords: int = 256
    scratch_dwords: int = 4096
    contracts: int = 256


@dataclass(frozen=True)
class RoutineEffect:
    kind: str
    source: Source
    call_path: tuple[tuple[int, int, int], ...]
    occurrence: int
    domain: str = ''
    address: Expr | None = None
    value: Expr | None = None
    callee: int | None = None
    parameter_base: int | None = None
    method_source: RawRange | None = None
    method_instruction: RawRange | None = None
    loop: PollingLoop | None = None
    guard: Expr | None = None

    @property
    def identity(self) -> tuple:
        return self.call_path, self.source.table_index, self.source.table_offset, self.occurrence


@dataclass(frozen=True)
class LoopIteration:
    condition: Expr
    effects: tuple[RoutineEffect, ...]
    repeat: bool


@dataclass(frozen=True)
class PollingLoop:
    """One repeatable IR iteration; exit state uses the final iteration's reads.

    Every body invocation produces fresh reads. A finite trace may instantiate
    this relation; the contract itself does not assert eventual readiness.
    """
    identity: str
    header: Source
    body: tuple[RoutineEffect, ...]
    repeat_condition: Expr
    exit_condition: Expr
    terminated: Expr
    context: tuple[tuple[str, Expr], ...]
    iterations: tuple[LoopIteration, ...] = ()
    invariant: str = 'No loop-carried input is read before replacement; all other state is unchanged.'


@dataclass(frozen=True)
class CallApplication:
    source: Source
    callee: int
    parameter_base: int
    cache_hit: bool
    returning_paths: int
    incomplete_paths: int


@dataclass(frozen=True)
class MemoryRegion:
    identity: str
    rom_offset: int
    size: int
    raw: str
    sha256: str
    source_sha256: str
    tail_policy: str = 'Read starts inside region; full physical dword may straddle end by at most three bytes, within ROM.'


@dataclass(frozen=True)
class LoopRegion:
    table_index: int
    header: int
    members: tuple[int, ...]
    exits: tuple[int, ...]


@dataclass(frozen=True)
class ReturningPath:
    condition: Expr
    parameters: tuple[tuple[int, Expr], ...]
    context: tuple[tuple[str, Expr], ...]
    workspace: tuple[Expr, ...]
    effects: tuple[RoutineEffect, ...]
    rom_reads: tuple[RomRead, ...]
    return_source: Source | None
    scratch: tuple[tuple[int, Expr], ...] = ()


@dataclass(frozen=True)
class IncompletePath:
    condition: Expr
    reason: str
    source: Source | None
    effects: tuple[RoutineEffect, ...]
    rom_reads: tuple[RomRead, ...]


@dataclass(frozen=True)
class RoutineSummary:
    table_index: int
    source_sha256: str
    entry_parameters: tuple[tuple[int, Expr], ...]
    entry_context: tuple[tuple[str, Expr], ...]
    dependencies: tuple[str, ...]
    required_parameter_dwords: int
    returning_paths: tuple[ReturningPath, ...]
    incomplete_paths: tuple[IncompletePath, ...]
    sources: tuple[Source, ...]
    limits: SummaryLimits
    call_applications: tuple[CallApplication, ...] = ()
    loops: tuple[LoopRegion, ...] = ()
    entry_scratch: tuple[tuple[int, Expr], ...] = ()
    memory_regions: tuple[MemoryRegion, ...] = ()
    read_constraints: tuple[tuple[str, int, int, int], ...] = ()
    schema: str = 'atombios-ir-routine-summary-v1'
    derivation: str = 'typed-semantic-IR bounded path analysis'
    relationship_to_audited_summaries: str = 'Independent of audited template summaries; neither supplies facts to this analysis.'
    assumptions: tuple[str, ...] = (
        'Caller provides required_parameter_dwords storage; PS and shared context are inherited, each callee WS starts zero.',
        'Each returning claim is conditional on its own guard; incomplete paths make no output claim.',
        'ROM32 reads must begin in a source-bounded data table or PROCESS_DS payload; physical reads may straddle the region end by up to three bytes.',
        'Scratch entry values are symbolic; the Linux byte-address guard and floor(fb_base/4)+index addressing apply.',
    )

    @property
    def complete(self) -> bool:
        return not self.incomplete_paths

    def to_dict(self) -> dict:
        return dict(asdict(self), complete=self.complete)


class _Stop(Exception):
    pass


def _nodes(e: Expr) -> int:
    return 1 + sum(_nodes(a) for a in e.args)


def expression_value(e: Expr, bindings: Mapping[str, int] | None = None) -> int:
    """Evaluate a summary expression using only declared entry/raw-read bindings.

    Missing inputs raise KeyError. Select evaluates only the selected arm, which
    preserves guarded division and conditional fresh-read requirements.
    """
    bindings = bindings or {}
    mask = (1 << e.bits) - 1
    if e.kind == 'constant':
        return int(e.value) & mask
    if e.kind == 'variable':
        return bindings[str(e.value)] & mask
    if e.kind == 'binary' and e.value in ('&&', '||'):
        left = expression_value(e.args[0], bindings)
        if (e.value == '&&' and not left) or (e.value == '||' and left):
            return int(bool(left))
        return int(bool(expression_value(e.args[1], bindings)))
    if e.kind == 'select':
        return expression_value(e.args[1 if expression_value(e.args[0], bindings) else 2], bindings) & mask
    a = [expression_value(v, bindings) for v in e.args]
    if e.kind == 'unary':
        result = {'!': lambda: int(not a[0]), '~': lambda: ~a[0], '-': lambda: -a[0]}[str(e.value)]()
    elif e.kind == 'binary':
        x, y = a
        if e.value in ('<<', '>>') and not 0 <= y < e.bits:
            raise ValueError('undefined shift')
        result = {'+': lambda: x + y, '-': lambda: x - y, '*': lambda: x * y,
                  '/': lambda: x // y, '%': lambda: x % y, '&': lambda: x & y,
                  '|': lambda: x | y, '^': lambda: x ^ y,
                  '<<': lambda: x << y, '>>': lambda: x >> y,
                  '==': lambda: int(x == y), '!=': lambda: int(x != y),
                  '>': lambda: int(x > y), '<': lambda: int(x < y),
                  '>=': lambda: int(x >= y), '<=': lambda: int(x <= y),
                  '&&': lambda: int(bool(x and y)), '||': lambda: int(bool(x or y))}[str(e.value)]()
    elif e.kind == 'intrinsic':
        if str(e.value) in ('u8', 'u16', 'u32', 'u64'):
            result = a[0] & ((1 << int(str(e.value)[1:])) - 1)
        elif e.value == 'rom_u32':
            result = a[1]
        elif e.value == 'scratch_lookup':
            result = bindings[f'entry.scratch[{a[0]}]']
        elif e.value == 'extract':
            x, low, bits = a
            if not 0 <= low < 32 or not 1 <= bits <= 32:
                raise ValueError('undefined extract')
            result = (x >> low) & ((1 << bits) - 1)
        elif e.value == 'insert':
            old, value, low, bits = a
            if not 0 <= low < 32 or not 1 <= bits <= 32 or low + bits > 32:
                raise ValueError('undefined insert')
            field = ((1 << bits) - 1) << low
            result = (old & ~field) | ((value << low) & field)
        elif e.value == 'ws_bit':
            if not 0 <= a[0] < 31:
                raise ValueError('undefined signed shift')
            result = 1 << a[0]
        else:
            raise ValueError('unsupported pure intrinsic ' + str(e.value))
    else:
        raise ValueError('unsupported expression ' + str(e.kind))
    return result & mask


@lru_cache(maxsize=16384)
def _integer(e: Expr) -> int | None:
    try:
        return expression_value(e)
    except KeyError:
        return None


@lru_cache(maxsize=16384)
def _known_bits(e: Expr) -> tuple[int, int]:
    """Conservative bit facts; masking a symbolic value can prove predicates."""
    mask = (1 << e.bits) - 1
    if e.kind == 'constant':
        return mask, int(e.value) & mask
    if e.kind == 'variable':
        return 0, 0
    facts = [_known_bits(a) for a in e.args]
    if e.kind == 'intrinsic':
        if e.value in ('u8', 'u16', 'u32', 'u64'):
            width = min(e.args[0].bits, int(str(e.value)[1:]), e.bits)
            low = (1 << width) - 1
            return ((facts[0][0] & low) | (mask ^ low)), facts[0][1] & low
        if e.value == 'extract':
            lo, size = map(_integer, e.args[1:])
            if lo is not None and size is not None:
                low = ((1 << size) - 1) & mask
                return ((facts[0][0] >> lo) & low) | (mask ^ low), (facts[0][1] >> lo) & low
        if e.value == 'insert':
            lo, size = map(_integer, e.args[2:])
            if lo is not None and size is not None:
                field = (((1 << size) - 1) << lo) & mask
                return ((facts[0][0] & ~field) | ((facts[1][0] << lo) & field)) & mask, ((facts[0][1] & ~field) | ((facts[1][1] << lo) & field)) & mask
        if e.value == 'rom_u32':
            return facts[1]
    if e.kind == 'binary':
        (am, av), (bm, bv) = facts
        if e.value == '&':
            known = (am & bm) | (am & ~av) | (bm & ~bv)
            return known & mask, av & bv & mask
        if e.value == '|':
            known = (am & bm) | (am & av) | (bm & bv)
            return known & mask, (av | bv) & mask
        if e.value == '^':
            return am & bm & mask, (av ^ bv) & am & bm & mask
        if e.value in ('==', '!=') and (av ^ bv) & am & bm:
            return mask, int(e.value == '!=')
    return 0, 0


@lru_cache(maxsize=16384)
def _simplify(e: Expr) -> Expr:
    if e.kind in ('constant', 'variable'):
        return e
    if e.kind == 'select':
        test = _simplify(e.args[0])
        known = _integer(test)
        if known is not None:
            return _simplify(e.args[1 if known else 2])
        yes, no = map(_simplify, e.args[1:])
        return yes if yes == no else replace(e, args=(test, yes, no))
    e = replace(e, args=tuple(_simplify(a) for a in e.args))
    if e.kind == 'intrinsic' and e.value in ('u8', 'u16', 'u32', 'u64'):
        arg = e.args[0]
        width = int(str(e.value)[1:])
        if arg.bits == e.bits == width:
            return arg
        if arg.kind == 'intrinsic' and arg.value in ('u8', 'u16', 'u32', 'u64') and width <= int(str(arg.value)[1:]):
            return _simplify(replace(e, args=arg.args))
    if e.kind == 'intrinsic' and e.value == 'insert':
        old, value, low, width = e.args
        lo, size = _integer(low), _integer(width)
        if lo == 0 and size == e.bits:
            return _simplify(intrinsic('u' + str(e.bits), value, bits=e.bits))
        if old.kind == 'intrinsic' and old.value == 'insert' and old.args[2:] == e.args[2:]:
            return _simplify(replace(e, args=(old.args[0], value, low, width)))
    if e.kind == 'intrinsic' and e.value == 'extract':
        arg, lo, size = e.args
        low, width = _integer(lo), _integer(size)
        if low is not None and width is not None and arg.kind == 'intrinsic' and arg.value == 'insert':
            old, value, dest, inserted = arg.args
            dest, inserted = _integer(dest), _integer(inserted)
            if dest is not None and inserted is not None:
                if low + width <= dest or low >= dest + inserted:
                    return _simplify(intrinsic('extract', old, lo, size, bits=e.bits))
                if dest <= low and low + width <= dest + inserted:
                    return _simplify(intrinsic('extract', value, constant(low - dest), size, bits=e.bits))
        if low == 0 and width == arg.bits:
            return _simplify(intrinsic('u' + str(e.bits), arg, bits=e.bits))
        if arg.kind == 'intrinsic' and arg.value == 'insert' and _integer(lo) == _integer(arg.args[2]) and _integer(size) == _integer(arg.args[3]):
            return _simplify(binary('&', arg.args[1], constant((1 << _integer(size)) - 1), e.bits))
    if e.kind == 'binary':
        a, b = e.args
        right = _integer(b)
        if right == 0 and e.value in ('+', '-', '|', '^', '<<', '>>') and a.bits == e.bits:
            return a
        if right == 0 and e.value in ('&', '*'):
            return constant(0, e.bits)
        if a == b and e.value in ('==', '>=', '<='):
            return constant(1, e.bits)
    if e.kind == 'intrinsic' and e.value == 'rom_u32':
        return e
    known, value = _known_bits(e)
    if known == (1 << e.bits) - 1:
        return constant(value, e.bits)
    try:
        value = _integer(e)
    except (ValueError, ZeroDivisionError):
        return e  # A select may guard undefined arithmetic on this arm.
    return constant(value, e.bits) if value is not None else e


def _negate(e: Expr) -> Expr:
    if e.kind == 'unary' and e.value == '!':
        return e.args[0]
    return _simplify(Expr('unary', '!', (e,), 1))


def _and(a: Expr, b: Expr) -> Expr:
    if _integer(a) == 1:
        return b
    if _integer(b) == 1:
        return a
    def terms(e: Expr) -> tuple[Expr, ...]:
        return (*terms(e.args[0]), *terms(e.args[1])) if e.kind == 'binary' and e.value == '&&' else (e,)
    existing = terms(a)
    if b in existing:
        return a
    if _negate(b) in existing or any(_negate(v) == b for v in existing):
        return constant(0, 1)
    return _simplify(binary('&&', a, b, 1))


@dataclass
class _Frame:
    function: Function
    base: int
    offset: int
    operation: int = 0
    values: dict[str, Expr] = field(default_factory=dict)
    workspace: dict[int, Expr] = field(default_factory=dict)
    call_path: tuple[tuple[int, int, int], ...] = ()
    return_target: Expr | None = None

    def clone(self) -> _Frame:
        return replace(self, values=dict(self.values), workspace=dict(self.workspace))


@dataclass
class _Path:
    frames: list[_Frame]
    context: dict[str, Expr]
    parameters: dict[int, Expr]
    condition: Expr = field(default_factory=lambda: constant(1, 1))
    effects: tuple[RoutineEffect, ...] = ()
    rom_reads: tuple[RomRead, ...] = ()
    occurrences: dict[tuple, int] = field(default_factory=dict)
    scratch: dict[int, Expr] = field(default_factory=dict)

    def clone(self) -> _Path:
        return replace(self, frames=[f.clone() for f in self.frames], context=dict(self.context),
                       parameters=dict(self.parameters), occurrences=dict(self.occurrences), scratch=dict(self.scratch))


class _Summarizer:
    def __init__(self, program, rom, limits, read_constraints=()) -> None:
        self.program, self.rom, self.limits = program, rom, limits
        self.read_constraints = read_constraints
        self.functions = {f.table['index']: f for f in program.functions}
        self.payloads = tuple((s['payload']['rom_offset'], s['payload']['size'], s['id'])
                              for f in program.functions for s in f.classified_spans
                              if s['classification'] == 'process_ds_container')
        self.image = Image(rom)
        self.data_regions = tuple((t['offset'], t['size'], f"data:{t['index']}")
                                  for t in self.image.tables if t['kind'] == 'data')
        self.loops = tuple(region for f in program.functions for region in _loop_regions(f))
        self.program_identity = (program.source_sha256, sha256(repr(program.functions).encode()).hexdigest())
        self.cache = {}
        self.applications = []
        self.active = ()
        self.methods = None
        self.sources = {}
        self.required = 0
        self.steps = 0
        self.dependencies = set()
        self.residuals = []
        self.source = None

    def integer(self, e: Expr, reason: str = 'unresolved address') -> int:
        value = _integer(e)
        if value is None:
            raise _Stop(reason)
        return value

    def bounded(self, e: Expr) -> Expr:
        try:
            if _nodes(e) > self.limits.expression_nodes:
                raise _Stop('expression budget exhausted')
            e = _simplify(e)
            oversized = _nodes(e) > self.limits.expression_nodes
        except RecursionError:
            raise _Stop('expression depth budget exhausted') from None
        if oversized:
            raise _Stop('expression budget exhausted')
        return e

    def rom_value(self, path, address, size, purpose, bounded: bool = False):
        if not 0 <= address <= len(self.rom) - size:
            raise _Stop('ROM bounds exceeded')
        containers = tuple(key for start, length, key in (*self.payloads, *self.data_regions) if start <= address < start + length)
        if bounded and not containers:
            raise _Stop('ROM address escapes bounded PROCESS_DS payload or data table')
        raw = self.rom[address:address + size]
        read = RomRead(self.source, self.program.source_sha256, address, size, raw.hex(),
                       int.from_bytes(raw, 'little'), containers, purpose)
        path.rom_reads += (read,)
        return intrinsic('rom_u32', constant(address), constant(read.value), bits=size * 8)

    def emit(self, path, kind, domain='', address=None, value=None, callee=None, base=None, method=None, method_instruction=None):
        frame = path.frames[-1]
        key = frame.call_path, self.source.table_index, self.source.table_offset
        occurrence = path.occurrences.get(key, 0)
        path.occurrences[key] = occurrence + 1
        effect = RoutineEffect(kind, self.source, frame.call_path, occurrence, domain,
                               address, value, callee, base, method, method_instruction)
        path.effects += (effect,)
        return effect

    def physical(self, path, kind, domain, address, value=None, method=None, method_instruction=None):
        physical = self.integer(address)
        if kind == 'read':
            effect = self.emit(path, 'read', domain, address, method=method, method_instruction=method_instruction)
            scope = '/'.join(f'{t}:{site}:{n}' for t, site, n in effect.call_path)
            result = variable(f'read.{scope}.t{self.source.table_index}+{self.source.table_offset:#x}.{effect.occurrence}.{domain}[{physical:#x}]')
            path.effects = path.effects[:-1] + (replace(effect, value=result),)
            for wanted_domain, wanted_address, mask, value in self.read_constraints:
                if wanted_domain == domain and wanted_address == physical:
                    return self.bounded(binary('|', binary('&', result, constant(0xffffffff ^ mask)), constant(value)))
            return result
        self.emit(path, 'write', domain, address, value, method=method, method_instruction=method_instruction)
        return constant(0)

    def iio_methods(self):
        if self.methods is not None:
            return self.methods
        image = Image(self.rom)
        table = next((t for t in image.tables if t['kind'] == 'data' and t['index'] == 23), None)
        if table is None:
            raise _Stop('IIO data table unavailable')
        raw = self.rom[table['offset']:table['offset'] + table['size']]
        methods, p = {}, 4
        lengths = (1, 2, 3, 3, 3, 3, 4, 4, 4, 3)
        while p < len(raw) and raw[p] == 1:
            if p + 2 > len(raw):
                raise _Stop('truncated IIO method header')
            start, number = p, raw[p + 1]
            p += 2
            records = []
            while p < len(raw) and raw[p] != 9:
                opcode = raw[p]
                if opcode >= len(lengths) or opcode == 1 or p + lengths[opcode] > len(raw):
                    raise _Stop('unsupported or truncated IIO operation')
                instruction = raw[p:p + lengths[opcode]]
                records.append((tuple(instruction), RawRange(table['offset'] + p, len(instruction), instruction.hex(), sha256(instruction).hexdigest())))
                p += lengths[opcode]
            if p + 3 > len(raw) or number in methods:
                raise _Stop('unterminated or duplicate IIO method')
            p += 3
            method_raw = raw[start:p]
            methods[number] = tuple(records), RawRange(table['offset'] + start, len(method_raw), method_raw.hex(), sha256(method_raw).hexdigest())
        self.methods = methods
        return methods

    def iio(self, path, method, index, attr, value):
        methods = self.iio_methods()
        if method not in methods:
            raise _Stop('IIO method unavailable')
        records, source = methods[method]
        temp = constant(0xcdcdcdcd)
        for record, instruction_source in records:
            self.steps += 1
            if self.steps > self.limits.steps:
                raise _Stop('step budget exhausted')
            opcode = record[0]
            if opcode == 0:
                continue
            if opcode in (2, 3):
                address = constant(record[1] | record[2] << 8)
                if opcode == 2:
                    temp = self.physical(path, 'read', 'MMIO', address, method=source, method_instruction=instruction_source)
                else:
                    self.physical(path, 'write', 'MMIO', address, temp, method=source, method_instruction=instruction_source)
                continue
            bits, low = record[1:3]
            if not 1 <= bits <= 32 or not 0 <= low < 32:
                raise _Stop('undefined IIO shift')
            mask = (1 << bits) - 1
            if opcode in (4, 5):
                temp = binary('&' if opcode == 4 else '|', temp,
                              constant((~(mask << low) if opcode == 4 else mask << low) & 0xffffffff))
            elif opcode in (6, 7, 8):
                dest = record[3]
                if not 0 <= dest < 32:
                    raise _Stop('undefined IIO destination shift')
                source_expr = {6: index, 7: attr, 8: value}[opcode]
                temp = binary('|', binary('&', temp, constant(~(mask << dest) & 0xffffffff)),
                              binary('<<', binary('&', binary('>>', source_expr, constant(low)), constant(mask)), constant(dest)))
            else:
                raise _Stop('unsupported IIO operation')
            temp = self.bounded(temp)
        return temp

    def evaluate(self, path, e):
        frame = path.frames[-1]
        if e.kind == 'constant':
            return e
        if e.kind == 'variable':
            name = str(e.value)
            if name.startswith('ctx.'):
                value = path.context[name[4:]]
            elif name == 'PS':
                value = constant(frame.base, e.bits)
            elif name == 'WS':
                value = constant(0, e.bits)
            elif name == 'PS_count':
                value = constant(self.limits.parameter_dwords - frame.base)
            elif name == 'scratch_size_bytes':
                value = constant(self.limits.scratch_dwords * 4)
            elif name == 'ctx':
                value = constant(0)
            else:
                if name not in frame.values:
                    raise _Stop('unresolved local ' + name)
                value = frame.values[name]
            if value.kind == 'variable' and str(value.value).startswith('entry.'):
                self.dependencies.add(str(value.value))
            return value
        if e.kind == 'select':
            test = self.evaluate(path, e.args[0])
            known = _integer(test)
            if known is not None:
                return self.evaluate(path, e.args[1 if known else 2])
            values, valid = [], []
            for guard, arm in ((test, e.args[1]), (_negate(test), e.args[2])):
                fork = path.clone()
                fork.condition = constant(1, 1)
                start = len(self.residuals)
                try:
                    value = self.evaluate(fork, arm)
                except _Stop as error:
                    if not str(error).startswith('undefined '):
                        raise
                    self.residuals.append(IncompletePath(fork.condition, str(error), self.source, fork.effects, fork.rom_reads))
                    fork.condition, value = constant(0, 1), constant(0, e.bits)
                if fork.effects != path.effects or fork.rom_reads != path.rom_reads:
                    raise _Stop('conditional expression has non-pure effects')
                self.residuals[start:] = [replace(r, condition=self.bounded(_and(_and(path.condition, guard), r.condition)))
                                          for r in self.residuals[start:]]
                values.append(value)
                valid.append(fork.condition)
            path.condition = self.bounded(_and(path.condition, Expr('select', '', (test, *valid), 1)))
            return self.bounded(replace(e, args=(test, *values)))
        args = tuple(self.evaluate(path, a) for a in e.args)
        if e.kind != 'intrinsic':
            return self.bounded(replace(e, args=args))
        name = str(e.value)
        if name in ('ps_read', 'ws_read'):
            index = self.integer(args[1], 'unresolved memory index')
            if name == 'ps_read':
                index += frame.base
                if not 0 <= index < self.limits.parameter_dwords:
                    raise _Stop('parameter storage bound exceeded')
                self.required = max(self.required, index + 1)
                result = path.parameters.get(index, variable(f'entry.PS[{index}]'))
                self.dependencies.update(_variables(result))
                return result
            if index >= frame.function.workspace_dwords:
                return constant(0xcdcdcdcd)
            return frame.workspace.get(index, constant(0))
        if name == 'fb_read':
            return self.scratch_read(path, args)
        if name == 'rom_read32le':
            return self.rom_value(path, self.integer(args[0], 'unresolved ROM address'), 4, name, bounded=True)
        if name == 'rom_data_table_offset':
            index = self.integer(args[0], 'unresolved data directory index')
            header = self.integer(self.rom_value(path, 0x48, 2, 'atom_header_pointer'))
            master = self.integer(self.rom_value(path, header + 32, 2, 'data_master_pointer'))
            if master == 0 or not 0 <= index < (int.from_bytes(self.rom[master:master + 2], 'little') - 4) // 2:
                raise _Stop('data directory index exceeds source-bounded directory')
            return self.rom_value(path, master + 4 + index * 2, 2, name)
        if name == 'reg_read':
            mode = self.integer(args[0], 'unresolved IO mode')
            if mode == 0:
                return self.physical(path, 'read', 'MMIO', args[1])
            if mode & 0x80:
                return self.iio(path, mode & 0x7f, args[1], args[2], constant(0))
            raise _Stop('unsupported IO mode')
        if name in ('pll_read', 'mc_read'):
            return self.physical(path, 'read', name.split('_')[0].upper(), args[0])
        if name in ('shl32', 'shr32'):
            self.shift_guard(path, args[1], 32, 'undefined shift count')
            return self.bounded(binary('<<' if name == 'shl32' else '>>', args[0], args[1]))
        if name == 'ws_bit':
            self.shift_guard(path, args[0], 31, 'undefined ws_bit count')
        if name not in ('u8', 'u16', 'u32', 'u64', 'extract', 'insert', 'ws_bit'):
            raise _Stop('unsupported intrinsic ' + name)
        return self.bounded(replace(e, args=args))

    def shift_guard(self, path: _Path, count: Expr, bound: int, reason: str) -> None:
        value = _integer(count)
        if value is not None:
            if not 0 <= value < bound:
                raise _Stop(reason)
            return
        known_mask, known_value = _known_bits(count)
        maximum = known_value | (((1 << count.bits) - 1) ^ known_mask)
        if maximum < bound:
            return
        valid = self.bounded(binary('<', count, constant(bound), 1))
        invalid = self.bounded(_and(path.condition, _negate(valid)))
        if _integer(invalid) != 0:
            self.residuals.append(IncompletePath(invalid, reason, self.source, path.effects, path.rom_reads))
        path.condition = self.bounded(_and(path.condition, valid))

    def operation(self, path, operation) -> None:
        frame = path.frames[-1]
        if operation.kind in ('assign', 'read'):
            value = self.evaluate(path, operation.value)
            target = operation.target
            value = self.bounded(intrinsic('u' + str(target.bits), value, bits=target.bits)) if target.bits != 1 else self.bounded(binary('&', value, constant(1), 1))
            if str(target.value).startswith('ctx.'):
                path.context[str(target.value)[4:]] = value
            else:
                frame.values[str(target.value)] = value
            return
        if operation.kind == 'noop':
            return
        if operation.kind == 'unlifted':
            raise _Stop('unsupported unlifted operation')
        args = tuple(self.evaluate(path, a) for a in operation.arguments)
        name = operation.name
        if operation.kind == 'call':
            if name != 'call_table':
                raise _Stop('unsupported call ' + name)
            callee = self.integer(args[0], 'unresolved callee')
            base = self.integer(args[2], 'unresolved parameter base')
            event = self.emit(path, 'call', callee=callee, base=base)
            if not 0 <= base <= self.limits.parameter_dwords:
                raise _Stop('callee parameter base exceeds storage bound')
            self.required = max(self.required, base)
            if callee not in self.functions:
                raise _Stop('unknown callee')
            if any(f.function.table['index'] == callee for f in path.frames):
                raise _Stop('recursive call')
            if len(self.active) >= self.limits.call_depth:
                raise _Stop('call depth budget exhausted')
            child = self.functions[callee]
            if not child.complete or not child.blocks:
                raise _Stop('incomplete lifted callee')
            if callee in self.active:
                raise _Stop('recursive call')
            raise _ApplyCall(callee, base, event, operation.target)
        if name == 'fb_write':
            self.scratch_write(path, args)
            return
        if name in ('ps_write', 'ws_write'):
            index = self.integer(args[1], 'unresolved memory write')
            if name == 'ps_write':
                index += frame.base
                if not 0 <= index < self.limits.parameter_dwords:
                    raise _Stop('parameter storage bound exceeded')
                self.required = max(self.required, index + 1)
                path.parameters[index] = args[-1]
            elif index < frame.function.workspace_dwords:
                frame.workspace[index] = args[-1]
            return
        if name == 'reg_write':
            mode = self.integer(args[0], 'unresolved IO mode')
            if mode == 0:
                address = self.integer(args[1])
                value = self.bounded(binary('<<', args[-1], constant(2))) if address == 0 else args[-1]
                self.physical(path, 'write', 'MMIO', args[1], value)
            elif mode & 0x80:
                self.iio(path, mode & 0xff, args[1], args[2], args[-1])
            else:
                raise _Stop('unsupported IO mode')
            return
        if name in ('pll_write', 'mc_write'):
            self.physical(path, 'write', name.split('_')[0].upper(), args[0], args[-1])
            return
        if name == 'abort_on_error':
            if self.integer(args[0], 'unresolved call status'):
                raise _Stop('callee failed')
            return
        if name in ('discard', 'delay_us', 'delay_ms', 'post_card', 'debug_output', 'beep'):
            self.emit(path, name, value=args[0] if args else None)
            return
        raise _Stop('unsupported operation ' + name)

    def scratch_location(self, args) -> tuple:
        base, index, size = args[:3]
        # Linux permits address == size, but that indexes beyond the backing
        # allocation. Keep that undefined boundary as a residual.
        byte = self.bounded(binary('+', intrinsic('u64', base, bits=64), binary('*', intrinsic('u64', index, bits=64), constant(4, 64), 64), 64))
        position = self.bounded(binary('+', binary('/', base, constant(4)), index))
        mathematical = _integer(byte)
        if mathematical is not None and mathematical > 0xffffffff:
            raise _Stop('scratch byte-address u32 wrap may admit out-of-range reference access')
        physical_byte = self.bounded(intrinsic('u32', byte))
        valid = self.bounded(binary('<=', physical_byte, size, 1))
        return position, valid

    def scratch_read(self, path, args):
        position, valid = self.scratch_location(args)
        index = _integer(position)
        if _integer(valid) == 0:
            return constant(0)
        if index is not None and not 0 <= index < self.limits.scratch_dwords:
            raise _Stop('Linux scratch guard admits out-of-range access')
        if index is None:
            raise _Stop('conditional scratch read has unresolved address/bounds')
        value = path.scratch.get(index, variable(f'entry.scratch[{index}]'))
        self.dependencies.update(_variables(value))
        return self.bounded(Expr('select', '', (valid, value, constant(0))))

    def scratch_write(self, path, args) -> None:
        position, valid = self.scratch_location(args)
        if _integer(valid) == 0:
            return
        index = _integer(position)
        self.emit(path, 'scratch_write', 'SCRATCH', binary('*', position, constant(4)), args[-1])
        path.effects = path.effects[:-1] + (replace(path.effects[-1], guard=valid),)
        if index is None:
            path.scratch.clear()
            raise _Stop('conditional scratch write has unresolved alias; scratch state invalidated')
        if not 0 <= index < self.limits.scratch_dwords:
            raise _Stop('Linux scratch guard admits out-of-range access')
        old = path.scratch.get(index, variable(f'entry.scratch[{index}]'))
        path.scratch[index] = self.bounded(Expr('select', '', (valid, args[-1], old)))

    def assume(self, path: _Path, guard: Expr) -> None:
        """Refine equality fields only under the edge's already-recorded guard."""
        if guard.kind == 'unary' and guard.value == '!':
            child = guard.args[0]
            if child.kind == 'binary' and child.value == '!=':
                guard = replace(child, value='==')
        if guard.kind != 'binary' or guard.value != '==':
            return
        left, right = guard.args
        if _integer(left) is not None:
            left, right = right, left
        if _integer(right) is None:
            return
        root, replacement = left, right
        if left.kind == 'intrinsic' and left.value == 'extract':
            root, low, width = left.args
            replacement = intrinsic('insert', root, right, low, width, bits=root.bits)
        if root.kind == 'constant':
            return
        def rewrite(e: Expr) -> Expr:
            if e == root:
                return replacement
            return self.bounded(replace(e, args=tuple(rewrite(a) for a in e.args)))
        path.context = {k: rewrite(v) for k, v in path.context.items()}
        path.parameters = {k: rewrite(v) for k, v in path.parameters.items()}
        for frame in path.frames:
            frame.values = {k: rewrite(v) for k, v in frame.values.items()}
            frame.workspace = {k: rewrite(v) for k, v in frame.workspace.items()}

    def polling(self, path, block, incomplete):
        start = len(self.residuals)
        try:
            return self._polling(path, block, incomplete)
        finally:
            del self.residuals[start:]

    def _polling(self, path, block, incomplete) -> bool:
        residual_start = len(self.residuals)
        frame = path.frames[-1]
        region = next((r for r in self.loops if r.table_index == frame.function.table['index'] and r.header == block.offset), None)
        if region is None or len(region.members) > 8 or not region.exits:
            return False
        blocks = {b.offset: b for b in frame.function.blocks}
        members = set(region.members)
        changed = {str(o.target.value) for n in members for o in blocks[n].operations if o.target is not None}
        allowed_effects = ('delay_us', 'delay_ms', 'post_card', 'debug_output', 'beep', 'discard')
        for n in members:
            for o in blocks[n].operations:
                if o.kind not in ('assign', 'read', 'noop', 'write', 'effect'):
                    return False
                if o.kind == 'write' and o.name not in ('reg_write', 'pll_write', 'mc_write'):
                    return False
                if o.kind == 'effect' and o.name not in allowed_effects:
                    return False
            if blocks[n].terminator.kind not in ('goto', 'branch'):
                return False
        before = len(path.effects)
        work = [(path.clone(), block.offset, set(), frozenset(), constant(1, 1))]
        variants = []
        while work:
            if len(work) + len(variants) > min(self.limits.paths, 64):
                return False
            probe, offset, assigned, visited, guard = work.pop()
            if offset in visited:
                return False  # Nested cycle needs its own recurrence.
            current = blocks[offset]
            assigned = set(assigned)
            for o in current.operations:
                expressions = (o.value,) if o.value is not None else o.arguments
                used = {v for e in expressions for v in _variables(e)}
                if (used & changed) - assigned:
                    return False
                self.steps += 1
                if self.steps > self.limits.steps:
                    raise _Stop('step budget exhausted')
                self.source = o.source
                self.sources[(o.source.table_index, o.source.table_offset)] = o.source
                self.operation(probe, o)
                if o.target is not None:
                    assigned.add(str(o.target.value))
            term = current.terminator
            if term.kind == 'branch':
                if (_variables(term.condition) & changed) - assigned:
                    return False
                test = self.evaluate(probe, term.condition)
                branches = ((test, term.targets[0]), (_negate(test), term.targets[1]))
            else:
                branches = ((constant(1, 1), term.targets[0]),)
            for edge, target in branches:
                condition = self.bounded(_and(guard, edge))
                if _integer(condition) == 0:
                    continue
                if target == block.offset or target not in members:
                    if target != block.offset and changed - assigned:
                        return False  # Exit must not retain a previous iteration's mutable value.
                    variants.append((LoopIteration(condition, probe.effects[before:], target == block.offset), probe, target))
                else:
                    work.append((probe.clone(), target, assigned, visited | {offset}, condition))
        if len(self.residuals) != residual_start:
            return False
        exits = [(v, p, t) for v, p, t in variants if not v.repeat]
        repeats = [(v, p, t) for v, p, t in variants if v.repeat]
        if not repeats or not exits or len({t for _, _, t in exits}) != 1:
            return False
        if any(not any(e.kind == 'read' for e in v.effects) for v, _, _ in repeats):
            return False
        path.rom_reads += tuple(dict.fromkeys(r for _, p, _ in variants for r in p.rom_reads[len(path.rom_reads):]))
        def merge(values):
            result = values[-1][1]
            for condition, value in reversed(values[:-1]):
                result = self.bounded(Expr('select', '', (condition, value, result), value.bits))
            return result
        for name in path.context:
            path.context[name] = merge([(v.condition, p.context[name]) for v, p, _ in exits])
        for name in {n for _, p, _ in exits for n in p.frames[-1].values}:
            if all(name in p.frames[-1].values for _, p, _ in exits):
                frame.values[name] = merge([(v.condition, p.frames[-1].values[name]) for v, p, _ in exits])
        identity = '/'.join(f'{t}:{site}:{n}' for t, site, n in frame.call_path)
        identity += f'/t{frame.function.table["index"]}+{block.offset:#x}'
        terminated = variable('loop.done.' + identity, 1)
        source = next((blocks[n].terminator.source for n in region.members if blocks[n].terminator.source is not None), None)
        if source is None:
            return False
        self.source = source
        self.sources[(source.table_index, source.table_offset)] = source
        repeat = constant(0, 1)
        for v, _, _ in repeats:
            repeat = self.bounded(binary('||', repeat, v.condition, 1))
        loop = PollingLoop(identity, source, variants[0][0].effects, repeat, _negate(repeat), terminated,
                           tuple(sorted(path.context.items())), iterations=tuple(v for v, _, _ in variants))
        self.emit(path, 'loop', value=terminated)
        path.effects = path.effects[:-1] + (replace(path.effects[-1], loop=loop),)
        incomplete.append(IncompletePath(self.bounded(_and(path.condition, _negate(terminated))),
                          'polling loop may repeat forever; no readiness assumption', source, path.effects, path.rom_reads))
        path.condition = self.bounded(_and(path.condition, terminated))
        frame.offset = exits[0][2]
        frame.operation = 0
        return True

    def apply_call(self, path, call) -> tuple:
        frame = path.frames[-1]
        substitutions = {}
        original = {}
        original_expressions = {}
        def canonical(e):
            value = _integer(e)
            if value is not None:
                return constant(value, e.bits)
            if e not in substitutions:
                new = variable('contract.input.' + str(len(substitutions)), e.bits)
                original[str(new.value)] = e
                known, value = _known_bits(e)
                result = new
                if known:
                    result = self.bounded(binary('|', binary('&', new, constant(((1 << e.bits) - 1) ^ known, e.bits), e.bits), constant(value, e.bits), e.bits))
                substitutions[e] = result
                original_expressions[result] = e
            return substitutions[e]
        parameters = {i - call.base: canonical(v) for i, v in sorted(path.parameters.items()) if i >= call.base}
        context = {k: canonical(v) for k, v in sorted(path.context.items())}
        scratch = {i: canonical(v) for i, v in sorted(path.scratch.items())}
        limits = replace(self.limits, parameter_dwords=self.limits.parameter_dwords - call.base)
        key = (self.program_identity, self.read_constraints, call.callee, tuple(parameters.items()), tuple(context.items()), tuple(scratch.items()), limits, self.active)
        hit = key in self.cache
        if not hit:
            if len(self.cache) >= self.limits.contracts:
                raise _Stop('callee contract cache budget exhausted')
            child = _Summarizer(self.program, self.rom, limits, self.read_constraints)
            child.cache = self.cache
            child.active = (*self.active, call.callee)
            returned, residuals = child.run(call.callee, parameters, context, scratch)
            self.steps += child.steps
            if self.steps > self.limits.steps:
                raise _Stop('step budget exhausted')
            self.sources.update(child.sources)
            self.applications.extend(child.applications)
            self.cache[key] = (returned, residuals, child.required, child.dependencies)
        returned, residuals, required, dependencies = self.cache[key]
        self.required = max(self.required, call.base + required)
        scope = frame.call_path + ((frame.function.table['index'], call.event.source.table_offset, call.event.occurrence),)
        prefix = '/'.join(f'{t}:{site}:{n}' for t, site, n in scope)
        def expression(e):
            if e in original_expressions:
                return original_expressions[e]
            if e.kind == 'variable':
                name = str(e.value)
                if name in original:
                    return original[name]
                if name.startswith('entry.PS['):
                    index = int(name[9:-1]) + call.base
                    return path.parameters.get(index, variable(f'entry.PS[{index}]', e.bits))
                if name.startswith('entry.scratch['):
                    index = int(name[14:-1])
                    return path.scratch.get(index, e)
                if name.startswith(('read.', 'loop.done.')):
                    return variable(('read.' if name.startswith('read.') else 'loop.done.') + prefix + '/' + name.removeprefix('read.').removeprefix('loop.done.'), e.bits)
                return e
            return self.bounded(replace(e, args=tuple(expression(a) for a in e.args)))
        def effect(e):
            loop = e.loop
            if loop is not None:
                loop = replace(loop, identity=prefix + '/' + loop.identity,
                    body=tuple(effect(v) for v in loop.body), repeat_condition=expression(loop.repeat_condition),
                    exit_condition=expression(loop.exit_condition), terminated=expression(loop.terminated),
                    context=tuple((k, expression(v)) for k, v in loop.context),
                    iterations=tuple(replace(i, condition=expression(i.condition), effects=tuple(effect(v) for v in i.effects)) for i in loop.iterations))
            return replace(e, call_path=scope + e.call_path,
                address=expression(e.address) if e.address is not None else None,
                value=expression(e.value) if e.value is not None else None,
                parameter_base=e.parameter_base + call.base if e.parameter_base is not None else None, loop=loop,
                guard=expression(e.guard) if e.guard is not None else None)
        self.applications.append(CallApplication(call.event.source, call.callee, call.base, hit, len(returned), len(residuals)))
        alternatives, incomplete = [], []
        for result in returned:
            fork = path.clone()
            fork.condition = self.bounded(_and(path.condition, expression(result.condition)))
            fork.parameters.update((i + call.base, expression(v)) for i, v in result.parameters)
            fork.context.update((k, expression(v)) for k, v in result.context)
            fork.scratch.update((i, expression(v)) for i, v in result.scratch)
            fork.effects += tuple(effect(e) for e in result.effects)
            fork.rom_reads += result.rom_reads
            if call.target is not None:
                fork.frames[-1].values[str(call.target.value)] = constant(0)
            alternatives.append(fork)
        for result in residuals:
            incomplete.append(IncompletePath(self.bounded(_and(path.condition, expression(result.condition))), result.reason,
                result.source, path.effects + tuple(effect(e) for e in result.effects), path.rom_reads + result.rom_reads))
        return alternatives, incomplete

    def reconverge(self, path, block, test):
        start = len(self.residuals)
        success = False
        try:
            success = self._reconverge(path, block, test)
            return success
        finally:
            if not success:
                del self.residuals[start:]

    def _reconverge(self, path, block, test) -> bool:
        blocks = {b.offset: b for b in path.frames[-1].function.blocks}
        def reachable(start):
            distance, pending = {}, [(start, 0)]
            while pending:
                node, depth = pending.pop(0)
                if node in distance or depth > 8 or node == block.offset:
                    continue
                distance[node] = depth
                if node in blocks:
                    pending.extend((n, depth + 1) for n in blocks[node].terminator.targets)
            return distance
        left, right = map(reachable, block.terminator.targets)
        candidates = sorted(left.keys() & right.keys(), key=lambda n: (max(left[n], right[n]), left[n] + right[n]))
        if not candidates:
            return False
        join = candidates[0]
        reached, pending, effects = [], [], []
        residual_start = len(self.residuals)
        for guard, target in ((test, block.terminator.targets[0]), (_negate(test), block.terminator.targets[1])):
            fork = path.clone()
            fork.condition = guard
            self.assume(fork, guard)
            pending.append((fork, target, (block.offset,)))
        try:
            while pending:
                fork, offset, visited = pending.pop()
                if offset == join:
                    reached.append(fork)
                    continue
                if offset in visited or len(visited) > 8 or len(pending) + len(reached) > 8:
                    return False
                current = blocks[offset]
                for operation in current.operations:
                    if operation.kind == 'call':
                        return False
                    self.steps += 1
                    if self.steps > self.limits.steps:
                        raise _Stop('step budget exhausted')
                    self.source = operation.source
                    self.sources[(self.source.table_index, self.source.table_offset)] = self.source
                    before = len(fork.effects)
                    self.operation(fork, operation)
                    for effect in fork.effects[before:]:
                        guard = fork.condition if effect.guard is None else _and(fork.condition, effect.guard)
                        effects.append(replace(effect, guard=self.bounded(guard)))
                term = current.terminator
                self.source = term.source
                if term.kind == 'goto':
                    branches = [(constant(1, 1), term.targets[0])]
                elif term.kind == 'branch':
                    condition = self.evaluate(fork, term.condition)
                    branches = [(condition, term.targets[0]), (_negate(condition), term.targets[1])]
                else:
                    return False
                for guard, target in branches:
                    if _integer(guard) == 0:
                        continue
                    next_path = fork.clone()
                    next_path.condition = self.bounded(_and(fork.condition, guard))
                    self.assume(next_path, guard)
                    pending.append((next_path, target, (*visited, offset)))
        except (_Stop, ValueError, ZeroDivisionError, KeyError):
            return False
        if not reached or len(self.residuals) != residual_start:
            return False
        def choice(values):
            value = values[-1]
            for route, other in reversed(list(zip(reached[:-1], values[:-1]))):
                value = self.bounded(Expr('select', '', (route.condition, other, value), value.bits))
            return value
        def merge(attribute, default) -> dict:
            maps = [getattr(route, attribute) for route in reached]
            keys = set().union(*(m.keys() for m in maps))
            return {k: choice([m.get(k, default(k)) for m in maps]) for k in keys}
        path.context = merge('context', lambda k: path.context[k])
        path.parameters = merge('parameters', lambda k: variable(f'entry.PS[{k}]'))
        path.scratch = merge('scratch', lambda k: variable(f'entry.scratch[{k}]'))
        frame = path.frames[-1]
        frames = [route.frames[-1] for route in reached]
        frame.values = {k: choice([f.values[k] for f in frames]) for k in set.intersection(*(set(f.values) for f in frames))}
        frame.workspace = {k: choice([f.workspace.get(k, constant(0)) for f in frames]) for k in set().union(*(f.workspace for f in frames))}
        path.effects += tuple(effects)
        for route in reached:
            path.rom_reads += tuple(r for r in route.rom_reads if r not in path.rom_reads)
            for key, count in route.occurrences.items():
                path.occurrences[key] = max(path.occurrences.get(key, 0), count)
        frame.offset, frame.operation = join, 0
        return True

    def run(self, entry: int, parameters: Mapping[int, Expr], context: Mapping[str, Expr],
            scratch: Mapping[int, Expr] | None = None
            ) -> tuple[tuple[ReturningPath, ...], tuple[IncompletePath, ...]]:
        function = self.functions[entry]
        initial = _Path([_Frame(function, 0, function.blocks[0].offset if function.blocks else 6)],
                        {k: context.get(k, variable('entry.ctx.' + k, bits)) for k, bits in CONTEXT_BITS.items()},
                        dict(parameters), scratch=dict(scratch or {}))
        queue, returned, incomplete = [initial], [], []
        if not function.complete or not function.blocks:
            return (), (IncompletePath(initial.condition, 'incomplete lifted entry', None, (), ()),)
        created = 1
        while queue:
            path = queue.pop()
            try:
                while path.frames:
                    self.steps += 1
                    if self.steps > self.limits.steps:
                        raise _Stop('step budget exhausted')
                    frame = path.frames[-1]
                    block = next((b for b in frame.function.blocks if b.offset == frame.offset), None)
                    if block is None:
                        raise _Stop('invalid control-flow target')
                    if frame.operation == 0 and self.polling(path, block, incomplete):
                        continue
                    if frame.operation < len(block.operations):
                        operation = block.operations[frame.operation]
                        frame.operation += 1
                        self.source = operation.source
                        self.sources[(self.source.table_index, self.source.table_offset)] = self.source
                        try:
                            self.operation(path, operation)
                        except _ApplyCall as call:
                            alternatives, residuals = self.apply_call(path, call)
                            incomplete.extend(residuals)
                            if not alternatives:
                                break
                            for fork in alternatives[1:]:
                                if created >= self.limits.paths:
                                    incomplete.append(IncompletePath(fork.condition, 'path budget exhausted', self.source, fork.effects, fork.rom_reads))
                                else:
                                    queue.append(fork)
                                    created += 1
                            path = alternatives[0]
                        continue
                    term = block.terminator
                    self.source = term.source
                    if term.source:
                        self.sources[(term.source.table_index, term.source.table_offset)] = term.source
                    if term.kind == 'return':
                        if len(path.frames) == 1:
                            returned.append(ReturningPath(path.condition, tuple(sorted(path.parameters.items())),
                                tuple(sorted(path.context.items())), tuple(frame.workspace.get(i, constant(0)) for i in range(frame.function.workspace_dwords)),
                                path.effects, path.rom_reads, term.source, tuple(sorted(path.scratch.items()))))
                            break
                        child = path.frames.pop()
                        if child.return_target:
                            path.frames[-1].values[str(child.return_target.value)] = constant(0)
                        continue
                    branches = []
                    if term.kind == 'goto':
                        branches = [(constant(1, 1), term.targets[0])]
                    elif term.kind == 'branch':
                        test = self.evaluate(path, term.condition)
                        if _integer(test) is None and self.reconverge(path, block, test):
                            continue
                        branches = [(test, term.targets[0]), (_negate(test), term.targets[1])]
                    elif term.kind == 'switch':
                        test = self.evaluate(path, term.condition)
                        default = constant(1, 1)
                        for value, target in term.cases:
                            guard = self.bounded(binary('==', test, constant(value), 1))
                            branches.append((guard, target))
                            default = _and(default, _negate(guard))
                        branches.append((default, term.targets[-1]))
                    else:
                        raise _Stop('invalid control-flow terminator')
                    feasible = [(guard, target) for guard, target in branches if _integer(guard) != 0]
                    if not feasible:
                        break
                    for guard, target in feasible[1:]:
                        fork = path.clone()
                        fork.condition = self.bounded(_and(fork.condition, guard))
                        self.assume(fork, guard)
                        fork.frames[-1].offset, fork.frames[-1].operation = target, 0
                        if created >= self.limits.paths:
                            incomplete.append(IncompletePath(fork.condition, 'path budget exhausted', self.source, fork.effects, fork.rom_reads))
                        else:
                            created += 1
                            queue.append(fork)
                    guard, target = feasible[0]
                    path.condition = self.bounded(_and(path.condition, guard))
                    self.assume(path, guard)
                    frame.offset, frame.operation = target, 0
            except _Stop as error:
                incomplete.append(IncompletePath(path.condition, str(error), self.source, path.effects, path.rom_reads))
            except (ValueError, ZeroDivisionError) as error:
                incomplete.append(IncompletePath(path.condition, 'undefined expression: ' + str(error), self.source, path.effects, path.rom_reads))
        return tuple(returned), tuple(incomplete + self.residuals)


class _ApplyCall(Exception):
    def __init__(self, callee, base, event, target) -> None:
        self.callee, self.base, self.event, self.target = callee, base, event, target


def _loop_regions(function: Function) -> tuple[LoopRegion, ...]:
    """Natural loops from dominance/back edges, independent of byte layout."""
    blocks = {b.offset: b for b in function.blocks}
    if not blocks:
        return ()
    predecessors = {offset: set() for offset in blocks}
    for block in blocks.values():
        for target in (*block.terminator.targets, *(t for _, t in block.terminator.cases)):
            if target in predecessors:
                predecessors[target].add(block.offset)
    entry = function.blocks[0].offset
    dom = {n: ({n} if n == entry else set(blocks)) for n in blocks}
    for _ in range(len(blocks) + 1):
        updated = {n: ({n} if n == entry else {n} | (set.intersection(*(dom[p] for p in predecessors[n])) if predecessors[n] else set())) for n in blocks}
        if updated == dom:
            break
        dom = updated
    regions = {}
    for tail, block in blocks.items():
        for header in block.terminator.targets:
            if header not in dom[tail]:
                continue
            members, queue = {header, tail}, [tail] if tail != header else []
            while queue:
                current = queue.pop()
                for pred in predecessors[current] - members:
                    members.add(pred)
                    queue.append(pred)
            regions.setdefault(header, set()).update(members)
    return tuple(LoopRegion(function.table['index'], header, tuple(sorted(members)),
        tuple(sorted({t for n in members for t in blocks[n].terminator.targets if t not in members})))
        for header, members in sorted(regions.items()))


def _variables(e: Expr) -> set[str]:
    if e.kind == 'variable':
        return {str(e.value)}
    return {v for a in e.args for v in _variables(a)}


def _validate_program_sources(program: Program, rom: bytes) -> None:
    image = Image(rom)
    tables = {table['index']: table for table in image.tables if table['kind'] == 'command'}
    seen = set()
    for function in program.functions:
        table = function.table
        index = table.get('index')
        actual = tables.get(index)
        if index in seen or actual is None or any(table.get(key) != actual[key] for key in
                ('kind', 'index', 'offset', 'size', 'format', 'revision')):
            raise ValueError('IR command directory metadata differs from supplied ROM')
        seen.add(index)
        start, size = actual['offset'], actual['size']
        header = rom[start:start + 6]
        if size < 6 or function.workspace_dwords != header[4] or function.parameter_bytes != (header[5] & 127):
            raise ValueError('IR function header metadata differs from supplied ROM')
        instruction_sources = {source.table_offset: source for source in function.instructions}
        if len(instruction_sources) != len(function.instructions):
            raise ValueError('IR instruction source locations are duplicated')
        sources = [*function.instructions,
                   *(s for b in function.blocks for s in b.instructions),
                   *(o.source for b in function.blocks for o in b.operations),
                   *(b.terminator.source for b in function.blocks if b.terminator.source)]
        for source in sources:
            if instruction_sources.get(source.table_offset) != source:
                raise ValueError('IR operation source differs from its full instruction source')
            if (source.table_index != index or source.table_offset < 6 or source.size <= 0 or
                    source.table_offset + source.size > size or
                    source.rom_offset != start + source.table_offset):
                raise ValueError('IR source location is outside its command table')
            raw = rom[source.rom_offset:source.rom_offset + source.size]
            if raw.hex() != source.raw or len(raw) != source.size:
                raise ValueError('IR source bytes differ from supplied ROM')
        master = image.u16(image.header + 30)
        count = (image.u16(master) - 4) // 2 if master else 0
        for operation in (o for b in function.blocks for o in b.operations):
            if operation.kind == 'noop' and operation.name == 'absent_table_call':
                raw = bytes.fromhex(operation.source.raw)
                if len(raw) != 2 or raw[0] != 0x52 or raw[1] >= count or image.u16(master + 4 + raw[1] * 2):
                    raise ValueError('absent-table call is not backed by a zero command-directory entry')
        for span in function.classified_spans:
            offset, length = span.get('offset', -1), span.get('size', -1)
            if (span.get('table_index') != index or offset < 6 or length < 3 or offset + length > size or
                    span.get('rom_offset') != start + offset):
                raise ValueError('IR data span location is outside its command table')
            raw = rom[start + offset:start + offset + length]
            if raw.hex() != span.get('raw'):
                raise ValueError('IR data span differs from supplied ROM')
            if span.get('classification') == 'process_ds_container':
                payload = span.get('payload', {})
                if (raw[0] != 0x7a or int.from_bytes(raw[1:3], 'little') != length - 3 or
                        span.get('id') != f't{index}+{offset:#x}' or
                        payload.get('offset') != offset + 3 or payload.get('rom_offset') != start + offset + 3 or
                        payload.get('size') != length - 3 or payload.get('raw') != raw[3:].hex()):
                    raise ValueError('IR PROCESS_DS framing or payload metadata differs from supplied ROM')


def summarize_routine(program: Program, rom: bytes, entry: int, *,
                      entry_parameters: Mapping[int, int | Expr] | None = None,
                      entry_context: Mapping[str, int | Expr] | None = None,
                      limits: SummaryLimits = SummaryLimits(),
                      entry_scratch: Mapping[int, int | Expr] | None = None,
                      read_constraints: Mapping[tuple[str, int], tuple[int, int] | int] | None = None) -> RoutineSummary:
    """Summarize any lifted entry and its callees without consulting templates.

    Parameters/context specialize the entry and are recorded verbatim.
    """
    if sha256(rom).hexdigest() != program.source_sha256:
        raise ValueError('IR program ROM SHA256 differs from supplied image')
    if any(type(value) is not int or value <= 0 for value in asdict(limits).values()):
        raise ValueError('summary limits must be finite positive integers')
    if entry not in {f.table['index'] for f in program.functions}:
        raise ValueError('summary entry is not lifted')
    if set(entry_context or {}) - CONTEXT_BITS.keys():
        raise ValueError('unknown summary entry context')
    _validate_program_sources(program, rom)
    parameters = {k: v if isinstance(v, Expr) else constant(v) for k, v in (entry_parameters or {}).items()}
    if any(not 0 <= k < limits.parameter_dwords for k in parameters):
        raise ValueError('entry parameter index exceeds storage bound')
    context = {k: v if isinstance(v, Expr) else constant(v, CONTEXT_BITS[k]) for k, v in (entry_context or {}).items()}
    constraints = []
    for (domain, address), fact in sorted((read_constraints or {}).items()):
        mask, value = (0xffffffff, fact) if isinstance(fact, int) else fact
        if domain not in ('MMIO', 'PLL', 'MC') or not 0 <= address <= 0xffffffff or not 0 <= mask <= 0xffffffff or not 0 <= value <= 0xffffffff or value & ~mask:
            raise ValueError('invalid declared physical-read constraint')
        constraints.append((domain, address, mask, value))
    analysis = _Summarizer(program, rom, limits, tuple(constraints))
    analysis.required = max(parameters, default=-1) + 1
    scratch = {k: v if isinstance(v, Expr) else constant(v) for k, v in (entry_scratch or {}).items()}
    if any(not 0 <= k < limits.scratch_dwords for k in scratch):
        raise ValueError('entry scratch index exceeds storage bound')
    for expression in (*parameters.values(), *context.values(), *scratch.values()):
        try:
            if _nodes(expression) > limits.expression_nodes:
                raise ValueError('entry expression budget exhausted')
        except RecursionError:
            raise ValueError('entry expression depth budget exhausted') from None
    analysis.active = (entry,)
    returned, incomplete = analysis.run(entry, parameters, context, scratch)
    dependencies = set(analysis.dependencies)
    for path in returned:
        for expression in [path.condition, *dict(path.parameters).values(), *dict(path.context).values(), *path.workspace, *dict(path.scratch).values()]:
            dependencies.update(v for v in _variables(expression) if v.startswith('entry.'))
    for path in incomplete:
        dependencies.update(v for v in _variables(path.condition) if v.startswith('entry.'))
    return RoutineSummary(entry, program.source_sha256, tuple(sorted(parameters.items())), tuple(sorted(context.items())),
                          tuple(sorted(dependencies)), analysis.required, returned, incomplete,
                          tuple(analysis.sources[k] for k in sorted(analysis.sources)), limits,
                          tuple(analysis.applications), tuple(r for r in analysis.loops if r.table_index in {entry, *(v.table_index for v in analysis.sources.values())}), tuple(sorted(scratch.items())), tuple(MemoryRegion(key, start, size, rom[start:start + size].hex(), sha256(rom[start:start + size]).hexdigest(), program.source_sha256) for start, size, key in (*analysis.payloads, *analysis.data_regions)), tuple(constraints))


def render_summary(summary):
    from .atom_decompile import render_expression
    show = render_expression
    lines = [f'/* IR-derived routine summary table {summary.table_index}; {len(summary.returning_paths)} returning paths; '
             f'{len(summary.incomplete_paths)} incomplete paths; PS_count >= {summary.required_parameter_dwords}.',
             ' * Independent of audited-template summaries; guards are disjunctive alternatives.',
             f' * Source ROM SHA256 {summary.source_sha256}.']
    for index, value in summary.entry_parameters:
        lines.append(f' * Entry PS[{index}] = {show(value)}')
    for name, value in summary.entry_context:
        lines.append(f' * Entry ctx.{name} = {show(value)}')

    def source_ref(source) -> str:
        return f't{source.table_index}+{source.table_offset:#x} ROM {source.rom_offset:#x}+{source.size} [{source.raw}]'

    def effects(path) -> None:
        for index, effect in enumerate(path.effects):
            detail = effect.kind
            if effect.address is not None:
                detail += f' {effect.domain}[{show(effect.address)}]'
            if effect.value is not None:
                detail += ' = ' + show(effect.value)
            if effect.guard is not None:
                detail += ' when ' + show(effect.guard)
            if effect.loop is not None:
                loop = effect.loop
                detail += f' repeat {loop.identity}; repeat when {show(loop.repeat_condition)}; exit when {show(loop.exit_condition)}; termination is conditional'
                for body_index, item in enumerate(loop.body):
                    lines.append(f' *     Repeat-body effect {body_index}: {item.kind} {item.domain}[{show(item.address) if item.address is not None else None}] = {show(item.value) if item.value is not None else None}; fresh reads per iteration; source {source_ref(item.source)}')
            if effect.kind == 'call':
                detail += f' table {effect.callee}, PS base {effect.parameter_base}'
            detail += f'; identity {effect.identity}; source {source_ref(effect.source)}'
            for label, raw in (('IIO method', effect.method_source), ('IIO instruction', effect.method_instruction)):
                if raw:
                    detail += f'; {label} ROM {raw.rom_offset:#x}+{raw.size} [{raw.raw}], SHA256 {raw.sha256}'
            lines.append(f' *   Effect {index}: {detail}')
        for read in path.rom_reads:
            lines.append(f' *   {read.purpose} ROM {read.rom_offset:#x}+{read.size} [{read.raw}] = {read.value:#x}; '
                         f'containers {read.containers}; source {source_ref(read.source)}')

    for domain, address, mask, value in summary.read_constraints:
        lines.append(f' * Declared query precondition: every {domain}[{address:#x}] read & {mask:#x} == {value:#x}; each raw read remains fresh.')
    for application in summary.call_applications:
        lines.append(f' * Applied callee contract {application.callee} at {source_ref(application.source)}; PS base {application.parameter_base}; cache hit {application.cache_hit}; {application.returning_paths} returns, {application.incomplete_paths} residuals.')
    for region in summary.memory_regions:
        lines.append(f' * Source-bounded ROM region {region.identity}: {region.rom_offset:#x}+{region.size}; SHA256 {region.sha256}; {region.tail_policy}')
    for path in summary.returning_paths:
        lines.append(' * Returning when ' + show(path.condition))
        for index, value in path.parameters:
            lines.append(f' *   PS[{index}] = {show(value)}')
        for name, value in path.context:
            lines.append(f' *   ctx.{name} = {show(value)}')
        for index, value in enumerate(path.workspace):
            lines.append(f' *   WS[{index}] = {show(value)}')
        for index, value in path.scratch:
            lines.append(f' *   scratch[{index}] = {show(value)}')
        if path.return_source:
            lines.append(' *   Return source ' + source_ref(path.return_source))
        effects(path)
    for path in summary.incomplete_paths:
        lines.append(' * Incomplete when ' + show(path.condition) + ': ' + path.reason)
        if path.source:
            lines.append(' *   Stop source ' + source_ref(path.source))
        effects(path)
    return '\n'.join(lines + [' */'])
