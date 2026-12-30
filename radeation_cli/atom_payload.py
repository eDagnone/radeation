"""Find the instructions that read a table's embedded PROCESS_DS data.

A command table reaches its own data with SET_DATA_BLOCK 0xff, which points
ctx.data_block (WS[0x42]) at the table, followed by arithmetic on that pointer.
This module executes the table on every path, including the tables it calls while
such a pointer is live. The table's bytes and ROM addresses are concrete;
parameters, hardware reads and other ROM data are unknown bits. Some of those paths
may be impossible, so the readers found are possible ones. Adding an unknown
index to the data pointer forks one path per possible value.

An index or loop that the code does not bound is limited to the next base address
the table uses, or to the end of the data. Such reads are marked `bounded=False`:
the reader and element width are known, the extent is inferred.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from functools import lru_cache
from typing import NamedTuple

from .atom_disasm import disassemble_table
from .atom_ir import Function
from .atom_rom_data import CODE_SPANS
from .binary import BiosError

MASK = 0xffffffff
# Distinct states kept per program point and data pointer before they are merged.
_STATES = 6
_STEPS = 200_000
_WIDTHS = {0x40: 32, 0x41: 32, 0x42: 16, 0x43: 8, 0x46: 32, 0x47: 16, 0x48: 16}
_POINTER = 0x42


class Value(NamedTuple):
    """Known bits of a dword. `step` divides it, which survives where bits cannot show it."""
    known: int
    bits: int
    step: int = 1

    @property
    def exact(self) -> bool:
        return self.known == MASK

    @property
    def high(self) -> int:
        return self.bits | MASK & ~self.known

    def extract(self, low: int, width: int) -> Value:
        mask = (1 << width) - 1
        whole = low == 0 and self.high <= mask
        return Value(self.known >> low & mask | MASK & ~mask, self.bits >> low & mask, self.step if whole else 1)

    def insert(self, low: int, width: int, value: Value) -> Value:
        mask = (1 << width) - 1 << low
        rest = self.known & ~mask, self.bits & ~mask
        whole = low == 0 and rest == (MASK & ~mask, 0)
        return Value(rest[0] | value.known << low & mask, rest[1] | value.bits << low & mask,
                     value.step if whole else 1)


UNKNOWN = Value(0, 0)
ZERO = Value(MASK, 0)


def _exact(value: int) -> Value:
    return Value(MASK, value & MASK)


def _below(limit: int) -> Value:
    """An unknown value that is at most `limit`."""
    return Value(MASK & ~((1 << limit.bit_length()) - 1), 0) if limit <= MASK else UNKNOWN


class Read(NamedTuple):
    offset: int
    size: int
    table_index: int
    instruction: int
    base: int
    bounded: bool


class State(NamedTuple):
    base: int  # Where the current walk or index started.
    bounded: bool
    equal: bool | None
    above: bool | None
    values: Mapping[tuple[str, int], Value]


def _merge(a: State, b: State) -> State:
    values = {}
    for key in a.values.keys() & b.values.keys():
        x, y = a.values[key], b.values[key]
        known = x.known & y.known & ~(x.bits ^ y.bits)
        values[key] = Value(known, x.bits & known, x.step if x.step == y.step else 1)
    return b._replace(bounded=a.bounded and b.bounded, values=values,
                      equal=b.equal if a.equal == b.equal else None,
                      above=b.above if a.above == b.above else None)


def _bitwise(name: str, a: Value, b: Value) -> Value:
    if name == 'AND':
        known = a.known & b.known | a.known & ~a.bits | b.known & ~b.bits
        return Value(known & MASK, a.bits & b.bits)
    if name == 'OR':
        return Value(a.known & b.known | a.bits | b.bits, a.bits | b.bits)
    known = a.known & b.known
    return Value(known, (a.bits ^ b.bits) & known)


def _add(a: Value, b: Value, sign: int) -> Value:
    if a.exact and b.exact:
        return _exact(a.bits + sign * b.bits)
    unknown = ~(a.known & b.known)
    low = (unknown & -unknown) - 1
    bound = _below(a.high + b.high).known if sign > 0 else 0
    return Value(bound & ~low | low, a.bits + sign * b.bits & low, a.step if a.step == b.step else 1)


def _shift(value: Value, count: Value, left: bool) -> Value:
    amount = count.bits & 0xff
    if not count.exact or amount > 31:
        return UNKNOWN
    if left:
        return Value((value.known << amount | (1 << amount) - 1) & MASK, value.bits << amount & MASK)
    return Value(value.known >> amount | MASK & ~(MASK >> amount), value.bits >> amount)


class _Explorer:
    def __init__(self, tables: dict[int, bytes], root: int, origin: int, spans: tuple[tuple[int, int], ...]) -> None:
        self.tables, self.root, self.raw, self.origin = tables, root, tables[root], origin
        self.code = {index: {i['offset']: i for i in disassemble_table(raw)['instructions']}
                     for index, raw in tables.items()}
        self.spans = tuple((origin + start, origin + end) for start, end in spans)
        self.reads: set[Read] = set()
        self.open: set[int] = set()  # Bases of walks that only the extent of the data stopped.
        self.lost = False  # Whether some reads of the data could not be recorded.
        self.bases = {origin + i['operands'][1]['value'] for i in self.code[root].values()
                      if i['name'] == 'ADD' and _is_pointer(i['operands'][0]) and i['operands'][1]['space'] == 'IMM'
                      and self.end(origin + i['operands'][1]['value'])}

    def end(self, address: int) -> int:
        """Return the end of the data span that holds an address, or 0."""
        return next((end for start, end in self.spans if start <= address < end), 0)

    def limit(self, address: int) -> int:
        end = self.end(address)
        return min((base for base in self.bases if address < base < end), default=end)

    def anchors(self, state: State) -> tuple:
        """Registers that hold addresses of this table's data. Merging them would lose the walk."""
        found = []
        for key, value in state.values.items():
            for low in (0, 16):
                address = value.bits >> low & 0xffff
                if value.known >> low & 0xffff == 0xffff and self.origin <= address < self.origin + len(self.raw):
                    if address == self.origin or self.end(address):
                        found.append((*key, low, address))
        return tuple(sorted(found))

    def run(self) -> bool:
        """Visit every path. False means that some reads can be missing."""
        pending = [(((self.root, 0, 0),), 6, State(0, True, None, None, {}))]
        seen: dict[tuple, list[State]] = {}
        for _ in range(_STEPS):
            if not pending:
                return not self.lost
            stack, offset, state = pending.pop()
            instruction = self.code[stack[-1][0]].get(offset)
            if instruction is None:
                continue
            anchors = self.anchors(state)
            states = seen.setdefault((stack, offset, anchors), [])
            if state in states:
                continue
            if len(states) >= _STATES:
                state = _merge(states[-1], state)
                if state == states[-1]:
                    continue
                states[-1] = state
            else:
                states.append(state)
            pending.extend(self.step(stack, state, instruction, bool(anchors)))
        return False

    def full(self, state: State, stack: tuple, operand: dict) -> Value:
        space, index = operand['space'], operand['value']
        if space == 'IMM':
            return _exact(index)
        if space == 'PS':
            return state.values.get(('PS', index + stack[-1][2]), UNKNOWN)
        if space == 'WS':
            if index in _WIDTHS:
                return state.values.get(('CTX', index), _below((1 << _WIDTHS[index]) - 1))
            if index in (0x44, 0x45):
                return UNKNOWN
            # Linux zeroes each table's workspace on entry.
            return state.values.get((f'WS{len(stack)}', index), ZERO if index < self.tables[stack[-1][0]][4] else UNKNOWN)
        if space == 'ID':
            pointer = state.values.get(('CTX', _POINTER), UNKNOWN)
            start = pointer.bits + index - self.origin
            if pointer.exact and 0 <= start < len(self.raw):
                raw = self.raw[start:start + 4]
                # The interpreter reads a dword, so the last few elements see bytes past the table.
                return Value((1 << 8 * len(raw)) - 1, int.from_bytes(raw, 'little'))
        return UNKNOWN

    def read(self, state: State, stack: tuple, instruction: dict, operand: dict) -> Value:
        if operand['space'] == 'IMM':
            return _exact(operand['value'])
        pointer = state.values.get(('CTX', _POINTER), UNKNOWN)
        if operand['space'] == 'ID' and pointer.exact:
            size = operand['bits'] // 8
            start = pointer.bits + operand['value'] + operand['low'] // 8
            if start + size <= self.end(start):
                self.reads.add(Read(start - self.origin, size, stack[-1][0], instruction['offset'],
                                    state.base - self.origin, state.bounded))
            elif self.end(start) or self.end(start + size - 1):
                self.lost = True  # The read is only partly in the data.
        return self.full(state, stack, operand).extract(operand['low'], operand['bits'])

    def store(self, state: State, stack: tuple, operand: dict, value: Value) -> State:
        space, index = operand['space'], operand['value']
        if space == 'PS':
            key = 'PS', index + stack[-1][2]
        elif space == 'WS' and index in _WIDTHS:
            key, value = ('CTX', index), value.extract(0, _WIDTHS[index])
        elif space == 'WS' and index not in (0x44, 0x45):
            key = f'WS{len(stack)}', index
        else:
            return state
        return state._replace(values={**state.values, key: value})

    def move(self, state: State, stack: tuple, instruction: dict, right: Value, value: Value) -> Iterator[State]:
        """Change the data pointer, forking when it gains an unknown index."""
        target, name = instruction['operands'][0], instruction['name']
        old = self.full(state, stack, target)
        limit = self.limit(state.base) if old.exact and self.end(state.base) else 0
        if value.exact:
            address = value.bits
            if not limit or name not in ('ADD', 'SUB') or instruction['operands'][1]['space'] == 'ID':
                state = state._replace(base=address, bounded=True)
            elif not state.base <= address <= limit:
                self.open.add(state.base)
                return
            yield self.store(state, stack, target, value)
            return
        if not limit or name not in ('ADD', 'SUB') or target['low']:
            self.lost |= old.exact and self.origin <= old.bits < self.origin + len(self.raw)
            yield self.store(state, stack, target, value)
            return
        source, sign = instruction['operands'][1], 1 if name == 'ADD' else -1
        candidates = range(0, limit - old.bits if sign > 0 else old.bits - state.base + 1, right.step)
        bounded = state.bounded and right.high < len(candidates)
        for amount in candidates:
            if (amount ^ right.bits) & right.known:
                continue
            address = old.insert(0, target['bits'], _exact(old.bits + sign * amount))
            if address.bits != old.bits + sign * amount:
                break  # An 8-bit ADD does not carry; no table relies on wrapping.
            choice = self.store(state._replace(bounded=bounded), stack, target, address)
            if source['space'] in ('PS', 'WS'):
                index = self.full(state, stack, source).insert(source['low'], source['bits'], _exact(amount))
                choice = self.store(choice, stack, source, index)
            yield choice

    def step(self, stack: tuple, state: State, instruction: dict, live: bool) -> Iterator[tuple[tuple, int, State]]:
        name, operands = instruction['name'], instruction['operands']
        if live and any(operand['space'] == 'ID' for operand in operands):
            pointer = state.values.get(('CTX', _POINTER), UNKNOWN)
            if pointer.exact and pointer.bits == self.limit(state.base):
                # A walk may stop here, but reading on would enter the next table.
                self.open.add(state.base)
                return
        following = instruction['offset'] + instruction['size']
        if name == 'EOT':
            if len(stack) > 1:
                workspace = f'WS{len(stack)}'
                values = {key: value for key, value in state.values.items() if key[0] != workspace}
                yield stack[:-1], stack[-1][1], state._replace(values=values)
            return
        if name == 'JUMP':
            equal, above = state.equal, state.above
            either = True if equal or above else False if equal is False and above is False else None
            wanted, flag = dict(ALWAYS=(True, True), EQUAL=(True, equal), NOT_EQUAL=(False, equal),
                                ABOVE=(True, above), BELOW_OR_EQUAL=(False, above),
                                ABOVE_OR_EQUAL=(True, either), BELOW=(False, either))[instruction['condition']]
            if flag is None or flag is wanted:
                yield stack, instruction['target'], state
            if flag is None or flag is not wanted:
                yield stack, following, state
            return
        if name == 'SWITCH':
            value = self.read(state, stack, instruction, operands[0])
            targets = [case['target'] for case in instruction['cases']
                       if not (case['value'] ^ value.bits) & value.known]
            if value.exact and targets:
                yield stack, targets[0], state
                return
            for target in dict.fromkeys((*targets, following)):
                yield stack, target, state
            return
        if name == 'CALL_TABLE':
            callee = instruction['call_table']
            if callee not in self.tables:
                pass  # Linux skips a call to an absent table.
            elif not live or any(frame[0] == callee for frame in stack):
                # Nothing in the callee can reach this payload. It may change PS, ctx and the flags.
                kept = {key: value for key, value in state.values.items() if key[0].startswith('WS')}
                state = state._replace(values=kept, equal=None, above=None)
            else:
                shift = (self.tables[stack[-1][0]][5] & 0x7f) // 4
                yield (*stack, (callee, following, stack[-1][2] + shift)), 6, state
                return
        elif name == 'SET_DATA_BLOCK':
            local = operands[0]['value'] == 255 and stack[-1][0] == self.root
            state = state._replace(base=self.origin, bounded=True, values={
                **state.values, ('CTX', _POINTER): _exact(self.origin) if local else _below(0xffff)})
        elif name == 'SET_FB_BASE':
            value = self.read(state, stack, instruction, operands[0])
            state = state._replace(values={**state.values, ('CTX', 0x46): value})
        elif name == 'SET_REG_BLOCK':
            state = state._replace(values={**state.values, ('CTX', 0x48): _exact(operands[0]['value'])})
        elif name in ('COMPARE', 'TEST'):
            left, right = (self.read(state, stack, instruction, operand) for operand in operands)
            if name == 'TEST':
                both = _bitwise('AND', left, right)
                state = state._replace(equal=False if both.bits else True if both.exact else None)
            else:
                differ = (left.bits ^ right.bits) & left.known & right.known
                state = state._replace(
                    equal=False if differ else True if left.exact and right.exact else None,
                    above=True if left.bits > right.high else False if left.high <= right.bits else None)
        elif len(operands) > 1 or name == 'CLEAR':
            target = operands[0]
            left = self.read(state, stack, instruction, target) if name != 'MOVE' else ZERO
            right = self.read(state, stack, instruction, operands[-1]) if name != 'CLEAR' else ZERO
            if name in ('MUL', 'MUL32', 'DIV', 'DIV32'):
                state = self.product(state, name, left, right)
            elif _is_pointer(target):
                value = self.result(state, stack, instruction, left, right)
                for moved in self.move(state, stack, instruction, right, value.extract(0, 16)):
                    yield stack, following, moved
                return
            else:
                state = self.store(state, stack, target, self.result(state, stack, instruction, left, right))
        yield stack, following, state

    def result(self, state: State, stack: tuple, instruction: dict, left: Value, right: Value) -> Value:
        name, target = instruction['name'], instruction['operands'][0]
        old = self.full(state, stack, target)
        if name in ('SHL', 'SHR'):
            value = _shift(old, right, name == 'SHL').extract(target['low'], target['bits'])
        elif name in ('SHIFT_LEFT', 'SHIFT_RIGHT'):
            value = _shift(left, right, name == 'SHIFT_LEFT')
        elif name in ('ADD', 'SUB'):
            value = _add(left, right, 1 if name == 'ADD' else -1)
        elif name == 'MASK':
            kept = _bitwise('AND', left, _exact(instruction['operands'][1]['value']))
            value = _bitwise('OR', kept, right)
        elif name in ('AND', 'OR', 'XOR'):
            value = _bitwise(name, left, right)
        else:
            value = right
        return old.insert(target['low'], target['bits'], value)

    @staticmethod
    def product(state: State, name: str, left: Value, right: Value) -> State:
        low = high = UNKNOWN
        if name.startswith('MUL'):
            low = _below(left.high * right.high)
            if left.exact and right.exact:
                low, high = _exact(left.bits * right.bits), _exact(left.bits * right.bits >> 32)
            elif left.exact or right.exact:
                low = low._replace(step=max(1, left.bits if left.exact else right.bits))
        values = {**state.values, ('CTX', 0x40): low}
        if name != 'MUL':
            values['CTX', 0x41] = high
        return state._replace(values=values)


