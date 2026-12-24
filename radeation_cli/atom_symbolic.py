"""Bounded, read-only symbolic interpretation of ATOM command tables.

The semantics follow Linux v6.12 amdgpu/atom.c. Hardware reads stay unknown.
Effects describe writes that may execute, never a promised hardware trace.
"""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import TypeVar

from .atom_disasm import disassemble_table
from .atom_values import BitValue, MASK
from .binary import BiosError, Image

C = BitValue.constant
U = BitValue.unknown
_CONTEXT_WIDTHS = dict(reg_block=16, io_mode=32, data_block=16, fb_base=32,
                       quotient=32, remainder=32, shift=8, io_attr=16)
_Key = TypeVar("_Key", int, str)
_SPECIAL_WS = {0x40: 'quotient', 0x41: 'remainder', 0x42: 'data_block',
               0x43: 'shift', 0x46: 'fb_base', 0x47: 'io_attr', 0x48: 'reg_block'}


@dataclass(frozen=True)
class Frame:
    table: int
    return_offset: int = 0
    parameter_base: int = 0
    call_offset: int = 0


@dataclass
class State:
    context: dict[str, BitValue] = field(default_factory=lambda: {
        name: C(0) if name not in ('shift', 'io_attr') else U(name)
        for name in _CONTEXT_WIDTHS})
    parameters: dict[int, BitValue] = field(default_factory=dict)
    workspace: list[dict[int, BitValue]] = field(default_factory=list)
    framebuffer: dict[int, BitValue] = field(default_factory=dict)
    selectors: dict[int, BitValue] = field(default_factory=dict)
    equal: bool | None = None
    above: bool | None = None

    def copy(self) -> State:
        return State(dict(self.context), dict(self.parameters),
                     [dict(ws) for ws in self.workspace], dict(self.framebuffer),
                     dict(self.selectors), self.equal, self.above)

    def join(self, other: State) -> State:
        def maps(a: dict[_Key, BitValue], b: dict[_Key, BitValue]) -> dict[_Key, BitValue]:
            return {k: a.get(k, U()).join(b.get(k, U())) for k in a.keys() | b.keys()}
        return State(maps(self.context, other.context), maps(self.parameters, other.parameters),
                     [maps(a, b) for a, b in zip(self.workspace, other.workspace)],
                     maps(self.framebuffer, other.framebuffer), maps(self.selectors, other.selectors),
                     self.equal if self.equal == other.equal else None,
                     self.above if self.above == other.above else None)

    def json(self) -> dict:
        return dict(context={k: v.json() for k, v in self.context.items()},
                    parameters={str(k): v.json() for k, v in sorted(self.parameters.items())},
                    workspace=[{str(k): v.json() for k, v in sorted(ws.items())} for ws in self.workspace],
                    framebuffer={str(k): v.json() for k, v in sorted(self.framebuffer.items())},
                    flags=dict(equal=self.equal, above=self.above))


class AnalysisTrap(Exception):
    pass


