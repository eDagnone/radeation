"""Read-only semantic decompiler for ATOM command tables.

Run ``python3 -m radeation_cli.atom_decompile BIOS.rom --format text``.
The reusable API is decompile_rom(), lift_table(), render_program(), and
validate_function(). Unknown bytes are retained without treating them as code.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
from typing import Literal, NamedTuple, TYPE_CHECKING

from .atom_disasm import _TABLE_NAMES, describe_span, disassemble_rom, disassemble_table
from .atom_ir import (BasicBlock, Expr, Function, Operation, Program, Source,
                      Terminator, binary, constant, intrinsic, variable)
from .binary import BiosError, Image
from .atom_rom_data import CODE_SPANS, classify_spans

if TYPE_CHECKING:
    from .atom_routine_summary import SummaryLimits


_SPECIAL_WS = {0x40: ('quotient', 32), 0x41: ('remainder', 32),
               0x42: ('data_block', 16), 0x43: ('shift', 8),
               0x46: ('fb_base', 32), 0x47: ('io_attr', 16),
               0x48: ('reg_block', 16)}
_BINARY = {'ADD': '+', 'SUB': '-', 'AND': '&', 'OR': '|', 'XOR': '^'}
_CONTROL = {'JUMP', 'SWITCH', 'EOT'}
_CONTRACT = [
    'uN(x) truncates to N unsigned bits; all 32-bit arithmetic wraps modulo 2^32. '
    'extract(x,lo,n) = (x >> lo) & (2^n-1); insert(old,x,lo,n) preserves all '
    'bits outside that field. shl32/shr32 truncate x to u32 and require 0 <= n < 32; '
    'other counts retain the Linux C undefined-shift behavior, never masked counts.',
    'ws_bit(n) models the signed C expression 1 << n; n >= 31 is undefined in '
    'the reference interpreter and is not assigned a fabricated value.',
    'Each read statement executes once in order, including discarded CLEAR reads. '
    'REG/PLL/MC accesses are volatile; no value is retained across reads or calls. '
    'PS and WS are little-endian dwords. PS is the current caller-provided view; '
    'WS is freshly zeroed per invocation. ps_read/ws_read return 0xcdcdcdcd outside '
    'the supplied count; out-of-range writes do nothing, as in Linux.',
    'reg_read(mode,index,attr) uses a dword register index, already including '
    'ctx.reg_block. Mode 0 calls card.reg_read; PCI/SYSIO or invalid/missing '
    'IIO methods return 0. reg_write(mode,index,attr,x) calls card.reg_write in '
    'mode 0, with u32(x << 2) at index 0 and x otherwise. PCI/SYSIO writes do nothing.',
    'For IIO mode & 0x80, reg_read executes ROM IIO[mode & 0x7f] with index and '
    'data=0; reg_write executes IIO[mode & 0xff] with index and data=x. The '
    'temporary starts at 0xcdcdcdcd. IIO READ/WRITE call physical MMIO read/write; '
    'CLEAR/SET clear/set the specified field; MOVE_INDEX/MOVE_DATA/MOVE_ATTR insert '
    'the specified source field; NOP does nothing and END returns the temporary. '
    'Missing methods read 0 or ignore writes. These intrinsics preserve all '
    'ordered physical accesses within the ROM method.',
    'pll_read/pll_write and mc_read/mc_write call the corresponding card callbacks. '
    'fb_read/fb_write use scratch[floor(fb_base/4)+index]; if fb_base+4*index > '
    'scratch_size_bytes reads return 0 and writes do nothing, using the Linux guard. '
    'rom_read32le reads four bytes at the absolute ROM address.',
    'A table call shares ctx and PS storage, passes PS + floor(caller_parameter_bytes/4) '
    'and the remaining PS_count, and allocates its own zeroed WS. Absent directory '
    'entries are skipped. abort_on_error propagates a failing callee as in Linux. '
    'ctx flags and context fields persist through calls. Calls do not reset ctx.',
    'Standalone entry uses the caller ctx. Linux public execute_table resets '
    'data_block, reg_block, fb_base, quotient, remainder to 0 and io_mode to MMIO; '
    'shift, io_attr and flags remain inherited. This output does not infer a final '
    'hardware state. Caller bounds, allocation failure and the Linux jump watchdog '
    'are interpreter execution policies, not optimized away bytecode operations.',
    'delay_ms/us wait for the encoded interval. post_card/debug_output are Linux '
    'debug output; beep emits the Linux diagnostic. NOP and skipped PROCESS_DS '
    'payload have no execution effect. rom_data_table_offset reads the raw u16 '
    'directory slot, including 0 for absent entries. Out-of-ROM reads are invalid '
    'interpreter executions, not fabricated constants.',
]


def _ctx(name: str, bits: int = 32) -> Expr:
    return variable('ctx.' + name, bits)


def _cast(value: Expr, bits: int = 32) -> Expr:
    return intrinsic('u' + str(bits), value, bits=bits)


def _extract(value: Expr, operand: dict) -> Expr:
    if operand['bits'] == 32 and operand['low'] == 0:
        return value
    return intrinsic('extract', value, constant(operand['low']), constant(operand['bits']))


class _Lifter:
    def __init__(self, table: dict, raw: bytes, present: set[int]) -> None:
        self.table, self.raw, self.present = table, raw, present
        self.operations: list[Operation] = []
        self.source: Source | None = None
        self.serial = 0
        self.flag_expressions: dict[tuple[int, str], Expr] = {}

    def emit(self, kind: Literal['assign', 'read', 'write', 'call', 'effect', 'noop', 'unlifted'],
             *, target: Expr | None = None, value: Expr | None = None,
             arguments: Iterable[Expr] = (), name: str = '', volatile: bool = False,
             details: dict | None = None) -> None:
        self.operations.append(Operation(kind, self.source, target, value,
                                         tuple(arguments), name, volatile, details or {}))

    def temporary(self, value: Expr, *, read: bool = False, volatile: bool = False, stem: str = 't') -> Expr:
        self.serial += 1
        target = variable(f'{stem}_{self.source.table_offset:04x}_{self.serial}', value.bits)
        self.emit('read' if read else 'assign', target=target, value=value, volatile=volatile)
        return target

    def read_full(self, operand: dict) -> Expr:
        space, index = operand['space'], operand['value']
        i = constant(index)
        if space == 'IMM':
            return i
        if space == 'WS' and index in _SPECIAL_WS:
            name, bits = _SPECIAL_WS[index]
            value = _ctx(name, bits)
        elif space == 'WS' and index in (0x44, 0x45):
            value = intrinsic('ws_bit', _ctx('shift', 8))
            if index == 0x45:
                value = Expr('unary', '~', (value,))
        elif space == 'REG':
            value = intrinsic('reg_read', _ctx('io_mode'),
                              binary('+', _ctx('reg_block', 16), i), _ctx('io_attr', 16))
        elif space == 'ID':
            value = intrinsic('rom_read32le', binary('+', _ctx('data_block', 16), i))
        elif space == 'PS':
            value = intrinsic('ps_read', variable('PS'), i, variable('PS_count'))
        elif space == 'WS':
            value = intrinsic('ws_read', variable('WS'), i, constant(self.raw[4]))
        elif space == 'FB':
            value = intrinsic('fb_read', _ctx('fb_base'), i, variable('scratch_size_bytes'))
        elif space in ('PLL', 'MC'):
            value = intrinsic(space.lower() + '_read', i)
        else:
            raise BiosError(f'unsupported source space {space}')
        return self.temporary(value, read=True, volatile=space in ('REG', 'PLL', 'MC'), stem='r')

    def read(self, operand: dict) -> Expr:
        return _extract(self.read_full(operand), operand)

    def write(self, operand: dict, value: Expr, saved: Expr | None) -> None:
        space, index = operand['space'], operand['value']
        if operand['bits'] != 32:
            if saved is None:
                raise BiosError('partial destination has no saved full value')
            value = intrinsic('insert', saved, value, constant(operand['low']),
                              constant(operand['bits']))
        value = _cast(value)
        i = constant(index)
        if space == 'WS' and index in _SPECIAL_WS:
            name, bits = _SPECIAL_WS[index]
            self.emit('assign', target=_ctx(name, bits), value=_cast(value, bits))
        elif space == 'WS' and index in (0x44, 0x45):
            self.emit('effect', name='discard', arguments=(value,),
                      details={'reason': 'derived WS mask is read-only'})
        elif space == 'REG':
            self.emit('write', name='reg_write', arguments=(
                _ctx('io_mode'), binary('+', _ctx('reg_block', 16), i),
                _ctx('io_attr', 16), value), volatile=True)
        elif space in ('PS', 'WS'):
            count = variable('PS_count') if space == 'PS' else constant(self.raw[4])
            self.emit('write', name=space.lower() + '_write',
                      arguments=(variable(space), i, count, value))
        elif space == 'FB':
            self.emit('write', name='fb_write', arguments=(
                _ctx('fb_base'), i, variable('scratch_size_bytes'), value))
        elif space in ('PLL', 'MC'):
            self.emit('write', name=space.lower() + '_write', arguments=(i, value), volatile=True)
        else:
            raise BiosError(f'unsupported destination space {space}')

    def lift(self, instruction: dict, source: Source) -> list[Operation]:
        self.operations, self.source, self.serial = [], source, 0
        name, args = instruction['name'], instruction['operands']
        if name in _BINARY or name in {'MOVE', 'MASK', 'CLEAR', 'SHIFT_LEFT',
                'SHIFT_RIGHT', 'SHL', 'SHR', 'MUL', 'DIV', 'MUL32', 'DIV32',
                'COMPARE', 'TEST'}:
            dst = args[0]
            # MOVE only skips the destination read when *source* alignment is dword.
            need_old = name != 'MOVE' or args[-1]['bits'] != 32
            saved = self.read_full(dst) if need_old else None
            left = _extract(saved, dst) if saved is not None else None
            right = self.read(args[-1]) if name != 'CLEAR' else constant(0)
            if name in _BINARY:
                value = binary(_BINARY[name], left, right)
            elif name == 'MOVE' or name == 'CLEAR':
                value = right
            elif name == 'MASK':
                value = binary('|', binary('&', left, constant(args[1]['value'])), right)
            elif name in ('SHIFT_LEFT', 'SHIFT_RIGHT', 'SHL', 'SHR'):
                value = intrinsic('shl32' if name in ('SHIFT_LEFT', 'SHL') else 'shr32',
                                  saved if name in ('SHL', 'SHR') else left, _cast(right, 8))
                if name in ('SHL', 'SHR'):
                    value = _extract(value, dst)
            elif name in ('COMPARE', 'TEST'):
                left = self.temporary(left, stem='lhs')
                right = self.temporary(right, stem='rhs')
                equal = binary('==', binary('&', left, right), constant(0), 1) if name == 'TEST' else binary('==', left, right, 1)
                self.emit('assign', target=_ctx('equal', 1), value=equal)
                self.flag_expressions[(source.table_offset, 'equal')] = equal
                if name == 'COMPARE':
                    above = binary('>', left, right, 1)
                    self.emit('assign', target=_ctx('above', 1), value=above)
                    self.flag_expressions[(source.table_offset, 'above')] = above
                return self.operations
            elif name in ('MUL', 'MUL32'):
                product = self.temporary(binary('*', _cast(left, 64), _cast(right, 64), 64), stem='product')
                self.emit('assign', target=_ctx('quotient'), value=_cast(product))
                if name == 'MUL32':
                    self.emit('assign', target=_ctx('remainder'), value=_cast(binary('>>', product, constant(32), 64)))
                return self.operations
            else:
                if name == 'DIV32':
                    numerator = binary('|', binary('<<', _cast(_ctx('remainder'), 64), constant(32), 64), _cast(left, 64), 64)
                    quotient = Expr('select', '?', (binary('==', right, constant(0), 1),
                                    constant(0, 64), binary('/', numerator, _cast(right, 64), 64)), 64)
                    quotient = self.temporary(quotient, stem='quotient64')
                    self.emit('assign', target=_ctx('quotient'), value=_cast(quotient))
                    # Linux DIV32 stores the upper quotient, not the division remainder.
                    self.emit('assign', target=_ctx('remainder'), value=_cast(binary('>>', quotient, constant(32), 64)))
                else:
                    quotient = Expr('select', '?', (binary('==', right, constant(0), 1),
                                    constant(0), binary('/', left, right)))
                    remainder = Expr('select', '?', (binary('==', right, constant(0), 1),
                                     constant(0), binary('%', left, right)))
                    quotient = self.temporary(quotient, stem='quotient')
                    remainder = self.temporary(remainder, stem='remainder')
                    self.emit('assign', target=_ctx('quotient'), value=quotient)
                    self.emit('assign', target=_ctx('remainder'), value=remainder)
                return self.operations
            self.write(dst, value, saved)
        elif name == 'SET_FB_BASE':
            self.emit('assign', target=_ctx('fb_base'), value=self.read(args[0]))
        elif name == 'SET_REG_BLOCK':
            self.emit('assign', target=_ctx('reg_block', 16), value=constant(args[0]['value'], 16))
        elif name.startswith('SET_PORT_'):
            mode = (0 if args[0]['value'] == 0 else 0x80 | args[0]['value']) if name == 'SET_PORT_ATI' else (1 if name == 'SET_PORT_PCI' else 2)
            self.emit('assign', target=_ctx('io_mode'), value=constant(mode))
        elif name == 'SET_DATA_BLOCK':
            index = args[0]['value']
            value = (constant(0, 16) if index == 0 else constant(self.table['offset'], 16)
                     if index == 255 else intrinsic('rom_data_table_offset', constant(index), bits=16))
            self.emit('assign', target=_ctx('data_block', 16), value=value)
        elif name == 'CALL_TABLE':
            index = instruction['call_table']
            shift = (self.raw[5] & 0x7f) // 4
            if index in self.present:
                status = variable(f'status_{source.table_offset:04x}')
                self.emit('call', target=status, name='call_table', arguments=(
                    constant(index), variable('ctx'), binary('+', variable('PS', 64), constant(shift), 64),
                    binary('-', variable('PS_count'), constant(shift))),
                    details={'callee': index, 'present': True, 'parameter_shift_dwords': shift,
                             'fresh_callee_workspace': True})
                self.emit('effect', name='abort_on_error', arguments=(status,))
            else:
                self.emit('noop', name='absent_table_call', details={'callee': index, 'present': False})
        elif name in ('DELAY_MS', 'DELAY_US', 'POST_CARD', 'DEBUG', 'BEEP'):
            intr = {'POST_CARD': 'post_card', 'DEBUG': 'debug_output'}.get(name, name.lower())
            self.emit('effect', name=intr, arguments=tuple(constant(a['value']) for a in args))
        elif name in ('NOP', 'PROCESS_DS'):
            self.emit('noop', name='skip_payload' if name == 'PROCESS_DS' else 'nop',
                      details=dict(instruction.get('payload', {})))
        elif name == 'SWITCH':
            self.temporary(self.read(args[0]), stem='switch')
        elif name not in _CONTROL:
            raise BiosError(f'no semantic lowering for {name}')
        return self.operations


def _source(instruction: dict, table: dict) -> Source:
    return Source(table['index'], instruction['offset'], table['offset'] + instruction['offset'],
                  instruction['size'], instruction['raw'], tuple(instruction['successors']))


def _condition(name: str, equal: Expr | None = None, above: Expr | None = None) -> Expr:
    equal = equal or _ctx('equal', 1)
    above = above or _ctx('above', 1)
    both = binary('||', above, equal, 1)
    return {'EQUAL': equal, 'NOT_EQUAL': Expr('unary', '!', (equal,), 1),
            'ABOVE': above, 'BELOW_OR_EQUAL': Expr('unary', '!', (above,), 1),
            'ABOVE_OR_EQUAL': both, 'BELOW': Expr('unary', '!', (both,), 1)}[name]


def _recover_flags(blocks: list[BasicBlock], instructions: dict[int, dict],
                   expressions: dict[tuple[int, str], Expr]) -> None:
    """Unique reaching definitions only. Calls conservatively clobber both flags."""
    predecessors = defaultdict(set)
    for block in blocks:
        for target in block.terminator.targets:
            predecessors[target].add(block.offset)
    outgoing = {b.offset: {'equal': set(), 'above': set()} for b in blocks}
    incoming = {}
    changed = True
    while changed:
        changed = False
        for block in blocks:
            state = {flag: ({None} if block.offset == 6 else set()) |
                     set().union(*(outgoing[p][flag] for p in predecessors[block.offset]))
                     for flag in ('equal', 'above')}
            incoming[block.offset] = {flag: set(value) for flag, value in state.items()}
            for source in block.instructions:
                instruction = instructions[source.table_offset]
                if instruction['name'] in ('COMPARE', 'TEST'):
                    state['equal'] = {source.table_offset}
                    if instruction['name'] == 'COMPARE':
                        state['above'] = {source.table_offset}
                elif instruction['name'] == 'CALL_TABLE' and instruction.get('call_present', True):
                    state = {'equal': {None}, 'above': {None}}
            if state != outgoing[block.offset]:
                changed = True
                outgoing[block.offset] = state
    for block in blocks:
        term = block.terminator
        if term.kind != 'branch':
            continue
        state = outgoing[block.offset]
        resolved = {}
        for flag in ('equal', 'above'):
            if len(state[flag]) == 1:
                definition = next(iter(state[flag]))
                if definition is not None:
                    resolved[flag] = expressions.get((definition, flag))
        instruction = instructions[term.source.table_offset]
        block.terminator = Terminator('branch', term.targets,
            _condition(instruction['condition'], **resolved), source=term.source)


def _cases(instruction: dict) -> tuple[tuple[int, int], ...]:
    return tuple((case['value'], case['target']) for case in instruction.get('cases', ()))


def _split_blocks(records: dict[int, dict]) -> Iterator[tuple[list[dict], str, tuple[int, ...]]]:
    """Yield each basic block's instructions with its terminator kind and targets."""
    leaders = {6}
    for instruction in records.values():
        if instruction['name'] in _CONTROL:
            leaders.update(instruction['successors'])
    remaining = set(records)
    for start in sorted(records):
        if start not in remaining:
            continue
        offset, members = start, []
        while True:
            remaining.remove(offset)
            instruction = records[offset]
            members.append(instruction)
            name, following = instruction['name'], offset + instruction['size']
            if name == 'EOT':
                yield members, 'return', ()
            elif name == 'JUMP':
                if instruction['condition'] == 'ALWAYS':
                    yield members, 'goto', (instruction['target'],)
                else:
                    yield members, 'branch', (instruction['target'], following)
            elif name == 'SWITCH':
                yield members, 'switch', (*(c['target'] for c in instruction['cases']), following)
            elif following in leaders or following not in remaining:
                yield members, 'goto' if following in records else 'invalid', (following,)
            else:
                offset = following
                continue
            break