def _is_pointer(operand: dict) -> bool:
    return operand['space'] == 'WS' and operand['value'] == _POINTER


@lru_cache(maxsize=512)
def payload_reads(tables: tuple[tuple[int, bytes], ...], origin: int, spans: tuple[tuple[int, int], ...]
                  ) -> tuple[tuple[Read, ...], bool]:
    """Return reads of the first table's data spans, and whether the search for them was complete.

    `tables` holds the owner, at ROM address `origin`, then each table it can call.
    """
    explorer = _Explorer(dict(tables), tables[0][0], origin, spans)
    complete = explorer.run()
    opened = {base - origin for base in explorer.open}
    return tuple(sorted(read._replace(bounded=read.bounded and read.base not in opened)
                        for read in explorer.reads)), complete


@lru_cache(maxsize=1024)
def _callees(raw: bytes) -> tuple[int, ...]:
    try:
        return tuple(sorted({i['call_table'] for i in disassemble_table(raw)['instructions'] if 'call_table' in i}))
    except BiosError:
        return ()


def call_closure(tables: Mapping[int, bytes], root: int) -> tuple[tuple[int, bytes], ...]:
    found, pending = {root: tables[root]}, [root]
    while pending:
        for callee in _callees(found[pending.pop()]):
            if callee in tables and callee not in found:
                found[callee] = tables[callee]
                pending.append(callee)
    return ((root, found.pop(root)), *sorted(found.items()))


