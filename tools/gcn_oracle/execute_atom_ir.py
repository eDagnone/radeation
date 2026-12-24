"""Concrete executor for lifted ATOM IR with deterministic, hardware-free IO.

This executes semantic expressions and CFG edges, never original ATOM opcodes.
Its mock IO matches build_atom_interpreter.py for differential verification.
"""
import operator
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field

from radeation_cli.binary import Image


MASK = 0xffffffff
RAW_HARDWARE_CAPABILITY = 'raw-hardware-events-v1'


class ExecutionStopped(ValueError):
    pass


@dataclass
class ExecutionResult:
    writes: list = field(default_factory=list)
    final: dict | None = None
    calls: list = field(default_factory=list)
    visits: list = field(default_factory=list)
    error: str | None = None
    classification: str = 'complete'
    reads: list = field(default_factory=list)
    entries: list = field(default_factory=list)
    write_events: list = field(default_factory=list)
    capabilities: list = field(default_factory=list)
    physical_reads: list = field(default_factory=list)
    hardware_events: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def semantic(self) -> dict:
        return dict(writes=self.writes, final=self.final, calls=self.calls)


class Machine:
    def __init__(self, data: bytes, program: dict, seed: int = 0,
                 max_steps: int = 20000, inputs: dict | None = None) -> None:
        self.data, self.image = data, Image(data)
        self.functions = {f['table']['index']: f for f in program['functions']}
        self.ctx = dict.fromkeys(('quotient', 'remainder', 'data_block', 'shift', 'fb_base',
                                  'io_attr', 'reg_block', 'io_mode', 'equal', 'above'), 0)
        self.ps = [(seed + i) & MASK for i in range(256)]
        self.scratch = [0] * 4096
        self.selectors = [0] * 8
        self.seed, self.accesses, self.steps, self.max_steps = seed, 0, 0, max_steps
        self.site, self.trace = (0, 0), []
        self.calls, self.visits, self.call_serial = [], [], 0
        self.reads, self.entries, self.write_events = [], [], []
        self.physical_reads, self.hardware_events, self.call_stack = [], [], []
        inputs = inputs or {}
        for index, value in inputs.get('parameters', {}).items():
            index = int(index)
            if not 0 <= index < len(self.ps):
                raise ValueError('parameter override outside input storage')
            self.ps[index] = value & MASK
        self.read_overrides = {}
        for item in inputs.get('reads', []):
            key = item['domain'], item['address']
            if key in self.read_overrides or not item['values']:
                raise ValueError('duplicate or empty hardware read override')
            if key[0] not in ('MMIO', 'PLL', 'MC'):
                raise ValueError('unknown hardware override domain')
            self.read_overrides[key] = [[value & MASK for value in item['values']], 0]
        self.methods = self.iio_methods()

    def iio_methods(self) -> dict[int, bytes]:
        table = next((t for t in self.image.tables if t['kind'] == 'data' and t['index'] == 23), None)
        if table is None:
            return {}
        raw = self.image.span(table['offset'], table['size'])
        methods, p = {}, 4
        lengths = (1, 2, 3, 3, 3, 3, 4, 4, 4, 3)
        while p < len(raw) and raw[p] == 1:
            method = raw[p + 1]
            p += 2
            start = p
            while p < len(raw) and raw[p] != 9:
                if raw[p] >= len(lengths):
                    raise ExecutionStopped('unknown IIO method opcode')
                p += lengths[raw[p]]
            if p + 3 > len(raw):
                raise ExecutionStopped('unterminated IIO method')
            methods[method] = raw[start:p + 3]
            p += 3
        return methods

    def hardware_event(self, event: str, domain: str, address: int, value: int) -> None:
        record = dict(event=event, sequence=len(self.hardware_events),
                      visit_index=len(self.visits) - 1,
                      call=self.call_stack[-1] if self.call_stack else 0,
                      parent_call=self.call_stack[-2] if len(self.call_stack) > 1 else 0,
                      table=self.site[0], offset=self.site[1], domain=domain,
                      address=address, value=value)
        self.hardware_events.append(record)
        if event == 'read':
            self.physical_reads.append(record.copy())

    def physical_read(self, domain: str, address: int) -> int:
        if domain == 'MMIO' and 0x80 <= address <= 0x8e and address % 2 == 0:
            value = self.selectors[(address - 0x80) // 2]
            self.hardware_event('read', domain, address, value)
            return value
        self.accesses += 1
        override = self.read_overrides.get((domain, address))
        if override:
            values, position = override
            override[1] += 1
            value = values[min(position, len(values) - 1)]
        else:
            value = ((address * 2654435761) ^ self.seed ^ (self.accesses * 0x9e3779b9)) & MASK
        self.hardware_event('read', domain, address, value)
        self.reads.append(dict(visit_index=len(self.visits) - 1, table=self.site[0], offset=self.site[1], domain=domain, address=address, value=value))
        return value

    def physical_write(self, domain: str, address: int, value: int) -> None:
        value &= MASK
        if domain == 'MMIO' and 0x80 <= address <= 0x8e and address % 2 == 0:
            self.selectors[(address - 0x80) // 2] = value
        self.hardware_event('write', domain, address, value)
        self.trace.append((self.site[0], self.site[1], domain, address, value))
        self.write_events.append(dict(visit_index=len(self.visits) - 1,
                                      call=self.visits[-1]["call"], write_index=len(self.trace) - 1))

    def iio(self, method: int, index: int, attr: int, value: int) -> int:
        if method not in self.methods:
            return 0
        raw, p, temp = self.methods[method], 0, 0xcdcdcdcd
        while True:
            op = raw[p]
            if op == 9:
                return temp
            if op == 0:
                p += 1
            elif op in (2, 3):
                address = int.from_bytes(raw[p + 1:p + 3], 'little')
                if op == 2:
                    temp = self.physical_read('MMIO', address)
                else:
                    self.physical_write('MMIO', address, temp)
                p += 3
            else:
                bits, low = raw[p + 1:p + 3]
                if not 1 <= bits <= 32 or low >= 32:
                    raise ExecutionStopped('undefined IIO shift')
                mask = (1 << bits) - 1
                if op in (4, 5):
                    temp = temp & ~(mask << low) if op == 4 else temp | (mask << low)
                    p += 3
                elif op in (6, 7, 8):
                    dest = raw[p + 3]
                    if dest >= 32:
                        raise ExecutionStopped('undefined IIO destination shift')
                    source = {6: index, 7: attr, 8: value}[op]
                    temp = (temp & ~(mask << dest)) | (((source >> low) & mask) << dest)
                    p += 4
                else:
                    raise ExecutionStopped('unsupported IIO operation')
                temp &= MASK

    def reg_read(self, mode: int, address: int, attr: int) -> int:
        if mode == 0:
            return self.physical_read('MMIO', address)
        return self.iio(mode & 0x7f, address, attr, 0) if mode & 0x80 else 0

    def reg_write(self, mode: int, address: int, attr: int, value: int) -> None:
        if mode == 0:
            self.physical_write('MMIO', address, value << 2 if address == 0 else value)
        elif mode & 0x80:
            self.iio(mode & 0xff, address, attr, value)

    def intrinsic(self, name: str, args: Sequence[int], local: dict) -> int | None:
        if name in ('u8', 'u16', 'u32', 'u64'):
            return args[0] & ((1 << int(name[1:])) - 1)
        if name == 'extract':
            value, low, bits = args
            return (value >> low) & ((1 << bits) - 1)
        if name == 'insert':
            old, value, low, bits = args
            mask = ((1 << bits) - 1) << low
            return ((old & ~mask) | ((value << low) & mask)) & MASK
        if name in ('shl32', 'shr32'):
            value, shift = args
            if not 0 <= shift < 32:
                raise ExecutionStopped('undefined shift count')
            return ((value << shift) if name == 'shl32' else (value & MASK) >> shift) & MASK
        if name == 'ws_bit':
            if not 0 <= args[0] < 31:
                raise ExecutionStopped('undefined signed mask shift')
            return 1 << args[0]
        if name in ('reg_read', 'reg_write'):
            return getattr(self, name)(*args)
        if name in ('pll_read', 'mc_read'):
            return self.physical_read(name.split('_')[0].upper(), args[0])
        if name in ('pll_write', 'mc_write'):
            self.physical_write(name.split('_')[0].upper(), *args)
            return 0
        if name in ('ps_read', 'ws_read', 'ps_write', 'ws_write'):
            base, index, count = args[:3]
            store = self.ps if name.startswith('ps') else local['workspace']
            if index >= count:
                return 0xcdcdcdcd if name.endswith('read') else 0
            pos = base + index
            if not 0 <= pos < len(store):
                raise ExecutionStopped('invalid parameter/workspace access')
            if name.endswith('read'):
                return store[pos]
            store[pos] = args[3]
            return 0
        if name in ('fb_read', 'fb_write'):
            base, index, size = args[:3]
            if base + 4 * index > size:
                return 0
            pos = base // 4 + index
            if pos >= len(self.scratch):
                raise ExecutionStopped('Linux scratch guard admits out-of-range access')
            if name.endswith('read'):
                return self.scratch[pos]
            self.scratch[pos] = args[3]
            return 0
        if name == 'rom_read32le':
            return int.from_bytes(self.image.span(args[0], 4), 'little')
        if name == 'rom_data_table_offset':
            master = self.image.u16(self.image.header + 32)
            return self.image.u16(master + 4 + args[0] * 2)
        if name == 'call_table':
            index, _, base, count = args
            self.call(index, base, count, local['depth'] + 1)
            return 0
        if name == 'abort_on_error':
            if args[0]:
                raise ExecutionStopped('callee failed')
            return 0
        if name in ('discard', 'delay_us', 'delay_ms', 'post_card', 'debug_output', 'beep'):
            return 0
        raise ExecutionStopped(f'unknown semantic intrinsic {name}')

    def expression(self, expr: dict, local: dict) -> int | None:
        kind, value, args = expr['kind'], expr['value'], expr['args']
        if kind == 'constant':
            result = value
        elif kind == 'variable':
            result = self.ctx[value[4:]] if value.startswith('ctx.') else local[value]
        elif kind == 'select':
            return self.expression(args[1] if self.expression(args[0], local) else args[2], local)
        elif kind == 'unary':
            arg = self.expression(args[0], local)
            result = ~arg if value == '~' else not arg
        elif kind == 'binary':
            left, right = [self.expression(a, local) for a in args]
            ops = {'+': operator.add, '-': operator.sub, '*': operator.mul,
                   '/': operator.floordiv, '%': operator.mod, '&': operator.and_,
                   '|': operator.or_, '^': operator.xor, '<<': operator.lshift,
                   '>>': operator.rshift, '==': operator.eq, '>': operator.gt,
                   '||': lambda a, b: bool(a or b)}
            result = ops[value](left, right)
        elif kind == 'intrinsic':
            result = self.intrinsic(value, [self.expression(a, local) for a in args], local)
        else:
            raise ExecutionStopped(f'unknown expression {kind}')
        return result & ((1 << expr['bits']) - 1) if isinstance(result, int) else result

    def assign(self, target: dict, value: int, local: dict) -> None:
        name = target['value']
        value &= (1 << target['bits']) - 1
        if name.startswith('ctx.'):
            self.ctx[name[4:]] = value
        else:
            local[name] = value

    def call(self, index: int, base: int = 0, count: int = 256, depth: int = 0) -> None:
        if depth >= 16:
            raise ExecutionStopped('call depth bound')
        if index not in self.functions:
            raise ExecutionStopped('missing lifted callee')
        function = self.functions[index]
        if not function['complete']:
            raise ExecutionStopped('incomplete lifted function')
        self.call_serial += 1
        call_id = self.call_serial
        self.call_stack.append(call_id)
        self.entries.append(dict(visit_index=len(self.visits), call=call_id, table=index, parameter_base=base,
                                 table_rom_offset=function['table']['offset'],
                                 parameter0=self.ps[base] if count else 0xcdcdcdcd,
                                 parameter1=self.ps[base + 1] if count > 1 else 0xcdcdcdcd,
                                 data_block=self.ctx['data_block'], reg_block=self.ctx['reg_block']))
        local = dict(PS=base, WS=0, PS_count=count, scratch_size_bytes=len(self.scratch) * 4,
                     ctx=self.ctx, workspace=[0] * function['workspace_dwords'], depth=depth)
        blocks = {b['offset']: b for b in function['blocks']}
        offset = 6
        while True:
            block = blocks[offset]
            by_source = {}
            for operation in block['operations']:
                by_source.setdefault(operation['source']['table_offset'], []).append(operation)
            for source in block['instructions']:
                self.steps += 1
                if self.steps > self.max_steps:
                    raise ExecutionStopped('step bound')
                self.site = index, source['table_offset']
                self.visits.append(dict(call=call_id, table=index, offset=self.site[1]))
                for operation in by_source.get(self.site[1], []):
                    kind = operation['kind']
                    if kind in ('assign', 'read'):
                        self.assign(operation['target'], self.expression(operation['value'], local), local)
                    elif kind in ('write', 'call', 'effect'):
                        result = self.intrinsic(operation['name'], [self.expression(a, local) for a in operation['arguments']], local)
                        if operation['target']:
                            self.assign(operation['target'], result, local)
                    elif kind != 'noop':
                        raise ExecutionStopped(f'unsupported operation {kind}')
            term = block['terminator']
            if term['kind'] == 'return':
                self.calls.append(dict(call=call_id, table=index, parameter_base=base,
                    parameter_count=count, result=0, workspace=local['workspace'][:],
                    parameters=self.ps[base:base + count], shared=self.ctx.copy()))
                self.call_stack.pop()
                return
            if term['kind'] == 'goto':
                offset = term['targets'][0]
            elif term['kind'] == 'branch':
                offset = term['targets'][0 if self.expression(term['condition'], local) else 1]
            elif term['kind'] == 'switch':
                value = self.expression(term['condition'], local)
                offset = next((target for case, target in term['cases'] if case == value), term['targets'][-1])
            else:
                raise ExecutionStopped('invalid CFG terminator')

    def result(self, error: str | None = None) -> ExecutionResult:
        classification = 'complete'
        if error:
            classification = ('truncated' if 'bound' in error else
                              'undefined-behavior' if 'undefined' in error else 'inconclusive')
        final = None if error else dict(shared=self.ctx.copy(), parameters=self.ps[:],
            scratch=self.scratch[:], selectors=self.selectors[:], accesses=self.accesses, result=0)
        return ExecutionResult(self.trace[:], final, self.calls[:], self.visits[:], error, classification,
                               self.reads[:], self.entries[:], self.write_events[:],
                               [RAW_HARDWARE_CAPABILITY], self.physical_reads[:], self.hardware_events[:])
