"""Observable contracts and callsite explanations over synthetic and real IR."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from typing import Any

from radeation_cli.atom_decompile import decompile_rom, lift_table, render_program
from radeation_cli.atom_ir import Function, Operation, Program
from radeation_cli.atom_meaning import AccessFact, FunctionSummary, Meaning, analyze_meaning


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
    def test_overlapping_callee_writes_use_the_updated_parameter(self) -> None:
        caller = function('03 05 00 63000000 02 05 01 04000000 02 05 02 08000000 52 01 5b')
        callee = function('02 02 00 00 02 01 01 02 02 01 02 01 5b', index=1)
        summary = meaning(caller, callee).functions[0]
        self.assertEqual([access(summary, f'PS[{i}]').output.integer for i in range(3)], [0, 8, 8])

    def test_output_claim_check_rejects_corruption_and_respects_bounds(self) -> None:
        from tools.gcn_oracle.verify_atom_meaning import check_frame
        summary = meaning(function('02 05 00 07000000 5b')).to_dict()['functions'][0]
        frame = dict(parameter_count=1, parameters=[7], shared={})
        checked, failures = check_frame(summary, frame)
        self.assertEqual(len(checked), 1)
        self.assertFalse(failures)
        frame['parameters'][0] = 6
        self.assertEqual(check_frame(summary, frame)[1][0]['location'], 'PS[0]')
        frame['parameter_count'] = 0
        self.assertEqual(check_frame(summary, frame), ([], []))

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

    def test_fresh_workspace_and_shared_context(self) -> None:
        caller = function('03 05 00 55000000 03 05 43 02000000 52 01 02 02 01 00 5b')
        callee = function('02 02 00 00 03 05 43 03000000 5b', index=1)
        summary = meaning(caller, callee).functions[0]
        self.assertEqual(access(summary, 'PS[0]').output.integer, 0)
        self.assertEqual(access(summary, 'PS[1]').output.integer, 0x55)
        self.assertEqual(access(summary, 'ctx.shift').output.integer, 3)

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

    def test_out_of_range_workspace_and_parameter_precondition(self) -> None:
        f = function('02 02 00 00 5b', ws=0)
        summary = meaning(f).functions[0]
        self.assertEqual(access(summary, 'PS[0]').output.integer, 0xcdcdcdcd)
        self.assertEqual(summary.required_ps_dwords, 1)
        self.assertIn('PS_count >= required_ps_dwords', summary.assumptions[0])

    def test_bound_returns_unknown_and_never_must_claim(self) -> None:
        f = function('02 05 00 07000000 43 1000 02 05 01 08000000 5b')
        summary = meaning(f, max_steps=1).functions[0]
        self.assertFalse(summary.complete)
        self.assertTrue(all(not a.must_write_on_return for a in summary.accesses))

    def test_profile_names_fields_and_indirect_selector_provenance(self) -> None:
        # MMIO selector 0x80 := 0x1234; data 0x81 := 3.
        f = function('37 0000 3a 0000 01 05 8000 34120000 01 05 8100 03000000 5b')
        profile = dict(indirect_pairs=[dict(index=128, data=129, domain='SMC')],
            registers={'SMC': {'4660': dict(name='CONFIG', fields=[dict(name='ENABLE', mask=1, shift=0)])}},
            sources={'test.h': {'url': 'https://example.invalid/test.h'}})
        summary = meaning(f, profile=profile).functions[0]
        register = summary.registers[-1]
        self.assertEqual((register.domain, register.name), ('SMC', 'CONFIG'))
        self.assertEqual(register.fields[0]['value'], 1)
        self.assertGreaterEqual(len(register.address.provenance), 2)

    def test_unresolved_iio_read_and_write_forget_selector(self) -> None:
        profile = dict(indirect_pairs=[dict(index=128, data=129, domain='SMC')])
        for middle in ('01 05 9000 00000000', '02 00 00 9000'):
            with self.subTest(middle=middle):
                f = function('37 0000 3a 0000 01 05 8000 34120000 37 0100 '
                             + middle + ' 37 0000 01 05 8100 03000000 5b')
                summary = meaning(f, profile=profile).functions[0]
                self.assertEqual(summary.registers[-1].domain, 'SMC')
                self.assertIsNone(summary.registers[-1].address.integer)

    def test_input_on_nonreturning_path_is_still_a_may_input(self) -> None:
        # One arm reads PS0 forever; the other immediately returns.
        f = function('44 1000 02 01 01 00 43 0900 5b')
        summary = meaning(f).functions[0]
        self.assertTrue(summary.has_analyzed_return)
        self.assertTrue(access(summary, 'PS[0]').may_read_input)
        self.assertFalse(access(summary, 'PS[0]').must_read_input_on_return)

    def test_nonreturning_call_does_not_hide_other_returning_arm(self) -> None:
        caller = function('44 0e00 52 01 43 0e00 5b')
        child = function('43 0600', index=1)
        summary = meaning(caller, child).functions[0]
        self.assertTrue(summary.has_analyzed_return)

    def test_real_register_fields_require_explicit_public_context(self) -> None:
        p = decompile_rom(ROM.read_bytes(), 71, profile='hawaii', explain_public_entry=True)
        summary = p.meaning.functions[0]
        effect = next(r for r in summary.registers if r.name == 'GENERAL_PWRMGT')
        self.assertIsNone(effect.value.integer)
        fields = {f['name']: f['value'] for f in effect.fields}
        self.assertEqual(fields['GPU_COUNTER_OFF'], 0)
        self.assertEqual(fields['GPU_COUNTER_INTF_OFF'], 0)
        self.assertEqual(effect.address.integer, 0xc0200000)
        self.assertEqual(dict(summary.entry_context)['reg_block'], 0)
        self.assertTrue(any('smu_7_0_1_sh_mask.h' == name for name, _ in effect.definition_sources))

    def test_real_rom_preserves_ir_and_cli_explanations(self) -> None:
        raw = ROM.read_bytes()
        plain = decompile_rom(raw, 57)
        explained = decompile_rom(raw, 57, explain=True)
        self.assertEqual(plain.functions, explained.functions)
        self.assertEqual(len(explained.meaning.functions), 1)
        self.assertIn('Static meaning', render_program(explained))
        self.assertEqual(json.loads(json.dumps(explained.to_dict()))['meaning']['kind'], 'conditional-static-explanation')
        result = subprocess.run([sys.executable, '-m', 'radeation_cli.atom_decompile', str(ROM),
            '--table', '57', '--explain', '--format', 'json'], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNotNone(json.loads(result.stdout)['meaning'])


if __name__ == '__main__':
    unittest.main()