def _elements(reads: tuple[Read, ...]) -> list[tuple[int, int, tuple[str, ...], int, bool]]:
    """Cut the bytes read into elements: offset, size, readers, base and boundedness."""
    starting, covering = {}, {}
    for read in reads:
        starting.setdefault(read.offset, []).append(read)
        for offset in range(read.offset, read.offset + read.size):
            covering.setdefault(offset, []).append(read)
    elements, cursor = [], -1
    for offset in sorted(covering):
        if offset < cursor:
            continue
        # A byte that only an overlapping read covers becomes its own element.
        size = max((read.size for read in starting.get(offset, ())), default=1)
        found = [read for read in starting.get(offset, covering[offset]) if size == 1 or read.size == size]
        elements.append((offset, size, tuple(f't{t}+{i:#x}' for t, i in sorted({r[2:4] for r in found})),
                         max(read.base for read in found), any(read.bounded for read in found)))
        cursor = offset + size
    return elements


def _repeats(elements: list, start: int, length: int) -> int:
    """Count how often elements[start:start + length] repeats at a constant stride.

    Repeated members share a reader, not all of them: code often reads the last
    member of one record as the first of the next.
    """
    if start + length >= len(elements):
        return 1
    stride = elements[start + length][0] - elements[start][0]
    index = start + length
    while index < len(elements):
        first, element = elements[start + (index - start) % length], elements[index]
        if (element[0] != first[0] + stride * ((index - start) // length) or element[1] != first[1]
                or element[3] != first[3] or set(element[2]).isdisjoint(first[2])):
            break
        index += 1
    return (index - start) // length


def _records(raw: bytes, table: dict, reads: tuple[Read, ...]) -> list[dict]:
    """Group elements with the same readers and a constant stride into arrays of records."""
    elements, records, start = _elements(reads), [], 0
    while start < len(elements):
        length, count = max(((n, _repeats(elements, start, n)) for n in range(1, 25)),
                            key=lambda shape: (shape[0] * shape[1] if shape[1] > 1 else 0, -shape[0]))
        if count == 1:
            # No array starts here: keep one structure up to the next base address or array.
            while start + length < len(elements) and elements[start + length][3] == elements[start][3] and all(
                    _repeats(elements, start + length, n) < 3 for n in range(1, 25)):
                length += 1
        used = elements[start:start + length * count]
        first, stop = used[0][0], used[-1][0] + used[-1][1]
        records.append(dict(
            offset=first, rom_offset=table['offset'] + first, size=stop - first, count=count,
            stride=used[length][0] - first if count > 1 else stop - first,
            members=[dict(offset=e[0] - first, size=e[1], readers=sorted({r for same in used[n::length] for r in same[2]}))
                     for n, e in enumerate(used[:length])],
            values=[[int.from_bytes(raw[e[0]:e[0] + e[1]], 'little') for e in used[n:n + length]]
                    for n in range(0, len(used), length)],
            extent='bounded' if all(e[4] for e in used) else 'inferred'))
        start += length * count
    return records


def resolve_data(function: Function, tables: Mapping[int, bytes]) -> None:
    """Describe the function's embedded data by the instructions that read it."""
    table = function.table
    raw = tables[table['index']]
    code = {offset for span in function.classified_spans if span['classification'] in (*CODE_SPANS, 'patch_stamp')
            for offset in range(span['offset'], span['offset'] + span['size'])}
    skipped = {offset for data in function.embedded_data for offset in range(data['offset'], data['offset'] + data['size'])}
    code |= {offset for source in function.instructions
             for offset in range(source.table_offset, source.table_offset + source.size)} - skipped
    spans = _runs(set(range(6, len(raw))) - code)
    reads, complete = (payload_reads(call_closure(tables, table['index']), table['offset'], spans)
                       if spans else ((), True))
    function.data_records = _records(raw, table, reads)
    read = {offset for item in reads for offset in range(item.offset, item.offset + item.size)}

    def pieces(found: list[dict]) -> Iterator[dict]:
        for span in found:
            for start, end in _runs(set(range(span['offset'], span['offset'] + span['size'])) - read):
                yield dict(offset=start, rom_offset=table['offset'] + start, size=end - start,
                           raw=raw[start:end].hex(), classification=span['classification'])

    payloads = [dict(span['payload'], classification='unread' if complete else 'unknown')
                for span in function.classified_spans if 'payload' in span]
    function.unread_spans = list(pieces(payloads))
    function.unknown_spans = list(pieces(function.unknown_spans))


def _runs(offsets: set[int]) -> tuple[tuple[int, int], ...]:
    runs = []
    for offset in sorted(offsets):
        if runs and runs[-1][1] == offset:
            runs[-1][1] += 1
        else:
            runs.append([offset, offset + 1])
    return tuple(map(tuple, runs))
