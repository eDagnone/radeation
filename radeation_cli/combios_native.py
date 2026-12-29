"""Follow the x86 code of a COMBIOS image and find its routines, register accesses and script calls."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property
import re

from . import x86
from .combios import MMIO_LOOP, Script
from .x86 import Code, Memory

# State of the registers, one entry per byte. An unknown byte is absent. The upper half of a 32-bit register is one entry.
State = dict[str, int | str]
PARTS = {name: (name,) for name in x86.REG8}
PARTS.update({name + 'x': (name + 'l', name + 'h') for name in 'abcd'})
PARTS.update({name: (name + '.l', name + '.h') for name in ('si', 'di', 'bp', 'sp')})
PARTS.update({'e' + name: (*PARTS[name], name + '+') for name in x86.REG16})
SECTION = re.compile(rb'1COD|1INI(?:\?\?)?')  # Marks of the parts of the code that the BIOS checks and can discard.
IO = 'io'  # Value of DH while DX points to the I/O registers of the card.
FLAG_SETTERS = frozenset((*x86.ARITHMETIC, *x86.SHIFTS, 'test', 'neg', 'inc', 'dec', 'mul', 'imul', 'popf', 'clc',
                          'stc', 'cmc', 'cmpsb', 'cmpsw', 'scasb', 'scasw', 'bsf', 'bsr', 'bt', 'daa', 'das', 'aaa',
                          'aas', 'aam', 'aad', 'shld', 'shrd', 'sahf', 'call', 'callf', 'int', 'bts', 'btr', 'btc',
                          'div', 'idiv'))


def get(state: State, register: str) -> int | None:
    """Return the value of a register if every byte is known."""
    value = shift = 0
    for part in PARTS.get(register, (register,)):
        byte = state.get(part)
        if not isinstance(byte, int):
            return None
        value |= byte << shift
        shift += 8
    return value


def put(state: State, register: str, value: int | None) -> None:
    for part in PARTS.get(register, (register,)):
        if value is None:
            state.pop(part, None)
        else:
            state[part] = value & (0xffff if part.endswith('+') else 0xff)
            value >>= 8


def written(code: Code) -> tuple[str, ...]:
    """Return the registers that an instruction changes, except for the ones that `step` calculates."""
    name, operands = code.name, code.operands
    result = [operands[0]] if operands and isinstance(operands[0], str) and name not in (
        'cmp', 'test', 'push', 'out', 'bt', 'call', 'jmp', 'mul', 'div', 'idiv') else []
    if name == 'xchg' and isinstance(operands[1], str):
        result.append(operands[1])
    if name in ('mul', 'div', 'idiv') or name == 'imul' and len(operands) == 1:
        result += ['ax'] if code.width == 1 else ['eax', 'edx']
    if name in ('les', 'lds'):
        result.append(name[1:])
    if name[:-1] in ('movs', 'cmps', 'stos', 'scas', 'lods', 'ins', 'outs'):
        result += {'lods': ['si', x86.registers(code.width)[0]], 'outs': ['si'], 'stos': ['di'], 'scas': ['di'],
                   'ins': ['di']}.get(name[:-1], ['si', 'di'])
        if code.repeat:
            result.append('cx')
        result = [register for register in result if register not in x86.SEGMENTS]
    if name.startswith('loop'):
        result.append('cx')
    result += {'cbw': ['ah'], 'cwde': ['eax'], 'cwd': ['dx'], 'cdq': ['edx'], 'lahf': ['ah'], 'xlat': ['al'],
               'daa': ['al'], 'das': ['al'], 'aaa': ['ax'], 'aas': ['ax'], 'aam': ['ax'], 'aad': ['ax'],
               'leave': ['bp', 'sp']}.get(name, [])
    if name.startswith('popa') or name in ('call', 'callf', 'int'):
        result += [register for register in x86.REG32 if register != 'esp']
        if name in ('callf', 'int'):
            result += ['es', 'ds']
    return tuple(result)


def step(state: State, code: Code) -> None:
    """Apply one instruction to the known register bytes. The caller handles calls."""
    name, operands = code.name, code.operands
    if len(operands) == 2 and isinstance(operands[0], str) and operands[0] in PARTS:
        target, source = operands
        parts = PARTS[target]
        if name == 'mov' and isinstance(source, str) and source in PARTS:
            for part, other in zip(parts, PARTS[source]):
                state.pop(part, None)
                if other in state:
                    state[part] = state[other]
            return
        if name == 'xchg' and isinstance(source, str):
            for part, other in zip(parts, PARTS[source]):
                one, two = state.pop(part, None), state.pop(other, None)
                state.update({key: value for key, value in ((part, two), (other, one)) if value is not None})
            return
        if name in ('xor', 'sub') and target == source:
            put(state, target, 0)
            return
        value = source if isinstance(source, int) else get(state, source) if isinstance(source, str) else None
        if name == 'mov':
            put(state, target, value)
            return
        if name == 'lea' and isinstance(source, Memory):
            put(state, target, source.offset if not source.base else None)
            return
        if value is not None and name in ('add', 'sub', 'and', 'or', 'xor', 'shl', 'shr'):
            size = sum(2 if part.endswith('+') else 1 for part in parts)
            if name in ('and', 'or'):  # Some bytes can be known even if the others are not.
                for part in parts:
                    width = 0xffff if part.endswith('+') else 0xff
                    byte, old = value & width, state.pop(part, None)
                    value >>= width.bit_length()
                    if byte == (0 if name == 'and' else width):
                        state[part] = byte
                    elif byte == (width if name == 'and' else 0) and old is not None:
                        state[part] = old
                    elif isinstance(old, int):
                        state[part] = old & byte if name == 'and' else old | byte
                return
            old = get(state, target)
            new = None if old is None else {'add': old + value, 'sub': old - value, 'xor': old ^ value,
                                            'shl': old << (value & 31), 'shr': old >> (value & 31)}[name]
            if name == 'add' and old is None and target == 'dx' and isinstance(state.get('dl'), int) and state.get('dh') == IO:
                state['dl'] = state['dl'] + value & 0xff
                return
            put(state, target, None if new is None else new & (1 << 8 * size) - 1)
            return
    if name in ('inc', 'dec') and isinstance(operands[0], str):
        old = get(state, operands[0])
        put(state, operands[0], None if old is None else old + (1 if name == 'inc' else -1) & (1 << 8 * code.width) - 1)
        return
    for register in written(code):
        put(state, register, None)


# Port accesses that identify an access routine, with its name, arguments and result. B finds the I/O base, and rN and
# wN access N bytes of an I/O register, and D is the dummy read of the PLL. * is a register that depends on an argument. Emulation of every image with
# known register values confirmed them.
MMIO_HELPERS = {f'B r4:0 w4:0 {access}{size}:{4 + shift} w4:*': (
    f'mmio_{"read" if access == "r" else "write"}{size * 8}', f'bx + {shift}' if shift else 'bx',
    {1: 'al', 2: 'ax', 4: 'eax'}[size], access == 'r')
    for access in 'rw' for size in (1, 2, 4) for shift in range(0, 4, size)}
PLL_HELPERS = {
    'B w1:8 r1:* r1:8 w1:8 r4:c w1:8 w1:* w1:8': ('pll_update8', 'al, ch, ah', ''),
    'B w1:8 r1:* w1:* w1:8': ('pll_update8', 'al, ch, ah', ''),
    'B w1:8 r1:* r1:8 w1:8 r4:c w1:8': ('pll_read8', 'al', 'al'), 'B w1:8 r1:*': ('pll_read8', 'al', 'al'),
    'B w1:8 r2:* r1:8 w1:8 r4:c w1:8': ('pll_read16', 'al', 'ax'), 'B w1:8 r2:*': ('pll_read16', 'al', 'ax'),
    'B w1:8 r4:c r1:8 w1:8 r4:c w1:8': ('pll_read32', 'al', 'eax'), 'B w1:8 r4:c': ('pll_read32', 'al', 'eax'),
    'B w1:8 w4:c w1:8': ('pll_write32', 'ch, eax', ''), 'B r1:8 w1:8 w4:c w1:8': ('pll_write32', 'ch, eax', ''),
    'w1:8 w4:c w1:8': ('pll_write32', 'bl, eax', ''),
    'r1:8 w1:8 r4:c w1:8': ('pll_read_workaround', '', ''),
    'B w1:8 r1:* D': ('pll_read8', 'al', 'al'), 'B w1:8 r2:* D': ('pll_read16', 'al', 'ax'),
    'B w1:8 r4:c D': ('pll_read32', 'al', 'eax'), 'B w1:8 r1:* D w1:* w1:8': ('pll_update8', 'al, ch, ah', ''),
    'B r1:*': ('io_read8', 'dx', 'al'), 'B r2:*': ('io_read16', 'dx', 'ax'),
    'B w1:*': ('io_write8', 'dx, al', ''), 'B w2:*': ('io_write16', 'dx, ax', ''),
    'w1:p43 r1:p40 r1:p40': ('read_timer', '', 'ax'),
}
# Reads CRTC_GEN_CNTL and then the PLL data again. Linux calls this erratum of RV200 "PLL dummy reads".
DUMMY_READS = bytes.fromhex('5250b250ec585a3c01')
PIT_DELAY = 'w1:p43 r1:p40 r1:p40 w1:p43 r1:p40 r1:p40 jne'
RAM_LOOP = re.compile(rb'\x2e\xac\x3c\xff\x74.\x3c\x0f\x75', re.DOTALL)
RAM_WAIT = re.compile(rb'\xb9(..)\x49\x74..{3,6}\x24(.)\x3c.\x75', re.DOTALL)
RAM_TRAILER = re.compile(rb'\x2e\xac\x8a\xe0\xb0(.)\xb5(.)\xe8', re.DOTALL)


@dataclass(frozen=True)
class Helper:
    name: str
    arguments: str = ''
    result: str = ''


@dataclass
class Routine:
    offset: int
    source: str
    name: str = ''


@dataclass(frozen=True)
class Step:
    """A script that runs at startup."""
    call: ScriptCall
    path: tuple[int, ...]  # The calls that lead to it.
    optional: bool  # A branch can skip it.
    repeated: bool  # A loop can run it again.


@dataclass(frozen=True)
class ScriptCall:
    """A place that runs a script. The script is None if the code calculates its address."""
    offset: int
    kind: str
    script: int | None
    count: int = 1
    routine: int | None = None  # Set if the interpreter itself chooses the script.


class Native:
    """The reachable x86 code of one image."""

    def __init__(self, data: bytes | bytearray) -> None:
        pcir = int.from_bytes(data[0x18:0x1a], 'little')
        # Near code cannot reach data past the first 64 KB.
        self.image = bytes(data)
        self.data = bytes(data[:min(int.from_bytes(data[pcir + 16:pcir + 18], 'little') * 512, 0x10000)])
        self.code: dict[int, Code] = {}
        self.routines: dict[int, Routine] = {}
        self.jump_tables: dict[int, dict[int, int]] = {}  # The targets of each table, with the position of their word.
        self.dispatches: dict[int, int] = {}  # The table that each indirect jump uses.
        self.pointers: set[int] = set()  # Words with the address of an instruction.
        self._walk()
        self.predecessors: dict[int, list[int]] = {}
        for code in self.code.values():
            for after in self.successors(code):
                self.predecessors.setdefault(after, []).append(code.offset)
        self.helpers = {start: helper for start in self.routines if (helper := self._helper(start))}

    def word(self, offset: int) -> int:
        return int.from_bytes(self.data[offset:offset + 2], 'little')

    @staticmethod
    def successors(code: Code) -> Iterator[int]:
        """Return the instructions that can run next inside the routine."""
        if code.falls_through:
            yield code.end
        if code.target is not None and code.name != 'call':
            yield code.target

    def _add(self, offset: int, source: str) -> bool:
        """Decode everything that is reachable from an address. Reject it if any of that is not BIOS code."""
        found, todo = {}, [offset]
        while todo:
            at = todo.pop()
            while at not in self.code and at not in found:
                code = x86.decode(self.data, at) if at >= 0x50 or at == offset == 3 else None
                if code is None:
                    return False
                found[at] = code
                if code.target is not None:
                    todo.append(code.target)
                if not code.falls_through:
                    break
                at = code.end
        self.code.update(found)
        self.routines.setdefault(offset, Routine(offset, source))
        return True

    def _walk(self) -> None:
        self._add(3, 'entry point')
        self._add(self.word(self.word(0x48) + 8), 'INT 10h entry of the header')
        for at in (0x64, 0x68):
            if self.data[at] == 0xe9:
                self._add(at, 'fixed entry point')
        self._follow_pointers()
        for match in SECTION.finditer(self.data):
            starts = range(match.end(), match.end() + 4)  # Up to three other bytes come before the code.
            if not self.code.keys() & {*range(match.start() - 8, match.start()), *starts}:
                if start := next(filter(self._is_routine, starts), None):
                    self._add(start, f'section {match[0][:4].decode()}')
        self._follow_pointers()
        for code in self.code.values():
            if code.name == 'call' and code.target is not None:
                self.routines.setdefault(code.target, Routine(code.target, 'call'))

    def _follow_pointers(self) -> None:
        """Add the code that jump tables, stored addresses and interrupt vectors lead to."""
        done = set()
        while todo := [code for at, code in sorted(self.code.items()) if at not in done]:
            for code in todo:
                done.add(code.offset)
                target = code.operands[0] if code.operands else None
                if not isinstance(target, Memory):
                    continue
                if code.name in ('jmp', 'call', 'push') and target.segment == 'cs' and not target.base:
                    if self._add(self.word(target.offset), f'pointer {target.offset:#06x}'):
                        self.pointers.add(target.offset)
                elif code.name in ('jmp', 'call') and target.segment == 'cs' and target.base:
                    if table := target.offset & 0xffff or self._loaded(code, target.base):
                        self.dispatches[code.offset] = table
                        self._jump_table(table)
                elif (code.name == 'mov' and target.segment in ('ds', 'es') and not target.base and target.size == 2
                      and target.offset < 0x400 and not target.offset & 3 and isinstance(code.operands[1], int)
                      and 0x50 <= code.operands[1] < len(self.data) and code.operands[1] & 0xff00 != 0xf000):
                    self._add(code.operands[1], f'INT {target.offset // 4:02x}h handler')
            if len(done) == len(self.code):
                self._follow_registers()

    def _follow_registers(self) -> None:
        """Add the routines whose address the code passes in a register to a routine that calls it."""
        users = {register: {start for start in {code.target for code in self.code.values()} - {None}
                            if any(self.code[at].name == 'call' and self.code[at].operands == (register,)
                                   for at in self.body(start))}
                 for register in {code.operands[0] for code in self.code.values()
                                  if code.name == 'call' and code.operands and isinstance(code.operands[0], str)}}
        for at, code in list(self.code.items()):
            if code.name == 'mov' and code.operands[0] in users and isinstance(code.operands[1], int):
                following = code
                for _ in range(8):
                    following = self.code.get(following.end)
                    if following is None or following.name == 'mov' and following.operands[0] == code.operands[0]:
                        break
                    if following.target in users[code.operands[0]]:
                        if self._is_routine(code.operands[1]):
                            self._add(code.operands[1], f'address loaded at {at:#06x}')
                        break

    def _is_routine(self, start: int) -> bool:
        """Check for code up to a return, with calls only to addresses in the image."""
        at = start
        for _ in range(200):
            code = x86.decode(self.data, at)
            if code is None or self.data[at:at + 2] in (b'\0\0', b'\xff\xff') \
                    or code.target is not None and x86.decode(self.data, code.target) is None:
                return False
            if not code.falls_through:
                return at > start
            at = code.end
        return False

    def _loaded(self, jump: Code, register: str) -> int:
        """Return the table address that the instructions before a jump load into its register."""
        for at in range(jump.offset - 1, jump.offset - 40, -1):
            code = self.code.get(at)
            if code and code.name in ('mov', 'add') and code.operands[0] == register \
                    and isinstance(code.operands[1], int) and code.operands[1] >= 0x50:
                return code.operands[1]
        return 0

    def _jump_table(self, table: int) -> None:
        """Read a list of addresses up to the first one that is not code, or up to code that is known.

        A dispatcher can also search a list of numbers, each followed by an address. FFh ends that list.
        """
        data, targets = self.data, {}
        end = table
        while end < len(data) and data[end] != 0xff and table < self.word(end + 1) < table + 0x800:
            end += 3
        if end - table >= 9 and data[end] == 0xff:
            for at in range(table, end, 3):
                if self._add(self.word(at + 1), f'jump table {table:#06x}'):
                    targets[data[at]] = at + 1
        else:
            at, end = table, len(data)
            while at + 2 <= end and at not in self.code and at + 1 not in self.code:
                entry = self.word(at)
                if not self._add(entry, f'jump table {table:#06x}'):
                    break
                if entry > table:
                    end = min(end, entry)
                targets[len(targets)] = at
                at += 2
        if len(targets) >= len(self.jump_tables.get(table, ())) and targets:
            self.jump_tables[table] = targets

    def body(self, start: int) -> set[int]:
        """Return the instructions that a routine runs, without the routines that it calls."""
        found, todo = set(), [start]
        while todo:
            at = todo.pop()
            if at in self.code and at not in found:
                found.add(at)
                todo.extend(self.successors(self.code[at]))
        return found

    def trace(self, start: int, state: State | None = None, depth: int = 0) -> list[str]:
        """List the port accesses from an address up to a return, a loop or a branch."""
        state = {} if state is None else state
        events, seen, at = [], set(), start
        while at in self.code and at not in seen and len(events) < 24:
            seen.add(at)
            code = self.code[at]
            if code.name in ('in', 'out'):
                port, register = code.operands if code.name == 'out' else code.operands[::-1]
                if isinstance(port, int):
                    place = f'p{port:x}'
                elif state.get('dh') == IO or 'dh' not in state:
                    place = f'{state["dl"]:x}' if isinstance(state.get('dl'), int) else '*'
                else:
                    value = get(state, port)
                    place = '?' if value is None else f'p{value:x}'
                fixed = get(state, 'eax') if place == '0' and code.name == 'out' else None
                events.append(f'{"r" if code.name == "in" else "w"}{code.width}:{place}'
                              + (f'={fixed:x}' if fixed is not None else ''))
            if code.name == 'call':
                if code.target is None or depth > 3:
                    return [*events, 'call']
                if self.data.startswith(DUMMY_READS, code.target):
                    events.append('D')
                    put(state, 'eax', None)
                    at = code.end
                    continue
                inner = self.trace(code.target, dict(state), depth + 1)
                if self._finds_io_base(code.target):
                    events.append('B')
                    state.update(dl=0, dh=IO)
                else:
                    events += inner
            elif code.name in ('ret', 'retf', 'iret'):
                break
            elif code.target is not None and code.name != 'jmp':
                events.append(code.name)
                break
            else:
                step(state, code)
            at = code.target if code.name == 'jmp' and code.target is not None else code.end
        return events

    def _finds_io_base(self, start: int) -> bool:
        """Recognize the routine that loads DX with the saved I/O base, or searches for it."""
        at, loads = start, False
        for _ in range(8):
            code = self.code.get(at)
            if code is None:
                return False
            if code.name == 'mov' and code.operands[0] == 'dx' and isinstance(code.operands[1], Memory) \
                    and code.operands[1].segment == 'cs' and not code.operands[1].base:
                loads = True
            elif loads and code.name == 'or' and code.operands == ('dx', 'dx'):
                return True
            elif not loads and code.name not in ('pushf', 'push') and code.operands not in (('dx', 'gs'), ('dx', 'dx')) \
                    and code.name != 'jne':  # A copy in GS replaces the search.
                return False
            at = code.end
        return False

    def _helper(self, start: int) -> Helper | None:
        if self._finds_io_base(start):
            return Helper('io_base', '', 'dx')
        events = re.sub(r' r(\d):50 r\1:[*c]', ' D', ' '.join(self.trace(start)))  # RV200 reads the data port again.
        if events in MMIO_HELPERS:
            name, address, value, reads = MMIO_HELPERS[events]
            return Helper(name, address if reads else f'{address}, {value}', value if reads else '')
        if events in PLL_HELPERS:
            name, arguments, result = PLL_HELPERS[events]
            after = self.code.get(self.code[start].end)
            if name == 'pll_update8' and after and after.name == 'xor' and after.operands == ('ch', 'ch'):
                name, arguments = 'pll_write8', 'al, ah'
            return Helper(name, arguments, result)
        if delay := self._delay_unit(start):
            return Helper(f'{delay[0]}_delay', 'bx')
        if delay := self.delay(start):
            return Helper(f'{delay[0]}_delay_{delay[1]:x}')
        return None

    def _delay_unit(self, start: int) -> tuple[str, int] | None:
        """Recognize a routine that waits for BX ticks of the PC's timer, or BX times some ticks of a clock of the card."""
        code = self.code[start]
        if ' '.join(self.trace(start)) == PIT_DELAY and code.name == 'push' and self.code[code.end].name == 'push':
            return 'pit', 1
        if code.name == 'push' and code.operands == ('di',) and self.code[code.end].operands[:1] == ('di',) \
                and self.code[code.end].name == 'mov':  # A second routine takes the number of ticks from DI.
            code = self.code[self.code[code.end].end]
            unit = self.code[start + 1].operands[1]
            return ('clock', unit) if code.name == 'call' and self._counts_clock(code.target) else None
        return ('clock', 0x1b) if self._counts_clock(start, 0x1b) else None

    def _counts_clock(self, start: int, ticks: int | None = None) -> bool:
        """Recognize a wait for the test clock counter of PLL register 0x13."""
        at, reads = start, False
        for _ in range(64):
            code = self.code.get(at)
            dummy = code is not None and code.name == 'call' and self.data.startswith(DUMMY_READS, code.target or 0)
            if code is None or code.name == 'ret' or code.name == 'call' and at - start > 24 and not dummy:
                return False
            if code.name == 'cmp' and code.operands[0] == 'al':
                return reads and code.operands[1] == (ticks or 'ah') and self.code[self.code[code.end].end].name == 'loop'
            reads, at = code.name == 'in' or reads and (dummy or code.name == 'mov'), code.end
        return False

    def delay(self, start: int, state: State | None = None) -> tuple[str, int] | None:
        """Return the unit and the length of a fixed delay. A unit is one tick of the timer or of the test clock."""
        state, total, marks, at, kind = dict(state or {}), 0, {}, start, None
        for _ in range(24):
            code = self.code.get(at)
            if code is None:
                return None
            marks[at] = total
            if code.name == 'ret':
                return (kind, total) if kind else None
            if code.name == 'call' and code.target is not None:
                if unit := self._delay_unit(code.target):
                    ticks = get(state, 'bx')
                    if ticks is None:
                        return None
                    found = unit[0], ticks * unit[1]
                elif self._counts_clock(code.target):
                    ticks, unit = get(state, 'bx'), get(state, 'di')
                    if ticks is None or unit is None:
                        return None
                    found = 'clock', ticks * unit
                elif code.target == start or not (found := self.delay(code.target, state)):
                    return None
                if kind not in (None, found[0]):
                    return None
                kind, total = found[0], total + found[1]
            elif code.name == 'loop' and code.target in marks:
                count = get(state, 'cx')
                if count is None:
                    return None
                total = marks[code.target] + (total - marks[code.target]) * count
            elif code.name in ('in', 'out') or code.target is not None and code.name != 'jmp':
                return None
            else:
                step(state, code)
            at = code.target if code.name == 'jmp' and code.target is not None else code.end
        return None

    def after(self, state: State, code: Code) -> State:
        """Return the registers after an instruction. Access routines keep everything but their result."""
        state = dict(state)
        helper = self.helpers.get(code.target) if code.name == 'call' else None
        if helper is None:
            step(state, code)
        elif helper.name == 'io_base':
            state.update(dl=0, dh=IO)
        elif helper.result:
            put(state, helper.result, None)
        elif helper.name == 'pll_write32':
            for register in ('al', 'dl', 'dh'):
                state.pop(register, None)
        return state

    def flow(self, start: int) -> dict[int, State]:
        """Return the registers that are known before each instruction of a routine, on every path to it."""
        states, todo = {start: {}}, [start]
        while todo:
            at = todo.pop()
            after = self.after(states[at], self.code[at])
            for other in self.successors(self.code[at]):
                if other not in self.code:
                    continue
                old = states.get(other)
                new = after if old is None else {key: value for key, value in old.items() if after.get(key) == value}
                if old is None or len(new) != len(old):
                    states[other] = new
                    todo.append(other)
        return states

    @cached_property
    def known(self) -> dict[int, State]:
        """Return the registers that are known before every instruction, for all routines that run it."""
        result = {}
        for start in self.routines:
            for at, state in self.flow(start).items():
                old = result.get(at)
                result[at] = state if old is None else {k: v for k, v in old.items() if state.get(k) == v}
        return result

    @cached_property
    def removed_calls(self) -> list[int]:
        """Return the calls that the code replaces with NOPs after the first run, if this copy already has the NOPs."""
        return sorted({code.operands[0].offset for code in self.code.values()
                       if code.name == 'mov' and code.operands[1] == 0x9090 and isinstance(code.operands[0], Memory)
                       and code.operands[0].segment == 'cs' and not code.operands[0].base
                       and self.data[code.operands[0].offset:code.operands[0].offset + 3] == b'\x90' * 3})

    @cached_property
    def references(self) -> dict[int, list[int]]:
        """Return the numbers and addresses in the code that can point into the image, with their users."""
        found: dict[int, list[int]] = {}
        for at, code in self.code.items():
            for operand in code.operands:
                value = operand.offset & 0xffff if isinstance(operand, Memory) and operand.segment == 'cs' else (
                    operand if isinstance(operand, int) and code.name in ('mov', 'add', 'lea', 'push')
                    and code.operands[0] not in ('cx', 'dx', 'ecx', 'edx')
                    and not (code.name == 'mov' and code.width == 4) else None)
                if value is not None and 0x50 <= value < len(self.data):
                    found.setdefault(value, []).append(at)
        return found

    @cached_property
    def stores(self) -> dict[int, int]:
        """Return the addresses in the image that the code writes to, with the size of the value.

        This includes the first elements of arrays: `mov cs:[di+array], ax`, or `mov bx, array` and `mov cs:[bx], ax`, or
        `push cs`, `pop es` and `mov di, array`.
        """
        found, order = {}, sorted(self.code)
        for index, at in enumerate(order):
            code = self.code[at]
            if not code.operands or code.name in ('cmp', 'test', 'push', 'jmp', 'call', 'bt'):
                continue
            target = code.operands[0]
            if isinstance(target, Memory) and target.segment == 'cs' and (not target.base or target.offset & 0xffff >= 0x200):
                found[target.offset & 0xffff] = code.width
            elif code.name == 'mov' and target == 'di' and isinstance(code.operands[1], int) and \
                    b'\x0e\x07' in self.data[max(at - 8, 0):at]:
                found.setdefault(code.operands[1], 1)
            elif code.name == 'mov' and target in ('bx', 'si', 'di') and isinstance(code.operands[1], int):
                for following in order[index + 1:index + 16]:
                    other = self.code[following]
                    if not other.operands or other.name in ('cmp', 'test', 'push'):
                        continue
                    if other.operands[0] == target and other.name == 'mov':
                        break
                    if isinstance(other.operands[0], Memory) and other.operands[0].segment == 'cs' and \
                            other.operands[0].base == target and not other.operands[0].offset:
                        found.setdefault(code.operands[1], other.width)
        return found

    @cached_property
    def interpreters(self) -> dict[int, str]:
        """Return the addresses at which an interpreter reads the first command, with the kind of script."""
        from .combios_controls import PLL_INTERPRETER
        found = {}
        at = self.data.find(MMIO_LOOP)
        if at in self.code:
            found[at] = 'mmio'
        at = self.data.find(PLL_INTERPRETER[:8])
        if at + 3 in self.code:
            found[at + 3] = 'pll'
        found.update((match.start(), 'ram') for match in RAM_LOOP.finditer(self.data) if match.start() in self.code)
        return found

    @cached_property
    def script_calls(self) -> list[ScriptCall]:
        """Find where the code runs scripts, and which ones."""
        calls, interpret = [], {}
        for start in self.routines:
            states = None
            for loop, kind in self.interpreters.items():
                if loop not in self.body(start):
                    continue
                states = states or self.flow_to(start, loop)
                pointer = get(states, 'bx' if kind == 'mmio' else 'si')
                if pointer is None:
                    if start not in self.interpreters:
                        interpret[start] = kind
                else:
                    calls.append(ScriptCall(loop, kind, pointer, get(states, 'cx') or 1 if kind == 'ram' else 1, start))
        for at, code in sorted(self.code.items()):
            if code.name == 'call' and code.target in interpret and at in self.known:
                kind = interpret[code.target]
                calls.append(ScriptCall(at, kind, get(self.known[at], 'bx' if kind == 'mmio' else 'si')))
        return sorted(calls, key=lambda call: call.offset)

    def flow_to(self, start: int, end: int) -> State:
        """Return the registers that are known when a routine first reaches an address."""
        todo, seen = [(start, {})], set()
        while todo:
            at, state = todo.pop(0)
            if at == end:
                return state
            if at in seen or at not in self.code:
                continue
            seen.add(at)
            todo.extend((other, self.after(state, self.code[at])) for other in self.successors(self.code[at]))
        return {}

    @cached_property
    def pll_specials(self) -> dict[int, tuple]:
        """Return what the one-byte commands of the PLL interpreter do."""
        loop = next((at for at, kind in self.interpreters.items() if kind == 'pll'), None)
        result, at = {}, loop
        while at is not None and at in self.code and at < loop + 0x40:
            code, after = self.code[at], self.code.get(self.code[at].end)
            if code.name == 'cmp' and code.operands[0] == 'bl' and after and after.name == 'je':
                result[code.operands[1]] = self._pll_special(after.target)
            at = code.end
        return result

    def _pll_special(self, start: int) -> tuple:
        at, after = start, []
        while len(after) < 8 and at in self.code:
            after.append(self.code[at])
            if after[-1].name == 'jmp':
                break
            at = after[-1].end
        delays = [self.delay(code.target) for code in after if code.name == 'call']
        if len(delays) == len(after) - 1 and all(delays) and len({delay[0] for delay in delays}) == 1:
            return delays[0][0], sum(delay[1] for delay in delays)
        limited = after[0].name == 'dec'  # CX still holds the limit of commands.
        after = [code for code in after if code.name != 'dec' and code.operands != ('cx', 'cx')][limited:]
        if [code.name for code in after[:3]] != ['mov', 'call', 'test'] or len(after) < 4:
            return ('unknown',)
        index, mask, branch = after[0].operands[1], after[2].operands[1], after[3]
        helper = self.helpers.get(after[1].target)
        if not helper or helper.name != 'pll_read8' or branch.name not in ('je', 'jne'):
            return ('unknown',)
        register, shift = self.pll_byte(index)
        if branch.target == start:
            return 'wait', register, mask << shift, branch.name == 'je', limited
        if (register, shift, mask, branch.name) == (0x14, 24, 1, 'je'):
            return self._pll_reset(branch.end)
        return ('unknown',)

    @cached_property
    def pll_index_bits(self) -> int:
        """Return the size of a PLL register number. The access routines store a byte number above it."""
        for start, helper in self.helpers.items():
            if helper.name == 'pll_read8':
                for at in sorted(self.body(start)):
                    code = self.code[at]
                    if code.name == 'shr' and code.operands[0] == 'al':
                        return code.operands[1]
        return 6

    def pll_byte(self, index: int) -> tuple[int, int]:
        """Split the argument of a PLL access routine into the register number and the bit position of its byte."""
        bits = self.pll_index_bits
        return index & (1 << bits) - 1, (index >> bits & 3) * 8

    def _pll_reset(self, at: int) -> tuple:
        """Recognize the command that sets the memory clock source and then clears bit 24 of CLK_PWRMGT_CNTL."""
        state, waits, writes = {}, [], []
        while at in self.code and len(waits) < 5:
            code = self.code[at]
            helper = self.helpers.get(code.target) if code.name == 'call' else None
            if helper and helper.name in ('pll_write8', 'pll_update8'):
                writes.append((*self.pll_byte(get(state, 'al') or 0), get(state, 'ah'),
                               get(state, 'ch') if helper.name == 'pll_update8' else 0))
            elif delay := self.delay(code.target) if code.name == 'call' else None:
                waits.append(delay)
            if code.name == 'jmp':
                break
            state = self.after(state, code)
            at = code.end
        if writes == [(0x12, 0, 0x11, 0), (0x12, 8, 0x11, 0), (0x14, 24, 0, 0xfe)] and len(waits) == 4 and len(set(waits)) == 1:
            return ('reset', waits[0][0], waits[0][1] * 2)
        return ('unknown',)

    @cached_property
    def semantics(self) -> dict:
        """Describe how the code runs scripts, as far as it is recognized."""
        result = dict(delay=None, pll=self.pll_specials, ram_wait=None, ram_trailer=None)
        mmio = next((at for at, kind in self.interpreters.items() if kind == 'mmio'), None)
        if mmio is not None:
            for at in range(mmio, mmio + 0xa0):
                code = self.code.get(at)
                if code and code.name == 'call' and self.data[at - 4:at] == b'\x2e\x8b\x5f\x02':
                    result['delay'] = self._delay_unit(code.target)
        for at, kind in self.interpreters.items():
            if kind == 'ram':
                if wait := RAM_WAIT.search(self.data, at, at + 0x28):
                    result['ram_wait'] = wait[2][0], int.from_bytes(wait[1], 'little')
                if trailer := RAM_TRAILER.search(self.data, at + 8, at + 0x50):
                    result['ram_trailer'] = trailer[1][0], trailer[2][0]
        return result

    def scripts(self, known: Sequence[Script]) -> list[Script]:
        """Decode the scripts that only the code refers to, and one that only the header does."""
        from .combios import decode_script, mmio_delay_size
        found = {(script.kind, script.offset) for script in known}
        named = [(call.kind, call.script, f'{call.kind}_native_{call.script:04x}')
                 for call in self.script_calls if call.script is not None]
        header = self.word(0x48)
        if self.data[header + 6] >= 0x58 and (offset := self.word(header + 0x56)):
            named.append(('mmio', offset, 'mmio_header_56'))  # No code here runs it. Drivers might.
        result = []
        for kind, offset, name in sorted(named, key=lambda item: item[1]):
            if (kind, offset) in found:
                continue
            found.add((kind, offset))
            end = min((at for at in self.code if at > offset), default=len(self.data))
            result.append(decode_script(self.data, offset, kind, end=end, name=name,
                                        delay_size=mmio_delay_size(self.data) or 4))
        return result

    def _repeats(self, at: int) -> bool:
        """Check if an instruction can run again in the same call of its routine."""
        return any(at in self.body(following) for following in self.successors(self.code[at]))

    def _always(self, start: int, at: int) -> bool:
        """Check if every way through a routine passes an instruction."""
        seen, todo = {at}, [start] if start != at else []
        while todo:
            here = todo.pop()
            if here in seen or here not in self.code:
                continue
            seen.add(here)
            following = list(self.successors(self.code[here]))
            if not following:
                return False
            todo.extend(following)
        return True

    @cached_property
    def startup(self) -> list[Step]:
        """List the scripts in the order in which the code runs them at startup."""
        calls = defaultdict(list)
        for call in self.script_calls:
            calls[call.offset].append(call)
        reaches, found, active = {}, [], set()

        def runs(start: int) -> bool:
            if start not in reaches:
                reaches[start] = False
                body = self.body(start)
                reaches[start] = any(call.routine in (None, start) for at in body for call in calls.get(at, ())) or any(
                    [runs(self.code[at].target) for at in body
                     if self.code[at].name == 'call' and self.code[at].target is not None])
            return reaches[start]

        def visit(start: int, path: tuple[int, ...], optional: bool, repeated: bool) -> None:
            if start in active or not runs(start) or len(found) > 64:
                return
            active.add(start)
            seen, todo = set(), [start]
            while todo:
                at = todo.pop()
                if at in seen or at not in self.code:
                    continue
                seen.add(at)
                code = self.code[at]
                if here := [call for call in calls[at] if call.routine in (None, start)]:
                    skipped = optional or not self._always(start, at)
                    # An interpreter's own loop reads commands. Only a call can repeat a whole script.
                    again = repeated or here[0].routine is None and self._repeats(at)
                    found.extend(Step(call, path, skipped, again) for call in here)
                elif code.name == 'call' and code.target is not None and runs(code.target):
                    visit(code.target, (*path, at), optional or not self._always(start, at),
                          repeated or self._repeats(at))
                # The next instruction comes first, then the target of the branch.
                todo.extend(sorted(self.successors(code), key=lambda other: other == code.end))
            active.remove(start)

        visit(3, (), False, False)
        return found
