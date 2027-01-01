"""Find out which numbers in the x86 code of a COMBIOS image are addresses in the image, by what the code does with them."""
from __future__ import annotations

from collections import deque
from collections.abc import Collection
from functools import cached_property

from ...x86 import SEGMENTS, Code, Memory, string
from ..native import Native, get, written

STEPS = 4000  # Limit of instructions for each number
DATA = 0x1000  # Offsets in the BIOS data area are smaller, and so are registers of the card.
# The number that is followed, the segment of the image, its place in memory, a far pointer without its lower half, and any
# other number
ADDRESS, IMAGE, LINEAR, FAR, OTHER = 'address', 'image', 'linear', 'far', 'other'
BASES = 'bx', 'si', 'di', 'bp'  # The registers that can address memory
PUSHA = ('ax', 'cx', 'dx', 'bx', 'sp', 'bp', 'si', 'di')

# The registers that hold one of these, and the stack, which also has return addresses.
State = tuple[frozenset[tuple[str, str]], tuple[str | int | None, ...]]
EMPTY: State = frozenset(), ()


def _whole(register: str) -> str:
    """Return the 16-bit or segment register that a register belongs to."""
    if register not in SEGMENTS and register[-1] in 'lh':
        return register[0] + 'x'
    return register[-2:]


def _bases(memory: Memory) -> list[str]:
    return [_whole(part.partition('*')[0]) for part in memory.base.split('+') if part]