def lift_table(raw: bytes, table: dict | None = None, *, report: dict | None = None,
               present_tables: set[int] | None = None) -> Function:
    """Lift a six-byte-header command table without reading hardware or executing calls."""
    table = table or dict(index=0, offset=0, size=len(raw), format=raw[2] if len(raw) > 2 else 0,
                          revision=raw[3] if len(raw) > 3 else 0)
    report = report if report is not None else disassemble_table(raw)
    records = {i['offset']: i for i in report['instructions']}
    present = present_tables if present_tables is not None else {table['index']}
    for instruction in records.values():
        if instruction['name'] == 'CALL_TABLE':
            instruction['call_present'] = instruction['call_table'] in present
    sources = {offset: _source(instruction, table) for offset, instruction in records.items()}
    errors = [dict(e, rom_offset=table['offset'] + e['offset']) for e in report['errors']]
    for instruction in records.values():
        for target in instruction['successors']:
            if target not in records:
                error = dict(offset=instruction['offset'], target=target,
                             rom_offset=table['offset'] + instruction['offset'],
                             reason='successor is not a decoded instruction boundary')
                if error not in errors:
                    errors.append(error)
    lifter = _Lifter(table, raw, present)
    blocks, unlifted, embedded = [], [], []
    for members, kind, targets in _split_blocks(records):
        operations = []
        for instruction in members:
            offset = instruction['offset']
            source = sources[offset]
            try:
                operations.extend(lifter.lift(instruction, source))
            except (BiosError, KeyError, ValueError) as error:
                unlifted.append(dict(offset=offset, rom_offset=source.rom_offset,
                                     size=source.size, raw=source.raw, reason=str(error)))
                operations.append(Operation('unlifted', source, name=str(error)))
            if 'payload' in instruction:
                payload = instruction['payload']
                embedded.append(dict(payload, rom_offset=table['offset'] + payload['offset'],
                                     raw=raw[payload['offset']:payload['offset'] + payload['size']].hex(),
                                     classification='skipped_embedded_data'))
        condition = (_condition(instruction['condition']) if kind == 'branch'
                     else operations[-1].target if kind == 'switch' else None)
        blocks.append(BasicBlock(members[0]['offset'], operations,
            Terminator(kind, targets, condition, _cases(instruction),
                       source if instruction['name'] in _CONTROL else None),
            tuple(sources[i['offset']] for i in members)))
    _recover_flags(blocks, records, lifter.flag_expressions)
    classified, unknown = classify_spans(raw, table, report)
    function = Function(dict(table), report.get('name', table.get('name', f"command_{table['index']}")),
                        raw[4] if len(raw) >= 6 else 0, raw[5] & 0x7f if len(raw) >= 6 else 0,
                        blocks, tuple(sources[k] for k in sorted(sources)), unknown, embedded,
                        errors, unlifted, classified_spans=classified)
    function.errors.extend(validate_function(function))
    function.coverage = dict(source_instructions=len(sources),
        lifted_instructions=len(sources) - len({u['offset'] for u in unlifted}),
        decode_errors=len(report['errors']), unknown_bytes=sum(s['size'] for s in unknown),
        embedded_data_bytes=sum(s['size'] for s in embedded), goto_fallbacks=0,
        classified_data_bytes=sum(s['size'] for s in classified
                                  if not s['reachable'] and s['classification'] not in CODE_SPANS),
        unreachable_code_bytes=sum(s['size'] for s in classified if s['classification'] in CODE_SPANS))
    return function


