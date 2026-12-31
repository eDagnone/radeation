"""Find the x86 code of an ATOMBIOS image."""
from __future__ import annotations

from ...combios.native import Native

UTILITY_PIPELINE = 0  # The first entry of the data directory points to code for BIOS tools.


class AtomNative(Native):
    INT10 = 0x12
    SEGMENTS = ('cs', 'ds')  # The compiled C code of the bytecode interpreter runs with DS = CS.

    def _walk(self) -> None:
        super()._walk()
        directory = self.word(self.word(0x48) + 0x20)
        self._add(self.word(directory + 4 + 2 * UTILITY_PIPELINE), 'UtilityPipeLine')
        block = self.word(self.word(0x48) + 0xa)
        if self.data[block:block + 4] == b'PMID':  # VBE 3.0 tells programs to look for this.
            for at in (block + 4, block + 6):
                self._add(self.word(at), 'protected mode interface')
        self._follow_pointers()

    def _jump_table(self, table: int) -> None:
        """Read the routines of the bytecode interpreter for each opcode or operand size, or any other table.

        One table has the size of the instruction or its variant after each address.
        """
        jump = next(at for at, other in self.dispatches.items() if other == table)
        if self.code[jump].operands[0].segment == 'cs':
            return super()._jump_table(table)
        before = self.data[jump - 10:jump]
        size = 4 if b'\xc1\xe3\x02' in before else 3 if b'\x6b\xf0\x03' in before else 2
        first, targets = self.word(table) or self.word(table + size), {}
        for index in range(not self.word(table), 128):  # There is no opcode 0.
            entry = self.word(table + index * size)
            if abs(entry - first) > 0x2000 or not self._add(entry, f'jump table {table:#06x}'):
                break
            targets[index] = table + index * size
        self.jump_tables[table] = targets