def _after(state: State, code: Code, possible: Collection[str] = ()) -> tuple[State, bool]:
    """Apply an instruction. The second result tells if it uses the address to access the image.

    The segment of an access is not always known. `possible` lists the segment registers for which that is enough.
    """
    values, stack = dict(state[0]), state[1]
    name, operands, kind = code.name, code.operands, string(code.name)

    def value(operand: object) -> str | None:
        if not isinstance(operand, str) or code.width == 1:
            return None
        return IMAGE if operand == 'cs' else values.get(_whole(operand))

    def put(register: str, new: str | int | None) -> None:
        values.pop(_whole(register), None)
        if isinstance(new, str) and code.width != 1:
            values[_whole(register)] = new

    def accessed(register: str, segment: str) -> bool:
        known = IMAGE if segment == 'cs' else values.get(segment)
        return values.get(register) == ADDRESS and (known == IMAGE or segment in possible and known != OTHER)

    used = any(accessed(register, operand.segment) for operand in operands if isinstance(operand, Memory) and name != 'lea'
               for register in _bases(operand))
    if kind:
        used |= kind in ('movs', 'cmps', 'lods', 'outs') and accessed('si', operands[0] if operands else 'ds')
        used |= kind in ('movs', 'cmps', 'stos', 'scas', 'ins') and accessed('di', 'es')
    used |= name == 'int' and accessed('bp', 'es')  # INT 10h writes the text at ES:BP.
    used |= name in ('jmp', 'call') and bool(operands) and value(operands[0]) == ADDRESS

    if name == 'push':
        stack = *stack, value(operands[0])
    elif name in ('pusha', 'pushad'):
        stack = *stack, *(values.get(register) for register in PUSHA)
    elif name.startswith('pushf'):
        stack = *stack, None
    elif name == 'pop':
        if isinstance(operands[0], str):
            put(operands[0], stack[-1] if stack else None)
        stack = stack[:-1]
    elif name in ('popa', 'popad'):
        for register, new in zip(PUSHA, stack[-8:] if len(stack) >= 8 else (None,) * 8):
            put(register, new)
        stack = stack[:-8]
    elif name.startswith('popf'):
        stack = stack[:-1]
    elif name in ('mov', 'movzx') and isinstance(operands[0], str):
        put(operands[0], OTHER if isinstance(operands[1], int) else value(operands[1]))
    elif name in ('xor', 'sub') and operands[0] == operands[1]:
        put(operands[0], OTHER)
    elif name == 'shl' and value(operands[0]) == IMAGE and (operands[1] == 4 or operands[1] == 16 and code.width == 4):
        put(operands[0], LINEAR if operands[1] == 4 else FAR)
    elif name == 'xchg' and isinstance(operands[0], str) and isinstance(operands[1], str):
        one, two = map(value, operands)
        put(operands[0], two)
        put(operands[1], one)
    elif name == 'lea':
        put(operands[0], ADDRESS if any(values.get(register) == ADDRESS for register in _bases(operands[1])) else None)
    elif name in ('add', 'sub') and operands[0] == 'sp' and isinstance(operands[1], int):  # Space for variables
        stack = stack[:-(operands[1] // 2)] if name == 'add' else (*stack, *(None,) * (operands[1] // 2))
    elif name in ('add', 'sub', 'inc', 'dec') and isinstance(operands[0], str):  # The sum with a distance is an address too.
        if value(operands[0]) != ADDRESS:
            put(operands[0], ADDRESS if name == 'add' and value(operands[1]) == ADDRESS else None)
    elif kind:  # SI and DI only move on. DI is still an address only if it was one for the write.
        elsewhere = kind in ('stos', 'movs') and values.get('es') != IMAGE
        for register in ('ax',) * (kind == 'lods') + ('cx',) * bool(code.repeat) + ('di',) * elsewhere:
            put(register, None)
    elif not (name in ('or', 'and') and operands[0] == operands[1]):
        for register in written(code):
            put(register, None)
    return (frozenset(values.items()), stack), used


def _merge(one: State, two: State) -> State:
    """Return what is true in both states. The stacks can have different lengths, but the last values are at the same place."""
    size = min(len(one[1]), len(two[1]))
    return one[0] & two[0], tuple(a if a == b else None for a, b in zip(one[1][len(one[1]) - size:], two[1][len(two[1]) - size:]))


class Pointers:
    called: dict[int, list[int]] = {}  # The routines that a call can reach through a table

    def __init__(self, native: Native, tables: Collection[int]) -> None:
        self.native, self.tables = native, tables

    @staticmethod
    def in_image(memory: Memory, state: State) -> bool:
        """Check if an access is to the image, because the code cannot be sure of any segment but its own."""
        return memory.segment == 'cs'

    @cached_property
    def callers(self) -> dict[int, set[int]]:
        """Return where the routines that contain an instruction can return to."""
        ends: dict[int, set[int]] = {}
        for code in self.native.code.values():
            if code.name == 'call' and code.target is not None:
                ends.setdefault(code.target, set()).add(code.end)
        found: dict[int, set[int]] = {}
        for start in self.native.routines:
            for at in self.native.body(start):
                found.setdefault(at, set()).update(ends.get(start, ()))
        return found

    def following(self, state: State, code: Code) -> list[tuple[int, State]]:
        """Return the instructions that can run next, with what is known then."""
        if code.name != 'call':
            after = _after(state, code)[0]
            return [(other, after) for other in self.native.successors(code)]
        # A routine restores the segments and the stack.
        back = code.end, (frozenset(item for item in state[0] if item[0] in SEGMENTS), state[1])
        return [back] if code.target is None else [back, (code.target, (state[0], ()))]

    def roots(self) -> dict[int, State]:
        """Return the code that something else than this code calls."""
        return {start: EMPTY for start, routine in self.native.routines.items() if routine.source != 'call'}

    @cached_property
    def states(self) -> dict[int, State]:
        """Return what is known to hold the segment of the image before each instruction, on every path to it."""
        return self.find_states()

    def find_states(self) -> dict[int, State]:
        native, states = self.native, self.roots()
        todo = list(states)
        while todo:
            at = todo.pop()
            for other, new in self.following(states[at], native.code[at]):
                if other not in native.code:
                    continue
                old = states.get(other)
                if old is not None:
                    new = _merge(old, new)
                if new != old:
                    states[other] = new
                    todo.append(other)
        return states

    def _stored(self, code: Code, value: int, held: dict[str, str]) -> bool:
        """Check if a number that the code stores is an address.

        The start of a table is one if it goes to a variable in the image. In other memory, the segment of the image has to
        be the other half of the pointer.
        """
        target, code_at = code.operands[0], self.native.code
        if target.segment == 'cs' and value in self.tables:
            return True
        near, at = [], code.offset
        for _ in range(8):
            at = next((other for other in self.native.predecessors.get(at, ()) if code_at[other].end == at), None)
            if at is None:
                break
            near.append(code_at[at])
        at = code.end
        while at in code_at and len(near) < 16 and code_at[at].falls_through:
            near.append(code_at[at])
            at = code_at[at].end
        for other in near:
            if other.name == 'mov' and isinstance(other.operands[0], Memory) and isinstance(other.operands[1], str):
                place, source = other.operands
                # The registers that a routine returns are on the stack in another order.
                if (place.segment, place.base) == (target.segment, target.base) and (source == 'cs' or held.get(source) == IMAGE) \
                        and (place.segment == 'ss' or place.offset == target.offset + 2):
                    return True
        return False

    def is_address(self, start: Code, number: int) -> bool:
        """Follow a number of an instruction through registers, the stack and calls until something uses it as an address."""
        native, target = self.native, start.operands[0]
        held, stack = self.states.get(start.offset, EMPTY)
        if start.width == 4:
            return start.name == 'add' and isinstance(target, str) and (_whole(target), LINEAR) in held
        if isinstance(target, Memory):
            return start.name == 'mov' and self._stored(start, number, dict(held))
        if target == 'sp':
            return start.name == 'mov' and ('ss', IMAGE) in held
        if start.name not in ('mov', 'add'):
            return False
        if start.name == 'mov' and (_whole(target), FAR) in held:  # The code pushes or stores both halves at once.
            return True
        # The code loads addresses straight into a register that can address memory. In other registers, numbers such as
        # pixel clocks look the same. The compiler lists those if they matter.
        if (start.name == 'mov' or number < DATA) and target not in BASES \
                or start.name == 'add' and get(native.known.get(start.offset, {}), target) is not None:
            return False
        return self._follow(start, number, large=start.name == 'mov' and number >= DATA)

    def comparisons(self, start: Code, number: int) -> set[int]:
        """Return the comparisons that a number of an instruction gets to."""
        found: set[int] = set()
        if start.name == 'mov' and start.operands[0] in BASES:
            self._follow(start, number, comparisons=found)
        return found

    def _follow(self, start: Code, number: int, large: bool = False, comparisons: set[int] | None = None) -> bool:
        """Return True at the first use as an address, or collect all comparisons."""
        native, target = self.native, start.operands[0]
        held, stack = self.states.get(start.offset, EMPTY)
        held = frozenset(item for item in held if item[0] != target) | {(target, ADDRESS)}
        todo, seen = deque([(start.end, (held, stack))]), set()
        while todo and len(seen) < STEPS:
            at, state = item = todo.popleft()
            code, (held, stack) = native.code.get(at), state
            if item in seen or code is None or ADDRESS not in stack and all(kind != ADDRESS for _, kind in held):
                continue
            seen.add(item)
            if code.name == 'shl' and code.operands[1] == 16 and code.width == 4 and (_whole(code.operands[0]), ADDRESS) in held:
                return False  # The code clears the upper half to make the number of a register of the card larger.
            # A large number is not an address of anything else, unless the segment is known to be another.
            others = self.states.get(at, EMPTY)[0]
            possible = [name for name in SEGMENTS if large and name != 'ss' and (name, OTHER) not in others]
            after, used = _after(state, code, possible)
            after = frozenset(item for item in after[0] if item[1] != OTHER or item[0] in SEGMENTS), after[1]
            if code.name == 'mov' and isinstance(code.operands[0], Memory) and isinstance(code.operands[1], str) \
                    and dict(held).get(code.operands[1]) == ADDRESS:
                used |= self._stored(code, number, dict(held))
            used |= code.offset in self.called and {('bp', ADDRESS), ('es', IMAGE)} <= held  # Some BIOSes do INT 10h like this.
            if code.name == 'ret':
                if not stack:
                    registers = dict(held)
                    # INT 10h calls also return an address in ES:DI or ES:BP.
                    used |= registers.get('es') == IMAGE and ADDRESS in (registers.get('di'), registers.get('bp'))
                    # A small number is more likely something else, so follow it to the direct caller only.
                    # A sum of small numbers is an offset that the caller still adds to something.
                    if start.name == 'mov' or number >= DATA:
                        todo += [(end, (held, () if number >= DATA else (None,))) for end in self.callers.get(at, ())]
                elif isinstance(stack[-1], int):
                    arguments = code.operands[0] // 2 if code.operands else 0
                    todo.append((stack[-1], (held, stack[:max(len(stack) - 1 - arguments, 0)])))
                else:
                    used |= stack[-1] == ADDRESS
            elif code.name == 'call' and code.target is not None:
                helper = native.helpers.get(code.target)
                if helper and helper.name.startswith('mmio_') and ('bx', ADDRESS) in held:
                    return False  # It is a register of the card.
                todo.append((code.target, (held, (*stack, code.end))))
            else:
                todo += [(other, after) for other in native.successors(code)]
            if comparisons is None and used:
                return True
            if comparisons is not None and code.name == 'cmp' and code.width == 2 and any((operand, ADDRESS) in held for operand in code.operands):
                comparisons.add(code.offset)
        return False