def validate_function(function: Function) -> list[dict]:
    """Check ownership, source maps and every decoded local control-flow edge."""
    errors = []
    expected = {s.table_offset: s for s in function.instructions}
    blocks = {b.offset: b for b in function.blocks}
    owned = []
    spans = set()
    for block in function.blocks:
        if not block.instructions or block.instructions[0].table_offset != block.offset:
            errors.append(dict(offset=block.offset, reason='block entry/source mismatch'))
            continue
        offsets = {s.table_offset for s in block.instructions}
        for operation in block.operations:
            if operation.source.table_offset not in offsets or expected.get(operation.source.table_offset) != operation.source:
                errors.append(dict(offset=block.offset, reason='operation has an invalid source map'))
        represented = {op.source.table_offset for op in block.operations}
        if block.terminator.source:
            represented.add(block.terminator.source.table_offset)
        for n, source in enumerate(block.instructions):
            owned.append(source.table_offset)
            if expected.get(source.table_offset) != source:
                errors.append(dict(offset=source.table_offset, reason='instruction source map changed'))
            extent = set(range(source.table_offset, source.table_offset + source.size))
            if extent & spans:
                errors.append(dict(offset=source.table_offset, reason='overlapping instruction source spans'))
            spans |= extent
            if source.table_offset not in represented:
                errors.append(dict(offset=source.table_offset, reason='instruction has no semantic representation'))
            actual = ((block.instructions[n + 1].table_offset,) if n + 1 < len(block.instructions)
                      else block.terminator.targets)
            if set(actual) != set(source.successors):
                errors.append(dict(offset=source.table_offset, reason='IR control edges differ from decoded edges'))
        for target in block.terminator.targets:
            if target not in blocks:
                errors.append(dict(offset=block.offset, target=target, reason='terminator targets an invalid block'))
    if len(owned) != len(set(owned)) or set(owned) != set(expected):
        errors.append(dict(offset=0, reason='instruction coverage is not one-to-one'))
    for span in function.unknown_spans:
        if spans & set(range(span['offset'], span['offset'] + span['size'])):
            errors.append(dict(offset=span['offset'], reason='unknown bytes overlap claimed code'))
    return errors


