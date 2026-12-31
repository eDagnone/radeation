"""Find out which numbers in the x86 code of an ATOMBIOS image are addresses in the image."""
from __future__ import annotations

from collections.abc import Collection
from functools import cached_property

from ...combios.compiler.pointers import EMPTY, IMAGE, OTHER, Pointers, State, _after, _whole
from ...combios.x86 import Code, Memory
from .native import AtomNative

TEXTS = 0x500  # The header and the texts are in front of this. A smaller number that the code adds to a register is a place in a table.


class AtomPointers(Pointers):
    """COMBIOS code reads the image through CS. This code mostly does it through DS, so the value of DS matters.

    The code keeps the segments that it needs in variables of the image. One that the code never stores to has a fixed value,
    which is a segment of the system.
    """
    native: AtomNative

    def __init__(self, native: AtomNative, tables: Collection[int]) -> None:
        super().__init__(native, tables)
        self.called = {at: [native.word(word) for word in native.jump_tables[table].values()]
                       for at, table in native.dispatches.items() if table in native.jump_tables}
        self.reached = {target for targets in self.called.values() for target in targets}
        self.variables = {code.operands[0].offset for code in native.code.values() if code.operands and isinstance(code.operands[0], Memory)
                          and not code.operands[0].base and code.name not in ('cmp', 'test', 'push')}
        self.segments: set[int] = set()  # The variables with the segment of the image

    def roots(self) -> dict[int, State]:
        return {start: state for start, state in super().roots().items() if start not in self.reached}

    def following(self, state: State, code: Code) -> list[tuple[int, State]]:
        found = super().following(state, code)
        if code.name == 'mov' and isinstance(code.operands[0], str) and isinstance(source := code.operands[1], Memory) \
                and source.size == 2 and not source.base and self.in_image(source, state):
            known = IMAGE if source.offset in self.segments else None if source.offset in self.variables else OTHER
            if known:
                register = _whole(code.operands[0])
                found = [(at, (frozenset(item for item in new[0] if item[0] != register) | {(register, known)}, new[1])) for at, new in found]
        if code.name == 'call':  # Code that saves DS in a register over a call relies on the routine to keep it.
            saved = {item for item in state[0] if item[1] == IMAGE and item[0] not in ('ax', 'dx')}
            found[0] = code.end, (found[0][1][0] | saved, found[0][1][1])
            return found + [(target, (state[0], ())) for target in self.called.get(code.offset, ())]
        return found + [(target, _after(state, code)[0]) for target in self.called.get(code.offset, ())]

    @staticmethod
    def in_image(memory: Memory, state: State) -> bool:
        return (memory.segment == 'cs' or (memory.segment, IMAGE) in state[0]) and not (memory.base and 0 <= memory.offset < TEXTS)

    def is_address(self, start: Code, number: int) -> bool:
        return not (start.name == 'add' and number < TEXTS) and super().is_address(start, number)

    @cached_property
    def states(self) -> dict[int, State]:
        while True:
            states, found = self.find_states(), set()
            for at, code in self.native.code.items():
                state = states.get(at, EMPTY)
                if code.name == 'mov' and isinstance(target := code.operands[0], Memory) and not target.base and self.in_image(target, state) \
                        and isinstance(code.operands[1], str) and (code.operands[1] == 'cs' or (_whole(code.operands[1]), IMAGE) in state[0]):
                    found.add(target.offset)
            if found <= self.segments:
                return states
            self.segments |= found