class Analyzer:
    def __init__(self, data: bytes, entry_table: int, parameters: dict[int, int] | None,
                 max_steps: int, register_profile: dict | None) -> None:
        self.image = Image(data)
        self.tables = {t['index']: t for t in self.image.tables if t['kind'] == 'command'}
        self.data_tables = {t['index']: t for t in self.image.tables if t['kind'] == 'data'}
        self.directory_counts = {}
        for kind, slot in (('command', 30), ('data', 32)):
            master = self.image.u16(self.image.header + slot)
            self.directory_counts[kind] = (self.image.u16(master) - 4) // 2 if master else 0
        if entry_table not in self.tables:
            raise BiosError(f'command table {entry_table} is absent')
        if max_steps <= 0:
            raise BiosError('max_steps must be positive')
        self.entry, self.max_steps = entry_table, max_steps
        self.profile = register_profile or {}
        self.pairs = self.profile.get('indirect_pairs', [])
        self.decoded = {}
        self.effects, self.errors, self.notes = {}, [], set()
        self.steps = 0
        self.methods = self.index_iio()
        self.initial = State(parameters={i: C(v) for i, v in (parameters or {}).items()})
        if any(not isinstance(i, int) or not 0 <= i < 256 for i in self.initial.parameters):
            raise BiosError('parameter index must be between 0 and 255')
        self.initial.workspace = [self.new_workspace(entry_table)]
        self.location = ((), {})

    def raw_table(self, index: int) -> bytes:
        t = self.tables[index]
        if t['size'] < 6:
            raise BiosError('command table header is shorter than six bytes')
        return self.image.span(t['offset'], t['size'])

    def new_workspace(self, index: int) -> dict[int, BitValue]:
        return {i: C(0) for i in range(self.raw_table(index)[4])}

    def index_iio(self) -> dict[int, tuple[bytes, int]]:
        table = self.data_tables.get(23)
        if not table:
            return {}
        raw = self.image.span(table['offset'], table['size'])
        methods, p = {}, 4
        lengths = (1, 2, 3, 3, 3, 3, 4, 4, 4, 3)
        while p < len(raw) and raw[p] == 1:
            if p + 2 > len(raw):
                self.notes.add('malformed IIO method header')
                break
            method, p = raw[p + 1], p + 2
            start = p
            while p < len(raw) and raw[p] != 9:
                op = raw[p]
                if op >= len(lengths) or op == 1 or p + lengths[op] > len(raw):
                    self.notes.add('malformed IIO method body')
                    return methods
                p += lengths[op]
            if p + 3 > len(raw):
                self.notes.add('unterminated IIO method')
                return methods
            methods[method] = (raw[start:p + 3], table['offset'] + start)
            p += 3
        return methods

    def instruction(self, table: int, offset: int) -> dict:
        if table not in self.decoded:
            report = disassemble_table(self.raw_table(table))
            self.decoded[table] = ({i['offset']: i for i in report['instructions']},
                                   {e['offset']: e['reason'] for e in report['errors']})
        instructions, errors = self.decoded[table]
        if offset not in instructions:
            raise AnalysisTrap(errors.get(offset, 'control flow outside decoded instruction boundaries'))
        return instructions[offset]

    def effect(self, kind: str, domain: str, address: BitValue, value: BitValue, *,
               iio_offset: int | None = None, physical_address: int | None = None) -> None:
        stack, ins = self.location
        frame = stack[-1]
        key = (stack, ins['offset'], kind, domain, iio_offset)
        target = dict(domain=domain, address=address)
        if physical_address is not None:
            target['physical_mmio_address'] = physical_address
        if key in self.effects:
            old = self.effects[key]
            old['target']['address'] = old['target']['address'].join(address)
            if old['target'].get('physical_mmio_address') != physical_address:
                old['target'].pop('physical_mmio_address', None)
            old['value'] = old['value'].join(value)
        else:
            self.effects[key] = dict(kind=kind, table=frame.table, offset=ins['offset'],
                rom_offset=self.tables[frame.table]['offset'] + ins['offset'], target=target,
                value=value, call_context=[dict(table=f.table, call_offset=f.call_offset,
                parameter_base=f.parameter_base) for f in stack], may_execute=True,
                condition='reachable abstract path; execution is not guaranteed', iio_offset=iio_offset)

    def physical(self, state: State, address: BitValue, write: BitValue | None = None,
                 iio_offset: int | None = None) -> BitValue:
        """Keep selector latches separate from volatile register contents."""
        addr = address.integer
        if addr is None:
            for pair in self.pairs:
                if pair['data'] & address.known_mask == address.known_value:
                    target = state.selectors.get(pair['index'], U('unknown indirect selector'))
                    self.effect('write' if write is not None else 'read', pair['domain'],
                                target, write if write is not None else U('possible indirect read'),
                                iio_offset=iio_offset)
        if write is None and any(addr == p['index'] for p in self.pairs):
            value = state.selectors.get(addr, U('unknown selector latch'))
            self.effect('read', 'MMIO', address, value, iio_offset=iio_offset)
            return value
        if write is not None:
            if addr is None:
                state.selectors = {k: U('possibly aliased selector write') for k in state.selectors}
            for pair in self.pairs:
                if addr == pair['index']:
                    state.selectors[pair['index']] = write
        pair = next((p for p in self.pairs if addr == p['data']), None)
        target = state.selectors.get(pair['index'], U('unknown indirect selector')) if pair else address
        domain = pair['domain'] if pair else 'MMIO'
        value = write if write is not None else U(f'read({domain}[{target.expression}])')
        self.effect('write' if write is not None else 'read', domain, target, value,
                    iio_offset=iio_offset, physical_address=addr if pair else None)
        return value

    def iio(self, state: State, method: int, index: BitValue, data: BitValue) -> BitValue:
        if method not in self.methods:
            self.effect('unresolved_io', 'IIO', index, data)
            raise AnalysisTrap(f'undefined IIO method {method:#x}; transfer unresolved')
        raw, base = self.methods[method]
        p, temp = 0, C(0xcdcdcdcd)
        while p < len(raw):
            op = raw[p]
            if op == 9:
                return temp
            if op == 0:
                p += 1
                continue
            if op in (2, 3):
                address = C(int.from_bytes(raw[p + 1:p + 3], 'little'))
                if op == 2:
                    temp = self.physical(state, address, iio_offset=base + p)
                else:
                    self.physical(state, address, temp, iio_offset=base + p)
                p += 3
                continue
            bits, low = raw[p + 1:p + 3]
            if not 1 <= bits <= 32:
                raise AnalysisTrap('invalid IIO bit width')
            if op in (4, 5):
                if low + bits > 32:
                    raise AnalysisTrap('invalid IIO bit range')
                temp = temp.replace(low, bits, C(0 if op == 4 else MASK))
                p += 3
            elif op in (6, 7, 8):
                dest = raw[p + 3]
                if low >= 32 or dest + bits > 32:
                    raise AnalysisTrap('invalid IIO move range')
                source = {6: index, 7: state.context['io_attr'], 8: data}[op]
                temp = temp.replace(dest, bits, source.extract(low, bits))
                p += 4
            else:
                raise AnalysisTrap(f'unsupported IIO opcode {op}')
        raise AnalysisTrap('unterminated IIO method')

    def hardware(self, state: State, space: str, address: BitValue,
                 write: BitValue | None = None) -> BitValue:
        if space == 'REG':
            address = state.context['reg_block'].binary('+', address)
            mode = state.context['io_mode'].integer
            if mode == 0:
                if write is not None and address.integer == 0:
                    write = write.binary('<<', C(2))
                elif write is not None and address.integer is None:
                    # REG0 has a distinct write transform; an unknown index can alias it.
                    write = write.join(write.binary('<<', C(2)))
                return self.physical(state, address, write)
            if mode is not None and mode & 0x80:
                return self.iio(state, mode & (0xff if write is not None else 0x7f),
                                address, write if write is not None else C(0))
            self.effect('unresolved_io', 'IIO', address, write if write is not None else U())
            raise AnalysisTrap('PCI, SYSIO or unknown IO mode has no resolved hardware transfer')
        value = write if write is not None else U(f'read({space}[{address.expression}])')
        self.effect('write' if write is not None else 'read', space, address, value)
        return value

    def read_full(self, state: State, frame: Frame, operand: dict) -> BitValue:
        space, index = operand['space'], operand['value']
        if space == 'IMM':
            return C(index)
        if space in ('REG', 'PLL', 'MC'):
            return self.hardware(state, space, C(index))
        if space == 'PS':
            index += frame.parameter_base
            if index >= 256:
                raise AnalysisTrap('parameter read exceeds 256-word analysis boundary')
            return state.parameters.get(index, U(f'PS[{index}]'))
        if space == 'WS':
            if index in _SPECIAL_WS:
                return state.context[_SPECIAL_WS[index]]
            if index in (0x44, 0x45):
                shift = state.context['shift'].integer
                if shift is not None and shift >= 31:
                    raise AnalysisTrap('mask shift outside defined signed 32-bit C semantics')
                mask = C(1).binary('<<', state.context['shift'])
                return mask if index == 0x44 else mask.binary('^', C(MASK))
            if index not in state.workspace[-1]:
                raise AnalysisTrap(f'workspace index {index} outside table allocation')
            return state.workspace[-1][index]
        if space == 'ID':
            base = state.context['data_block'].integer
            if base is None:
                return U(f'ROM[{state.context["data_block"].expression}+{index:#x}]')
            try:
                return C(int.from_bytes(self.image.span(base + index, 4), 'little'))
            except BiosError as error:
                raise AnalysisTrap(str(error)) from error
        if space == 'FB':
            base = state.context['fb_base'].integer
            if base is None:
                return U('FB[unknown base]')
            return state.framebuffer.get(base // 4 * 4 + index * 4, U(f'FB[{base:#x}+{index * 4}]'))
        raise AnalysisTrap(f'unsupported operand space {space}')

    def read(self, state: State, frame: Frame, operand: dict) -> BitValue:
        value = self.read_full(state, frame, operand)
        return value if operand['space'] == 'IMM' else value.extract(operand['low'], operand['bits'])

    def write(self, state: State, frame: Frame, operand: dict, value: BitValue, saved: BitValue) -> None:
        space, index = operand['space'], operand['value']
        value = saved.replace(operand['low'], operand['bits'], value)
        if space in ('REG', 'PLL', 'MC'):
            self.hardware(state, space, C(index), value)
        elif space == 'PS':
            index += frame.parameter_base
            if index >= 256:
                raise AnalysisTrap('parameter write exceeds 256-word analysis boundary')
            state.parameters[index] = value
        elif space == 'WS':
            if index in _SPECIAL_WS:
                name = _SPECIAL_WS[index]
                state.context[name] = value.extract(0, _CONTEXT_WIDTHS[name])
            elif index not in (0x44, 0x45):
                if index not in state.workspace[-1]:
                    raise AnalysisTrap(f'workspace index {index} outside table allocation')
                state.workspace[-1][index] = value
        elif space == 'FB':
            base = state.context['fb_base'].integer
            if base is None:
                state.framebuffer = {k: U('possibly aliased FB write') for k in state.framebuffer}
            else:
                state.framebuffer[base // 4 * 4 + index * 4] = value
            self.effect('write', 'FB', state.context['fb_base'].binary('&', C(~3)).binary('+', C(index * 4)), value)
        else:
            raise AnalysisTrap(f'unsupported destination {space}')

    def branch(self, state: State, condition: str) -> bool | None:
        e, a = state.equal, state.above
        def negate(v: bool | None) -> bool | None:
            return None if v is None else not v
        def either(x: bool | None, y: bool | None) -> bool | None:
            return True if x is True or y is True else False if x is False and y is False else None
        return dict(ALWAYS=True, EQUAL=e, NOT_EQUAL=negate(e), ABOVE=a,
                    BELOW=negate(either(a, e)), ABOVE_OR_EQUAL=either(a, e),
                    BELOW_OR_EQUAL=negate(a))[condition]

    def execute(self, state: State, stack: tuple[Frame, ...], ins: dict
                ) -> tuple[list[tuple[tuple[Frame, ...], int, State]], State | None]:
        frame, name, args = stack[-1], ins['name'], ins['operands']
        following = ins['offset'] + ins['size']
        if name == 'EOT':
            if len(stack) == 1:
                return [], state
            state.workspace.pop()
            return [(stack[:-1], frame.return_offset, state)], None
        if name == 'CALL_TABLE':
            target = ins['call_table']
            if target >= self.directory_counts['command']:
                raise AnalysisTrap('called index exceeds command directory bounds')
            if target not in self.tables:
                self.notes.add(f'absent called table {target} skipped as Linux does')
            else:
                if len(stack) >= 16:
                    raise AnalysisTrap('call recursion depth bound 16 reached')
                shift = (self.raw_table(frame.table)[5] & 0x7f) // 4
                base = frame.parameter_base + shift
                if base >= 256:
                    raise AnalysisTrap('call parameter base exceeds analysis boundary')
                child = Frame(target, following, base, ins['offset'])
                state.workspace.append(self.new_workspace(target))
                return [(stack + (child,), 6, state)], None
        elif name == 'JUMP':
            decision = self.branch(state, ins['condition'])
            offsets = [ins['target']] if decision is True else [following] if decision is False else ins['successors']
            return [(stack, o, state.copy()) for o in offsets], None
        elif name == 'SWITCH':
            value = self.read(state, frame, args[0])
            if value.integer is not None:
                offsets = [next((c['target'] for c in ins['cases'] if c['value'] == value.integer), following)]
            else:
                offsets = ins['successors']
            return [(stack, o, state.copy()) for o in offsets], None
        elif name in ('SET_PORT_ATI', 'SET_PORT_PCI', 'SET_PORT_SYSIO'):
            port = args[0]['value']
            state.context['io_mode'] = C((0 if port == 0 else port | 0x80) if name == 'SET_PORT_ATI' else 1 if name == 'SET_PORT_PCI' else 2)
        elif name == 'SET_REG_BLOCK':
            state.context['reg_block'] = C(args[0]['value'])
        elif name == 'SET_FB_BASE':
            state.context['fb_base'] = self.read(state, frame, args[0])
        elif name == 'SET_DATA_BLOCK':
            index = args[0]['value']
            if index == 0:
                address = 0
            elif index == 255:
                address = self.tables[frame.table]['offset']
            else:
                if index >= self.directory_counts['data']:
                    raise AnalysisTrap('data block index exceeds data directory bounds')
                address = self.data_tables.get(index, {}).get('offset', 0)
            state.context['data_block'] = C(address)
        elif name in ('DELAY_US', 'DELAY_MS', 'NOP', 'DEBUG', 'POST_CARD', 'BEEP', 'PROCESS_DS'):
            pass
        elif args:
            dst = args[0]
            saved = C(0) if name == 'MOVE' and dst['bits'] == 32 else self.read_full(state, frame, dst)
            old = saved.extract(dst['low'], dst['bits'])
            source = self.read(state, frame, args[-1]) if len(args) > 1 else C(0)
            if name in ('COMPARE', 'TEST'):
                if name == 'TEST':
                    state.equal = old.binary('&', source).zero()
                else:
                    state.equal = False if (old.known_value ^ source.known_value) & old.known_mask & source.known_mask else (old.integer == source.integer if old.integer is not None and source.integer is not None else None)
                    state.above = old.integer > source.integer if old.integer is not None and source.integer is not None else None
            elif name in ('MUL', 'MUL32', 'DIV', 'DIV32'):
                a, b, high = old.integer, source.integer, state.context['remainder'].integer
                if name.startswith('DIV') and b == 0:
                    q, r = C(0), C(0)
                elif a is not None and b is not None and (name != 'DIV32' or high is not None):
                    if name.startswith('MUL'):
                        total = a * b
                        q, r = C(total), C(total >> 32)
                    elif name == 'DIV32':
                        total = (a | high << 32) // b
                        q, r = C(total), C(total >> 32)
                    else:
                        q, r = C(a // b), C(a % b)
                else:
                    q, r = U(name + ' low'), U(name + ' high/remainder')
                state.context['quotient'] = q
                if name != 'MUL':
                    state.context['remainder'] = r
            else:
                if name == 'MOVE':
                    value = source
                elif name == 'CLEAR':
                    value = C(0)
                elif name == 'MASK':
                    value = old.binary('&', C(args[1]['value'])).binary('|', source)
                elif name in ('SHL', 'SHR'):
                    # Unlike SHIFT_LEFT/RIGHT these shift the entire saved dword.
                    value = saved.binary('<<' if name == 'SHL' else '>>', source.extract(0, 8)).extract(dst['low'], dst['bits'])
                else:
                    ops = dict(AND='&', OR='|', XOR='^', ADD='+', SUB='-', SHIFT_LEFT='<<', SHIFT_RIGHT='>>')
                    if name not in ops:
                        raise AnalysisTrap(f'unsupported operation {name}')
                    value = old.binary(ops[name], source)
                if name in ('SHL', 'SHR', 'SHIFT_LEFT', 'SHIFT_RIGHT') and 'undefined C shift' in value.expression:
                    raise AnalysisTrap('shift count outside defined 32-bit C semantics')
                self.write(state, frame, dst, value, saved)
        else:
            raise AnalysisTrap(f'unsupported operation {name}')
        return [(stack, following, state)], None

    def run(self) -> dict:
        stack = (Frame(self.entry),)
        initial_key = (stack, 6)
        reached, pending, queued = {initial_key: self.initial}, deque([initial_key]), {initial_key}
        end = None
        while pending:
            if self.steps >= self.max_steps:
                self.errors.append(dict(reason=f'step bound {self.max_steps} reached', pending_states=len(pending)))
                break
            key = pending.popleft()
            queued.remove(key)
            stack, offset = key
            self.steps += 1
            try:
                ins = self.instruction(stack[-1].table, offset)
                self.location = stack, ins
                outgoing, finished = self.execute(reached[key].copy(), stack, ins)
                if finished is not None:
                    end = finished if end is None else end.join(finished)
                for next_stack, next_offset, state in outgoing:
                    dest = (next_stack, next_offset)
                    if dest not in reached and len(reached) >= 8192:
                        raise AnalysisTrap('context/state bound 8192 reached')
                    merged = state if dest not in reached else reached[dest].join(state)
                    if dest not in reached or merged != reached[dest]:
                        reached[dest] = merged
                        if dest not in queued:
                            pending.append(dest)
                            queued.add(dest)
            except (AnalysisTrap, BiosError) as error:
                record = dict(table=stack[-1].table, offset=offset, reason=str(error))
                if record not in self.errors:
                    self.errors.append(record)
        if end is None:
            self.errors.append(dict(reason='no reachable top-level EOT state'))
        effects = []
        for effect in self.effects.values():
            effect = dict(effect, target=dict(effect['target']))
            address = effect['target']['address']
            effect['target']['address'] = address.json()
            info = self.profile.get('registers', {}).get(effect['target']['domain'], {}).get(str(address.integer), {})
            if info:
                effect['target']['name'] = info.get('name')
            value = effect['value']
            effect['fields'] = []
            for definition in info.get('fields', []):
                mask, shift = definition['mask'], definition['shift']
                known = value.known_mask & mask
                if known:
                    effect['fields'].append(dict(name=definition['name'], mask=mask,
                        known_mask=known >> shift, known_value=(value.known_value & mask) >> shift,
                        value=(value.known_value & mask) >> shift if known == mask else None))
            effect['value'] = value.json()
            effects.append(effect)
        return dict(schema='atombios-symbolic-v1', source_sha256=hashlib.sha256(self.image.data).hexdigest(),
                    entry_table=self.entry, complete=not self.errors, steps=self.steps,
                    states=len(reached), effects=effects, errors=self.errors,
                    register_profile=dict(chip=self.profile.get('chip'), sources=self.profile.get('sources', {})),
                    end_state=end.json() if end else None,
                    limitations=['Effects may execute; no ordering or must-execute guarantee.',
                    'Hardware data reads are fresh unknowns; explicit profile selector latches retain address state.',
                    'Known-bit joins discard correlations and loop iteration distinctions.',
                    'Unknown shift counts model defined C executions only; mock inputs can trigger interpreter undefined behavior.',
                    'Parameters are bounded to 256 dwords; scratch is abstract unbounded storage with unknown initial contents.',
                    'Selector-latch resolution uses only explicitly supplied indirect_pairs.',
                    'Flags, shift and IO attributes are unknown at standalone entry unless reset by bytecode.'] + sorted(self.notes))


def analyze_rom(data: bytes, entry_table: int = 71, parameters: dict[int, int] | None = None,
                max_steps: int = 100000, register_profile: dict | None = None) -> dict:
    """Analyze one standalone entry, with optional input parameter words and chip metadata."""
    return Analyzer(data, entry_table, parameters, max_steps, register_profile).run()


def format_report(report: dict) -> str:
    lines = [f"Table {report['entry_table']}: {'complete abstract analysis' if report['complete'] else 'INCOMPLETE analysis'}",
             f"{report['steps']} transfer steps, {report['states']} states. Effects may execute."]
    for effect in report['effects']:
        t, v = effect['target'], effect['value']
        address = t['address']['constant']
        target = hex(address) if address is not None else t['address']['expression']
        if t.get('name'):
            target += ' ' + t['name']
        fields = ', '.join(f"{f['name']}={f['value']:#x}" for f in effect.get('fields', [])
                           if f['value'] is not None)
        lines.append(f"  table {effect['table']} +{effect['offset']:#x} {effect['kind']} "
                     f"{t['domain']}[{target}] {v['expression']} "
                     f"known={v['known_value']:#010x}/{v['known_mask']:#010x} (may execute)"
                     + (f" fields: {fields}" if fields else ''))
    lines.extend('ERROR ' + error['reason'] for error in report['errors'])
    lines.extend('Limit: ' + limit for limit in report['limitations'])
    return '\n'.join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--table', type=int, default=71)
    parser.add_argument('--format', choices=('json', 'text'), default='text')
    parser.add_argument('--parameter', action='append', default=[], metavar='INDEX=VALUE')
    parser.add_argument('--max-steps', type=int, default=100000)
    parser.add_argument('--profile', choices=('hawaii',), help='resolve Hawaii indirect register selectors')
    args = parser.parse_args()
    try:
        parameters = {}
        for item in args.parameter:
            index, value = item.split('=', 1)
            parameters[int(index, 0)] = int(value, 0)
        data = args.rom.read_bytes()
        profile = None
        if args.profile:
            profile = json.loads(Path(__file__).with_name('hawaii_registers.json').read_text())
            image = Image(data)
            vendor = image.u16(image.pcir + 4)
            device = image.u16(image.pcir + 6)
            if vendor != 0x1002 or device not in profile['pci_device_ids']:
                raise BiosError(f'Hawaii profile does not cover PCI {vendor:04x}:{device:04x}')
        report = analyze_rom(data, args.table, parameters, args.max_steps, profile)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2) if args.format == 'json' else format_report(report))
    return 0 if report['complete'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