@dataclass(frozen=True)
class RenderRegion:
    kind: str
    header: BasicBlock
    arms: tuple[BasicBlock, ...] = ()
    join: int | None = None
    repeat_true: bool = True

    @property
    def blocks(self) -> tuple[BasicBlock, ...]:
        return (self.header,) + self.arms


def structure_function(function: Function) -> list[RenderRegion]:
    """Recover single-entry diamonds and one- or two-block natural loops.

    Other blocks retain labels and explicit transfers, including irreducible CFGs.
    No instruction or volatile expression is moved across a block boundary.
    """
    return _regions(function.blocks)


def _regions(blocks: list[BasicBlock]) -> list[RenderRegion]:
    by_offset = {b.offset: b for b in blocks}
    predecessors = defaultdict(set)
    for block in blocks:
        for target in block.terminator.targets:
            predecessors[target].add(block.offset)
    regions, consumed = [], set()
    for block in blocks:
        if block.offset in consumed:
            continue
        term = block.terminator
        if term.kind == 'goto' and term.targets == (block.offset,):
            region = RenderRegion('forever', block)
        elif term.kind == 'branch' and term.targets.count(block.offset) == 1:
            repeat_true = term.targets[0] == block.offset
            region = RenderRegion('loop', block, join=term.targets[1 if repeat_true else 0],
                                  repeat_true=repeat_true)
        elif term.kind == 'branch' and len(set(term.targets)) == 2:
            arms = tuple(by_offset[t] for t in term.targets if t in by_offset)
            loop_body = next((a for a in arms if a.offset != block.offset and a.offset not in consumed
                and predecessors[a.offset] == {block.offset} and a.terminator.kind == 'goto'
                and a.terminator.targets == (block.offset,)), None)
            if loop_body is not None:
                repeat_true = term.targets[0] == loop_body.offset
                region = RenderRegion('while', block, (loop_body,),
                    term.targets[1 if repeat_true else 0], repeat_true)
            elif (len(arms) == 2 and all(a.offset > block.offset and a.offset not in consumed
                    and predecessors[a.offset] == {block.offset}
                    and a.terminator.kind == 'goto' and len(a.terminator.targets) == 1 for a in arms)
                    and arms[0].terminator.targets == arms[1].terminator.targets
                    and arms[0].terminator.targets[0] not in {block.offset, *(a.offset for a in arms)}):
                region = RenderRegion('diamond', block, arms, arms[0].terminator.targets[0])
            else:
                region = RenderRegion('block', block)
        else:
            region = RenderRegion('block', block)
        regions.append(region)
        consumed.update(b.offset for b in region.blocks)
    return regions


def _goto_count(region: RenderRegion) -> int:
    """How many goto statements render_function() writes for a region."""
    term = region.header.terminator
    if region.kind != 'block':
        return 0 if region.kind == 'forever' else 1
    if term.kind == 'switch':
        return len({value for value, _ in term.cases}) + 1
    return {'goto': 1, 'branch': 2}.get(term.kind, 0)


class TableSurvey(NamedTuple):
    """What decoding establishes about a command table, whatever its place in the ROM.

    Every offset is relative to the table. The masks hold one bit per table byte.
    """
    decode_errors: int
    instructions: int
    gotos: int
    calls: tuple[tuple[int, int], ...]     # instruction offset, called table
    literals: tuple[tuple, ...]            # instruction offset, name, destination, operand offset, operand size
    starts: int
    decoded: int
    unknown: int
    classified: int
    payload: int
    unreachable: int


class RomSurvey(NamedTuple):
    complete: bool
    coverage: dict[str, int]
    tables: list[tuple[dict, str, TableSurvey]]


def _mask(spans: Iterable[dict]) -> int:
    mask = 0
    for span in spans:
        mask |= ((1 << span['size']) - 1) << span['offset']
    return mask


# Reads only the table's own bytes, so an edited image reuses every table it did not change.
@lru_cache(maxsize=256)
def survey_table(raw: bytes) -> TableSurvey:
    """Decode one table and measure what lift_table() and render_function() would report.

    Every instruction that decodes also lifts, and a decoded successor is always a block,
    so a table is complete exactly when decoding reported no error.
    """
    try:
        report = disassemble_table(raw)
    except BiosError:
        return TableSurvey(1, 0, 0, (), (), 0, 0, 0, 0, 0, 0)
    instructions = report['instructions']
    blocks = [BasicBlock(members[0]['offset'], [], Terminator(kind, targets, cases=_cases(members[-1])), ())
              for members, kind, targets in _split_blocks({i['offset']: i for i in instructions})]
    literals = []
    for instruction in instructions:
        name, operands = instruction['name'], instruction['operands']
        if name in ('DELAY_MS', 'DELAY_US') or name == 'MOVE' and operands[-1]['space'] == 'IMM':
            literals.append((instruction['offset'], name,
                             None if name != 'MOVE' else (operands[0]['space'], operands[0]['value']),
                             operands[-1]['encoded_offset'], operands[-1]['encoded_size']))
    classified, unknown = classify_spans(raw, dict(index=0, offset=0), report)
    return TableSurvey(
        len(report['errors']), len(instructions), sum(map(_goto_count, _regions(blocks))),
        tuple((i['offset'], i['call_table']) for i in instructions if 'call_table' in i), tuple(literals),
        sum(1 << i['offset'] for i in instructions), _mask(instructions), _mask(unknown),
        _mask(s for s in classified if not s['reachable'] and s['classification'] not in CODE_SPANS),
        _mask(s['payload'] for s in classified if 'payload' in s),
        _mask(s for s in classified if s['classification'] in CODE_SPANS))


