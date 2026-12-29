"""Observable contracts and callsite explanations over synthetic and real IR."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from typing import Any

from radeation_cli.atombios.decompile import decompile_rom, lift_table, render_program
from radeation_cli.atombios.ir import Function, Operation, Program
from radeation_cli.atombios.meaning import AccessFact, FunctionSummary, Meaning, analyze_meaning


ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/R9290X.Asus.4096.140805.rom'


def function(body: str, index: int = 0, ps: int = 0, ws: int = 8) -> Function:
    code = bytes.fromhex(body)
    raw = (len(code) + 6).to_bytes(2, 'little') + bytes((1, 1, ws, ps)) + code
    return lift_table(raw, dict(index=index, offset=0x1000 + index * 0x100,
        size=len(raw), format=1, revision=1), present_tables={0, 1, 2})


def meaning(*functions: Function, **kwargs: Any) -> Meaning:
    p = Program('synthetic', list(functions), [], [], [], {})
    return analyze_meaning(p, **kwargs)


def access(summary: FunctionSummary, name: str) -> AccessFact:
    return next(a for a in summary.accesses if a.location == name)


class MeaningTests(unittest.TestCase):

    def test_caller_constants_callee_output_and_shifted_overlap(self) -> None:
        # Caller PS1 is callee PS0, which is incremented and returned in place.
        caller = function('02 05 01 07000000 52 01 02 01 00 01 5b', ps=4)
        callee = function('2c 05 00 03000000 5b', index=1)
        m = meaning(caller, callee)
        root, child = m.functions
        self.assertEqual(access(root, 'PS[0]').output.integer, 10)
        self.assertEqual(access(root, 'PS[1]').output.integer, 10)
        self.assertEqual(root.required_ps_dwords, 2)
        self.assertTrue(access(root, 'PS[0]').must_write_on_return)
        self.assertFalse(access(root, 'PS[1]').may_read_input)
        self.assertTrue(access(child, 'PS[0]').may_read_input)
        self.assertIsNone(access(child, 'PS[0]').output.integer)
        call = root.calls[0]
        self.assertEqual(call.parameter_shift_dwords, 1)
        self.assertEqual(dict(call.inputs)['PS[1]'].integer, 7)
        self.assertEqual(dict(call.outputs)['PS[1]'].integer, 10)
        self.assertEqual({s.table_index for s in dict(call.outputs)['PS[1]'].provenance}, {0, 1})
        serialized = m.to_dict()
        source_key = serialized['functions'][0]['calls'][0]['source']
        self.assertEqual(serialized['sources'][source_key]['table_index'], 0)

    def test_branches_join_and_must_output(self) -> None:
        # Branch to 19 or 9; both arms write PS0 and jump to 29.
        both = function('44 1300 02 05 00 07000000 43 1d00 02 05 00 07000000 43 1d00 5b')
        summary = meaning(both).functions[0]
        output = access(summary, 'PS[0]')
        self.assertEqual(output.output.integer, 7)
        self.assertTrue(output.must_write_on_return)
        # One branch returns without writing, so the output is only a may-write.
        one = function('44 1000 02 05 00 07000000 5b')
        output = access(meaning(one).functions[0], 'PS[0]')
        self.assertIsNone(output.output.integer)
        self.assertFalse(output.must_write_on_return)

    def test_loop_does_not_report_first_iteration_as_final(self) -> None:
        loop = function('2c 05 00 01000000 3d 05 00 03000000 49 0600 5b')
        summary = meaning(loop).functions[0]
        self.assertTrue(summary.complete)
        self.assertIsNone(access(summary, 'PS[0]').output.integer)
        self.assertTrue(access(summary, 'PS[0]').must_write_on_return)

    def test_recursive_call_forgets_shared_values(self) -> None:
        recursive = function('02 05 00 07000000 52 00 02 01 01 00 5b')
        summary = meaning(recursive).functions[0]
        self.assertFalse(summary.complete)
        self.assertIn('recursive call or call depth boundary', summary.limitations)
        self.assertIsNone(access(summary, 'PS[1]').output.integer)
        self.assertFalse(access(summary, 'PS[0]').must_write_on_return)

    def test_fresh_volatile_reads_and_partial_known_bits(self) -> None:
        # A prior write is no evidence for the following MMIO read value.
        f = function('01 05 1000 07000000 02 00 00 1000 02 00 01 1000 08 05 01 00000000 5b')
        summary = meaning(f).functions[0]
        self.assertIsNone(access(summary, 'PS[0]').output.integer)
        self.assertEqual(access(summary, 'PS[1]').output.integer, 0)
        read_values = [e.value for e in summary.expressions if e.role.startswith('r_')]
        self.assertTrue(all(v.integer is None for v in read_values[:2]))

    def test_unknown_effect_invalidates_prior_shared_facts(self) -> None:
        f = function('02 05 00 07000000 02 01 01 00 5b')
        source = f.blocks[0].operations[0].source
        f.blocks[0].operations.insert(1, Operation('effect', source, name='future_effect'))
        summary = meaning(f).functions[0]
        self.assertFalse(summary.complete)
        self.assertIsNone(access(summary, 'PS[1]').output.integer)

    def test_real_rom_preserves_ir_and_cli_explanations(self) -> None:
        raw = ROM.read_bytes()
        plain = decompile_rom(raw, 57)
        explained = decompile_rom(raw, 57, explain=True)
        self.assertEqual(plain.functions, explained.functions)
        self.assertEqual(len(explained.meaning.functions), 1)
        self.assertIn('Static meaning', render_program(explained))
        self.assertEqual(json.loads(json.dumps(explained.to_dict()))['meaning']['kind'], 'conditional-static-explanation')
        result = subprocess.run([sys.executable, '-m', 'radeation_cli.atombios.decompile', str(ROM),
            '--table', '57', '--explain', '--format', 'json'], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNotNone(json.loads(result.stdout)['meaning'])


if __name__ == '__main__':
    unittest.main()
