import copy
from pathlib import Path
import unittest

from radeation_cli.atom_decompile import decompile_rom
from tools.gcn_oracle.verify_atom_expressions import CheckedMachine


ROM = Path(__file__).resolve().parents[1] / 'bios/R9290X.Asus.4096.140805.rom'


class ExpressionVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = ROM.read_bytes()
        cls.program = decompile_rom(cls.data, table_index=1, explain=True).to_dict()
        cls.program['functions'] = decompile_rom(cls.data).to_dict()['functions']

    def test_observed_expression_values_match(self) -> None:
        machine = CheckedMachine(self.data, self.program, self.program['meaning'])
        machine.call(1)
        self.assertGreater(machine.checked, 0)
        self.assertFalse(machine.failures)
        self.assertTrue(machine.control['corrupted_claim_rejected'])

    def test_wrong_claim_is_rejected_without_changing_execution(self) -> None:
        meaning = copy.deepcopy(self.program['meaning'])
        claim = next(e for e in meaning['functions'][0]['expressions']
                     if e['role'] == 'ctx.io_mode' and e['value']['known_mask'])
        claim['value']['known_value'] ^= 1
        original = CheckedMachine(self.data, self.program, self.program['meaning'])
        changed = CheckedMachine(self.data, self.program, meaning)
        original.call(1)
        changed.call(1)
        self.assertTrue(changed.failures)
        self.assertEqual(original.result().semantic(), changed.result().semantic())


if __name__ == '__main__':
    unittest.main()