def survey_rom(data: bytes) -> RomSurvey:
    """Return the status, coverage and literals of decompile_rom() without building its IR."""
    image = Image(data)
    tables = []
    starts = decoded = unknown = classified = payload = unreachable = 0
    for table in image.tables:
        if table['kind'] != 'command':
            continue
        index, offset = table['index'], table['offset']
        survey = survey_table(image.span(offset, table['size']))
        _check_calls(image, index, survey.calls)
        tables.append((table, _TABLE_NAMES.get(index, f'command_{index}'), survey))
        # Tables may share bytes; count each ROM byte once.
        starts |= survey.starts << offset
        decoded |= survey.decoded << offset
        unknown |= survey.unknown << offset
        classified |= survey.classified << offset
        payload |= survey.payload << offset
        unreachable |= survey.unreachable << offset
    unreachable &= ~decoded
    classified &= ~(decoded | unreachable)
    unknown &= ~(classified | decoded | unreachable)
    surveys = [survey for _, _, survey in tables]
    errors = sum(survey.decode_errors for survey in surveys)
    return RomSurvey(not errors, dict(classified_data_bytes=classified.bit_count(),
        unreachable_code_bytes=unreachable.bit_count(),
        undecoded_payload_bytes=payload.bit_count(),
        source_instructions=starts.bit_count(), lifted_instructions=starts.bit_count(),
        decode_errors=errors, unknown_bytes=unknown.bit_count(),
        goto_fallbacks=sum(survey.gotos for survey in surveys), functions=len(tables),
        logical_table_instructions=sum(survey.instructions for survey in surveys),
        unlifted_instructions=0), tables)


def _check_calls(image: Image, index: int, calls: Iterable[tuple[int, int]]) -> None:
    master = image.u16(image.header + 30)
    count = (image.u16(master) - 4) // 2
    for offset, callee in calls:
        if callee >= count:
            raise BiosError(f'command table {index} at +{offset:#x} calls index {callee} '
                            f'outside command directory of {count} entries')


def validate_render_plan(function: Function, regions: list[RenderRegion]) -> list[str]:
    """Independently reconstruct the graph of the selected structured constructs."""
    errors, emitted, transfers = [], [], {}
    for region in regions:
        header = region.header
        emitted.extend(b.offset for b in region.blocks)
        if region.kind == 'diamond':
            if len(region.arms) != 2 or region.join is None:
                errors.append('malformed diamond render region')
                continue
            transfers[header.offset] = tuple(b.offset for b in region.arms)
            transfers.update((b.offset, (region.join,)) for b in region.arms)
        elif region.kind == 'loop':
            transfers[header.offset] = ((header.offset, region.join) if region.repeat_true
                                        else (region.join, header.offset))
        elif region.kind == 'while':
            if len(region.arms) != 1 or region.join is None:
                errors.append('malformed while render region')
                continue
            body = region.arms[0]
            transfers[header.offset] = ((body.offset, region.join) if region.repeat_true
                                        else (region.join, body.offset))
            transfers[body.offset] = (header.offset,)
        elif region.kind == 'forever':
            transfers[header.offset] = (header.offset,)
        elif region.kind == 'block':
            transfers[header.offset] = header.terminator.targets
        else:
            errors.append(f'unknown render region {region.kind}')
    if len(emitted) != len(set(emitted)) or set(emitted) != {b.offset for b in function.blocks}:
        errors.append('render plan does not own each block exactly once')
    for block in function.blocks:
        if transfers.get(block.offset) != block.terminator.targets:
            errors.append(f'rendered control transfer differs at +{block.offset:#x}')
    return errors


def _render_plan(function: Function) -> list[RenderRegion]:
    regions = structure_function(function)
    problems = validate_render_plan(function, regions)
    if problems:
        raise BiosError('; '.join(problems))
    return regions


def render_expression(expression: Expr) -> str:
    """Render a pure expression. Intrinsic reads occur only in explicit read operations."""
    if expression.kind == 'constant':
        return hex(expression.value)
    if expression.kind == 'variable':
        return str(expression.value)
    if expression.kind == 'intrinsic':
        return f"{expression.value}({', '.join(render_expression(a) for a in expression.args)})"
    if expression.kind == 'binary':
        left, right = (render_expression(a) for a in expression.args)
        value = f'({left} {expression.value} {right})'
        if expression.bits == 32 and expression.value in ('+', '-', '*', '<<'):
            return f'u32({value})'
        return value
    if expression.kind == 'unary':
        return f'({expression.value}{render_expression(expression.args[0])})'
    if expression.kind == 'select':
        condition, yes, no = (render_expression(a) for a in expression.args)
        return f'({condition} ? {yes} : {no})'
    raise BiosError(f'unsupported expression node {expression.kind}')


def _operation_text(operation: Operation) -> str:
    if operation.kind in ('read', 'assign'):
        suffix = ' /* volatile */' if operation.volatile else ''
        return f'{render_expression(operation.target)} = {render_expression(operation.value)};{suffix}'
    if operation.kind in ('write', 'call', 'effect'):
        call = f"{operation.name}({', '.join(render_expression(a) for a in operation.arguments)});"
        if operation.target:
            call = f'{render_expression(operation.target)} = {call}'
        return call
    if operation.kind == 'noop':
        detail = ', '.join(f'{k}={v}' for k, v in operation.details.items())
        return f'/* {operation.name}{": " + detail if detail else ""}; no execution effect */'
    if operation.kind == 'unlifted':
        return f'UNLIFTED({json.dumps(operation.name)});'
    raise BiosError(f'unsupported semantic operation {operation.kind}')


def _label(offset: int) -> str:
    return f'L_{offset:04x}'


def render_function(function: Function, annotations: dict[tuple[int, int], list[dict]] | None = None) -> str:
    regions = _render_plan(function)
    lines = [f'/* Table {function.table["index"]} at ROM {function.table["offset"]:#x}; '
             f'format {function.table.get("format", 0)}.{function.table.get("revision", 0)}; '
             f'{"complete" if function.complete else "INCOMPLETE"} */',
             f'function {function.name}(ctx, PS, PS_count) {{',
             f'  WS = zeroed_dwords({function.workspace_dwords});',
             f'  /* caller parameter shift = {function.parameter_bytes // 4} dwords */']
    if function.alias_of is not None:
        lines.insert(1, f'/* Same ROM table as directory entry {function.alias_of}. */')
    emitted_sources = set()
    gotos = 0

    def append(text: str, indent: int = 2) -> None:
        lines.append(' ' * indent + text)

    def source_marker(source: Source, indent: int) -> None:
        if source.table_offset in emitted_sources:
            return
        emitted_sources.add(source.table_offset)
        append(f'/* @source t={source.table_index} +{source.table_offset:#x} rom={source.rom_offset:#x} */', indent)
        for annotation in (annotations or {}).get((source.table_index, source.table_offset), []):
            target = annotation['target']
            name = target.get('name') or target.get('domain', '?')
            address = target.get('address', {}).get('constant')
            fields = ', '.join(f"{field['name']}={field['value']:#x}" for field in annotation.get('fields', [])
                               if field['value'] is not None)
            append(f'/* may-effect: {annotation["kind"]} {name}'
                   f'{" at " + hex(address) if address is not None else ""}; '
                   f'{fields + "; " if fields else ""}symbolic execution is not guaranteed */', indent)

    def operations(block: BasicBlock, indent: int) -> None:
        by_source = defaultdict(list)
        for operation in block.operations:
            by_source[operation.source.table_offset].append(operation)
        for source in block.instructions:
            if source.table_offset in by_source:
                source_marker(source, indent)
                for operation in by_source[source.table_offset]:
                    append(_operation_text(operation), indent)
            elif block.terminator.source != source:
                source_marker(source, indent)

    def term_marker(block: BasicBlock, indent: int) -> None:
        if block.terminator.source:
            source_marker(block.terminator.source, indent)

    def goto(target: int, indent: int) -> None:
        nonlocal gotos
        gotos += 1
        append(f'goto {_label(target)};', indent)

    def terminal(block: BasicBlock, indent: int) -> None:
        term = block.terminator
        term_marker(block, indent)
        if term.kind == 'return':
            append('return 0;', indent)
        elif term.kind == 'goto':
            goto(term.targets[0], indent)
        elif term.kind == 'branch':
            append(f'if ({render_expression(term.condition)}) {{', indent)
            goto(term.targets[0], indent + 2)
            append('} else {', indent)
            goto(term.targets[1], indent + 2)
            append('}', indent)
        elif term.kind == 'switch':
            # Duplicate case values use the first match in the Linux interpreter.
            append(f'switch ({render_expression(term.condition)}) {{', indent)
            seen_cases = set()
            for value, target in term.cases:
                if value in seen_cases:
                    append(f'/* shadowed duplicate case {value:#x} -> {_label(target)} */', indent + 2)
                    continue
                seen_cases.add(value)
                append(f'case {value:#x}:', indent + 2)
                goto(target, indent + 4)
            append('default:', indent + 2)
            default = block.instructions[-1].table_offset + block.instructions[-1].size
            goto(default, indent + 4)
            append('}', indent)
        else:
            append(f'INVALID_CONTROL_FLOW({", ".join(hex(t) for t in term.targets)});', indent)

    for region in regions:
        block, term = region.header, region.header.terminator
        lines.append(f'{_label(block.offset)}:')
        if region.kind == 'while':
            append('while (true) {')
            operations(block, 4)
            term_marker(block, 4)
            leave = Expr('unary', '!', (term.condition,), 1) if region.repeat_true else term.condition
            append(f'if ({render_expression(leave)}) break;', 4)
            operations(region.arms[0], 4)
            term_marker(region.arms[0], 4)
            append('}')
            goto(region.join, 2)
        elif region.kind in ('loop', 'forever'):
            append('do {' if region.kind == 'loop' else 'while (true) {')
            operations(block, 4)
            term_marker(block, 4)
            if region.kind == 'loop':
                condition = term.condition if region.repeat_true else Expr('unary', '!', (term.condition,), 1)
                append(f'}} while ({render_expression(condition)});')
                goto(region.join, 2)
            else:
                append('}')
        elif region.kind == 'diamond':
            operations(block, 2)
            term_marker(block, 2)
            append(f'if ({render_expression(term.condition)}) {{')
            operations(region.arms[0], 4)
            term_marker(region.arms[0], 4)
            append('} else {')
            operations(region.arms[1], 4)
            term_marker(region.arms[1], 4)
            append('}')
            goto(region.join, 2)
        else:
            operations(block, 2)
            terminal(block, 2)
    for span in function.classified_spans:
        for line in describe_span(span, raw=function.data_records is None):
            append(f'/* {line} */')
    for record in function.data_records or ():
        for line in _render_record(record):
            append(line)
    for span in function.unread_spans:
        reason = 'that no instruction reads' if span['classification'] == 'unread' else 'with an unfinished search for readers'
        append(f'/* data +{span["offset"]:#x}, {span["size"]} bytes {reason}: {span["raw"]} */')
    for span in function.unknown_spans:
        append(f'/* unknown bytes +{span["offset"]:#x}, {span["size"]} bytes: {span["raw"]} */')
    for error in function.errors:
        append('/* INCOMPLETE: ' + json.dumps(error, sort_keys=True) + ' */')
    lines.append('}')
    text = '\n'.join(lines)
    markers = re.findall(r'/\* @source t=(\d+) \+(0x[0-9a-f]+) rom=(0x[0-9a-f]+) \*/', text)
    expected = {(str(s.table_index), hex(s.table_offset), hex(s.rom_offset)) for s in function.instructions}
    if set(markers) != expected or len(markers) != len(expected):
        raise BiosError('rendered source markers do not cover every source exactly once')
    labels = set(re.findall(r'^L_([0-9a-f]+):', text, re.MULTILINE))
    targets = set(re.findall(r'goto L_([0-9a-f]+);', text))
    if function.complete and not targets <= labels:
        raise BiosError('rendered goto has no label')
    function.coverage['goto_fallbacks'] = gotos
    return text


def _render_record(record: dict) -> Iterator[str]:
    """Render one array of embedded data as comments, since the pseudocode reads it by ROM address."""
    members = '; '.join(f'u{8 * m["size"]} +{m["offset"]:#x} read at {", ".join(m["readers"])}' for m in record['members'])
    size = f'{record["count"]} x {record["stride"]} bytes' if record['count'] > 1 else f'{record["size"]} bytes'
    yield (f'/* data +{record["offset"]:#x}, ROM {record["rom_offset"]:#x}, {size}'
           f'{"" if record["extent"] == "bounded" else ", extent inferred"}: {members}')
    single = len(record['members']) == 1
    rows = [hex(row[0]) if single else '{' + ', '.join(map(hex, row)) + '}' for row in record['values']]
    line = ' *  '
    for row in rows[:-1]:
        line += ' ' + row + ','
        if len(line) >= 100:
            yield line
            line = ' *  '
    yield f'{line} {rows[-1]} */'


def _load_profile(data: bytes, image: Image, profile: str | dict | None) -> dict | None:
    if profile is None:
        return None
    if isinstance(profile, str):
        if profile not in ('hawaii', 'hawaii-memory'):
            raise BiosError(f'unknown register profile {profile}')
        filename = 'hawaii_memory_registers.json' if profile == 'hawaii-memory' else 'hawaii_registers.json'
        profile = json.loads(Path(__file__).with_name(filename).read_text())
    vendor = int.from_bytes(image.span(image.pcir + 4, 2), 'little')
    device = int.from_bytes(image.span(image.pcir + 6, 2), 'little')
    if vendor != profile.get('pci_vendor_id') or device not in profile.get('pci_device_ids', []):
        raise BiosError(f'{profile.get("chip", "Register")} profile does not cover PCI {vendor:04x}:{device:04x}')
    return profile


def decompile_rom(data: bytes, table_index: int | None = None, *, profile: str | dict | None = None,
                  symbolic_entry: int | None = None, max_symbolic_steps: int = 5000,
                  explain: bool = False, explain_public_entry: bool = False,
                  summary_parameters: dict[int, int] | None = None,
                  summary_context: dict[str, int] | None = None,
                  summary_read_constraints: dict[tuple[str, int], tuple[int, int] | int] | None = None,
                  summary_limits: SummaryLimits | None = None,
                  strict: bool = True, resolve_data: bool = False) -> Program:
    """Decompile each present table. Optional may-effects analyze only one bounded entry.

    `strict=False` skips tables with a damaged header and lists them in the program.
    `resolve_data` finds the instructions that read each byte of embedded data.
    """
    image = Image(data, strict=strict)
    profile = _load_profile(data, image, profile)
    tables = {t['index']: t for t in image.tables if t['kind'] == 'command'}
    if table_index is not None and table_index not in tables:
        raise BiosError(f'command table {table_index} is absent')
    if max_symbolic_steps <= 0:
        raise BiosError('max_symbolic_steps must be positive')
    if explain_public_entry and table_index is None:
        raise BiosError('explain_public_entry requires a selected command table')
    explain = explain or explain_public_entry
    aliases_by_address = defaultdict(list)
    for index, table in tables.items():
        aliases_by_address[table['offset']].append(index)
    aliases = [dict(rom_offset=offset, table_indices=indices) for offset, indices in aliases_by_address.items()
               if len(indices) > 1]
    functions, call_graph = [], []
    reports = disassemble_rom(data, None if explain else table_index)
    for report in reports['tables']:
        table = report['table']
        _check_calls(image, table['index'], ((i['offset'], i['call_table']) for i in report['instructions']
                                             if i['name'] == 'CALL_TABLE'))
        function = lift_table(image.span(table['offset'], table['size']), table, report=report,
                              present_tables=set(tables))
        shared = aliases_by_address[table['offset']]
        function.alias_of = min(shared) if table['index'] != min(shared) else None
        functions.append(function)
        for instruction in report['instructions']:
            if instruction['name'] == 'CALL_TABLE':
                call_graph.append(dict(caller=table['index'], callee=instruction['call_table'],
                    offset=instruction['offset'], rom_offset=instruction['rom_offset'],
                    present=instruction['call_present'], parameter_shift_dwords=function.parameter_bytes // 4,
                    local_workspace='fresh zeroed callee frame'))
    annotations = dict(requested=False, complete=None, effects=[],
                       note='Symbolic may-effects are separate from decompilation completeness.')
    if profile or symbolic_entry is not None:
        from .atom_symbolic import analyze_rom
        entry = symbolic_entry if symbolic_entry is not None else (
            table_index if table_index is not None else 71 if 71 in tables else next(iter(tables), None))
        if entry is None or entry not in tables:
            raise BiosError(f'symbolic entry command table {entry} is absent')
        symbolic = analyze_rom(data, entry_table=entry, max_steps=max_symbolic_steps, register_profile=profile)
        annotations = dict(requested=True, entry_table=entry, max_steps=max_symbolic_steps,
                           complete=symbolic['complete'], effects=symbolic['effects'],
                           errors=symbolic['errors'], steps=symbolic['steps'],
                           limitations=symbolic.get('limitations', []),
                           note='May-effect annotations do not establish final hardware state or decompilation completeness.')
    program = Program(hashlib.sha256(data).hexdigest(), functions, call_graph, aliases, list(_CONTRACT),
                      annotations, None if not profile else dict(chip=profile['chip'], sources=profile.get('sources', {})))
    program.invalid_tables = [t for t in image.invalid_tables if t['kind'] == 'command']
    if resolve_data:
        from . import atom_payload
        raws = {index: image.span(table['offset'], table['size']) for index, table in tables.items()}
        for function in functions:
            atom_payload.resolve_data(function, raws)
    if explain:
        from .atom_meaning import analyze_meaning
        program.meaning = analyze_meaning(program, profile=profile, rom=data,
            table_indices={table_index} if table_index is not None else None,
            entry_context=dict(data_block=0, reg_block=0, fb_base=0, quotient=0,
                               remainder=0, io_mode=0) if explain_public_entry else None)
        from .atom_routine_summary import summarize_routine
        entries = [table_index] if table_index is not None else [i for i in (48, 59, 63) if i in tables]
        entry_context = dict(reg_block=0, io_mode=0)
        if explain_public_entry:
            entry_context.update(data_block=0, fb_base=0, quotient=0, remainder=0)
        entry_context.update(summary_context or {})
        summaries = []
        for entry in entries:
            parameters = summary_parameters
            if parameters is None and entry == 63:
                parameters = {0: intrinsic('insert', variable('entry.PS[0]'), constant(3), constant(24), constant(8))}
            summaries.append(summarize_routine(program, data, entry,
                entry_parameters=parameters, entry_context=entry_context,
                read_constraints=summary_read_constraints, **({'limits': summary_limits} if summary_limits is not None else {})))
        program.meaning.ir_routine_summaries = tuple(summaries)
        from .atom_descriptors import decode_descriptors
        from .atom_settings import conditional_settings
        from .atom_capabilities import supported
        descriptor_report = decode_descriptors(data)
        program.meaning.settings_diagnostics = tuple(diagnostic for diagnostic in descriptor_report.diagnostics
            if diagnostic.startswith(('table48-return:', 'table63-mode3:')))
        from .atom_clock_routines import routine_return, mode3_effects
        if supported(descriptor_report, 'table48-return'):
            program.meaning.routine_returns = (routine_return(descriptor_report),)
        if supported(descriptor_report, 'table63-mode3'):
            program.meaning.clock_mode3 = (mode3_effects(descriptor_report, profile=profile),)
        if supported(descriptor_report, 'table63-mode3') or (supported(descriptor_report, 'table18') and any(d.kind == 'init-register-block' for d in descriptor_report.descriptors)):
            roots = {table_index} if table_index is not None else {f.table['index'] for f in functions}
            from .atom_setting_callers import caller_summaries
            from .atom_descriptors import RawRange
            table11 = tables.get(11)
            command11 = None
            if table11:
                raw = image.span(table11['offset'], table11['size'])
                command11 = RawRange(table11['offset'], len(raw), raw.hex(), hashlib.sha256(raw).hexdigest())
            uses = caller_summaries(descriptor_report, call_graph, roots, command11=command11)
            if uses:
                program.meaning.settings = conditional_settings(descriptor_report, profile=profile) if supported(descriptor_report, 'table18') else ()
                for use in uses:
                    use['setting_record_offsets'] = tuple(s.record_source.rom_offset for s in program.meaning.settings
                                                         if s.descriptor == use.get('descriptor'))
                program.meaning.setting_uses = tuple(uses)
        else:
            program.meaning.settings_diagnostics = (descriptor_report.applicability, *descriptor_report.diagnostics)
        if table_index is not None:
            program.meaning.functions = [s for s in program.meaning.functions if s.table_index == table_index]
            functions = [f for f in functions if f.table['index'] == table_index]
            program.functions = functions
            program.call_graph = [e for e in call_graph if e['caller'] == table_index]
    for function in functions:
        function.coverage['goto_fallbacks'] = sum(map(_goto_count, _render_plan(function)))
    all_sources = {s.rom_offset for f in functions for s in f.instructions}
    unlifted = {u['rom_offset'] for f in functions for u in f.unlifted}
    unknown = {offset for f in functions for span in f.unknown_spans
               for offset in range(span['rom_offset'], span['rom_offset'] + span['size'])}
    classified, unreachable = ({offset for f in functions for span in f.classified_spans
                                if not span['reachable'] and (span['classification'] in CODE_SPANS) is code
                                for offset in range(span['rom_offset'], span['rom_offset'] + span['size'])}
                               for code in (False, True))
    decoded = {offset for f in functions for source in f.instructions
               for offset in range(source.rom_offset, source.rom_offset + source.size)}
    unreachable -= decoded
    classified -= decoded | unreachable
    unknown -= classified | decoded | unreachable
    payload = {offset for f in functions for span in f.classified_spans if 'payload' in span
               for offset in range(span['payload']['rom_offset'],
                                   span['payload']['rom_offset'] + span['payload']['size'])}
    program.coverage = dict(classified_data_bytes=len(classified), unreachable_code_bytes=len(unreachable),
        undecoded_payload_bytes=len(payload),
        source_instructions=len(all_sources), lifted_instructions=len(all_sources - unlifted),
        decode_errors=sum(f.coverage['decode_errors'] for f in functions), unknown_bytes=len(unknown),
        goto_fallbacks=sum(f.coverage['goto_fallbacks'] for f in functions), functions=len(functions),
        logical_table_instructions=sum(len(f.instructions) for f in functions),
        unlifted_instructions=len(unlifted))
    if resolve_data:
        def rom_bytes(spans: Iterable[dict]) -> set[int]:
            return {offset for s in spans for offset in range(s['rom_offset'], s['rom_offset'] + s['size'])}
        everything = rom_bytes(dict(f.table, rom_offset=f.table['offset']) for f in functions)
        unread = rom_bytes(s for f in functions for s in f.unread_spans) - unknown
        inferred = rom_bytes(r for f in functions for r in f.data_records if r['extent'] == 'inferred')
        program.coverage.update(command_table_bytes=len(everything), undecoded_payload_bytes=len(unread),
                                inferred_extent_bytes=len(inferred - unread - unknown),
                                known_bytes=len(everything - unread - unknown))
    return program


def render_program(program: Program) -> str:
    """Render semantic pseudocode with intrinsic contracts and source-keyed may-effects."""
    annotations = defaultdict(list)
    for effect in program.symbolic_annotations.get('effects', []):
        annotations[(effect['table'], effect['offset'])].append(effect)
    lines = ['/* ATOM command-table pseudocode', f' * SHA256 {program.source_sha256}',
             ' * Reference: ' + program.reference,
             f' * Decompilation {"complete" if program.complete else "INCOMPLETE"}. '
             'Unknown bytes are not claimed as code.']
    lines.extend(' * ' + contract for contract in program.intrinsic_contract)
    symbolic = program.symbolic_annotations
    if symbolic['requested']:
        lines.append(f' * Symbolic may-effects: entry {symbolic["entry_table"]}, '
                     f'{symbolic["steps"]} steps, {"complete" if symbolic["complete"] else "INCOMPLETE"}. '
                     'This status does not change decompilation completeness.')
    lines.append(' */')
    if program.meaning is not None:
        from .atom_meaning import render_meaning
        lines.append(render_meaning(program.meaning))
    lines.append('/* Call graph: ' + ', '.join(
        f'{edge["caller"]}->{edge["callee"]} at +{edge["offset"]:#x}'
        + ('' if edge['present'] else ' (absent, skipped)') for edge in program.call_graph) + ' */')
    for function in program.functions:
        lines.extend(('', render_function(function, annotations)))
    for table in program.invalid_tables:
        lines.append(f'\n/* INCOMPLETE: {table["reason"]} */')
    if program.coverage.get('command_table_bytes'):
        known, total = program.coverage['known_bytes'], program.coverage['command_table_bytes']
        lines.append(f'\n/* Known code and data: {known} of {total} command table bytes ({100 * known / total:.2f}%), '
                     f'{program.coverage["inferred_extent_bytes"]} of them in arrays of inferred extent */')
    lines.append('\n/* Coverage: ' + json.dumps(program.coverage, sort_keys=True) + ' */')
    return '\n'.join(lines)


def _rom_images(data: bytes) -> list[bytes]:
    """Return the option ROMs to decompile: the file, or each distinct one inside a flash dump."""
    if data[:2] == b'\x55\xaa':
        return [data]
    from .modern import _instances
    return list(dict.fromkeys(image.data for _, image, _ in _instances(data))) or [data]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--format', choices=('text', 'json'), default='text')
    parser.add_argument('--table', type=int, help='command directory index; default every present table')
    parser.add_argument('--profile', choices=('hawaii', 'hawaii-memory'))
    parser.add_argument('--symbolic-entry', type=int, help='opt in to bounded source-mapped may-effects for one entry')
    parser.add_argument('--max-symbolic-steps', type=int, default=5000)
    parser.add_argument('--explain', action='store_true', help='infer conditional routine inputs, outputs and callsite values')
    parser.add_argument('--explain-public-entry', action='store_true',
                        help='explain --table with Linux public execute_table context resets')
    parser.add_argument('--summary-parameter', action='append', default=[], metavar='INDEX=VALUE',
                        help='explicit IR summary PS entry fact (base-0 integers); overrides default mode3 byte specialization')
    parser.add_argument('--summary-context', action='append', default=[], metavar='NAME=VALUE',
                        help='explicit IR summary shared context fact; defaults reg_block=0, io_mode=0')
    parser.add_argument('--summary-read', action='append', default=[], metavar='DOMAIN:ADDRESS=MASK:VALUE',
                        help='declared physical-read precondition, checked against every fresh read; base-0 integers')
    parser.add_argument('--summary-steps', type=int, default=4000, help='finite IR summary analysis step budget')
    parser.add_argument('--summary-paths', type=int, default=128, help='finite IR summary path budget')
    args = parser.parse_args(argv)
    try:
        parameters = {int(key, 0): int(value, 0) for key, value in (item.split('=', 1) for item in args.summary_parameter)}
        context = {key: int(value, 0) for key, value in (item.split('=', 1) for item in args.summary_context)}
        reads = {}
        for item in args.summary_read:
            location, fact = item.split('=', 1)
            domain, address = location.split(':', 1)
            mask, value = fact.split(':', 1)
            reads[(domain, int(address, 0))] = (int(mask, 0), int(value, 0))
        from .atom_routine_summary import SummaryLimits
        programs = [decompile_rom(rom, args.table, profile=args.profile,
                                  symbolic_entry=args.symbolic_entry, max_symbolic_steps=args.max_symbolic_steps,
                                  explain=args.explain, explain_public_entry=args.explain_public_entry,
                                  summary_parameters=parameters if args.summary_parameter else None,
                                  summary_context=context, summary_read_constraints=reads,
                                  summary_limits=SummaryLimits(steps=args.summary_steps, paths=args.summary_paths),
                                  strict=False, resolve_data=True) for rom in _rom_images(args.rom.read_bytes())]
        if args.format == 'json':
            documents = [program.to_dict() for program in programs]
            output = json.dumps(documents[0] if len(documents) == 1 else documents, indent=2)
        else:
            output = '\n\n'.join(map(render_program, programs))
    except (BiosError, OSError, ValueError) as error:
        parser.error(str(error))
    print(output)
    return 0 if all(program.complete for program in programs) else 1


if __name__ == '__main__':
    raise SystemExit(main())
