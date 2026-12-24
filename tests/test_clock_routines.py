from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from radeation_cli.atom_capabilities import supported
from radeation_cli.atom_setting_callers import caller_summaries
from tools.gcn_oracle.verify_clock_routines import check_mode3_static
from radeation_cli.atom_clock_routines import bind_reads, mode3_effects, routine_return
from radeation_cli.atom_decompile import decompile_rom, render_program
from radeation_cli.atom_descriptors import decode_descriptors
from radeation_cli.atom_settings import explain_callers, explain_clock_callers, observe_clock_writes
from radeation_cli.binary import Image
from radeation_cli.setting_expr import evaluate, op
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_atom_settings import check_routine_returns, verify

ROOT = Path(__file__).resolve().parents[1]
HAWAII = ROOT / 'bios/R9290X.Asus.4096.140805.rom'
TONGA = ROOT / 'bios/R9285.Gigabyte.2048.F4.rom'
TAHITI = ROOT / 'bios/R9280X.Sapphire.3072.140727.rom'


class ClockRoutineTests(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = HAWAII.read_bytes()
        cls.program = decompile_rom(cls.data).to_dict()
        cls.report = decode_descriptors(cls.data)

    def execute48(self, first, selector, data=None):
        data = data or self.data
        return execute(data, decompile_rom(data).to_dict(), 48, 0,
            dict(reads=[dict(domain='MMIO', address=0x83, values=[first, selector << 8])]))

    def test_lookup_thresholds_widths_and_context_are_independent(self) -> None:
        summary = routine_return(self.report)
        self.assertEqual([int.from_bytes(bytes.fromhex(r.fields[1].raw), 'little') for r in summary.rows], [0, 7, 63, 95, 127])
        for selector in (0, 1, 7, 8, 63, 64, 95, 96, 127):
            for first in (0, 16, 0xffffff, 0x3ffffff, ((1 << 32) // 2700) << 4, (((1 << 32) // 2700) + 1) << 4):
                result = self.execute48(first, selector)
                check, = check_routine_returns(self.report, result, result)
                self.assertEqual(check['status'], 'match')
                self.assertIsNone(check['difference'])
                self.assertTrue(all(c['difference'] is None for c in check['context']))
                self.assertIsNone(check['write_difference'])
        unknown = evaluate(summary.expression, {summary.reads[0].expression.value: 100, summary.reads[1].expression.value: 128 << 8})
        self.assertNotEqual(unknown[0], 0xffffffff)

    def test_row_values_are_decoded_and_zero_divisor_is_zero(self) -> None:
        summary = routine_return(self.report)
        changed = bytearray(self.data)
        offset = summary.rows[0].source.rom_offset
        changed[offset:offset + 2] = b'\0\0'
        result = self.execute48(0xffffff, 0, bytes(changed))
        report = decode_descriptors(bytes(changed))
        check, = check_routine_returns(report, result, result)
        self.assertEqual((check['predicted'], check['actual']), (0, 0))
        self.assertTrue(all(c['difference'] is None for c in check['context']))
        changed[offset:offset + 8] = b'\xff\xff\0\0\xff\xff\xff\xff'
        result = self.execute48(0xffffff, 0, bytes(changed))
        check, = check_routine_returns(decode_descriptors(bytes(changed)), result, result)
        self.assertIsNone(check['difference'])

    def test_tahiti_test_read_and_divisor_read_are_distinct(self) -> None:
        data = TAHITI.read_bytes()
        report = decode_descriptors(data)
        for test, divisor in ((0, 0x200000), (0x100000, 0), (0x100000, 0x200000)):
            result = execute(data, decompile_rom(data).to_dict(), 48, 0,
                dict(reads=[dict(domain='MMIO', address=0x182, values=[0x3ffffff]),
                           dict(domain='MMIO', address=0x180, values=[test, divisor])]))
            check, = check_routine_returns(report, result, result)
            self.assertIsNone(check['difference'])
            self.assertTrue(all(c['difference'] is None for c in check['context']))
            if test and not divisor:
                self.assertEqual(check['actual'], 0)

    def test_mode3_both_variants_and_branches_have_27_ordered_writes(self) -> None:
        for path in (HAWAII, TONGA):
            data = path.read_bytes()
            report = decode_descriptors(data)
            for branch in (0, 0x2000):
                result = execute(data, decompile_rom(data).to_dict(), 63, 0,
                    dict(parameters={'0': 0x3000000}, reads=[dict(domain='MMIO', address=0xaec, values=[branch]),
                        dict(domain='MMIO', address=0xa92, values=[0, 1, 2, 3, 4, 5]),
                        dict(domain='MMIO', address=0xa57, values=[0, 0xffffffff, 0x12345678, 0x87654321])]))
                explained, = explain_clock_callers(report, result, ())
                self.assertIsNone(explained.selection)
                self.assertIsNone(explained.selection_call)
                self.assertEqual(len(explained.writes), 27)
                self.assertEqual([(w.table, w.table_offset, w.domain, w.address, w.value) for w in explained.writes], observe_clock_writes(result)[explained.call])
                self.assertEqual([w.table for w in explained.writes[-3:]], [59] * 3)
                self.assertEqual(len({r.expression.value for r in explained.effect_summary.reads}), 16)
                self.assertTrue(all(w.callsite_path for w in explained.writes[-3:]))
                frame = next(f for f in result.calls if f['call'] == explained.call)
                for name in ('quotient', 'remainder'):
                    self.assertEqual(evaluate(dict(explained.effect_summary.context_effects)[name], bind_reads(explained.effect_summary,
                        [(r['table'], r['offset'], r['address'], r['value']) for r in result.reads]))[1], frame['shared'][name])

    def test_static_summaries_do_not_execute_or_require_table18(self) -> None:
        image = Image(self.data)
        table = image.table('command', 18)
        changed = bytearray(self.data)
        changed[table['offset'] + 6] ^= 1
        with patch('tools.gcn_oracle.execute_atom_ir.Machine.call', side_effect=AssertionError('executor')):
            program = decompile_rom(bytes(changed), table_index=48, explain=True)
            self.assertTrue(program.meaning.routine_returns)
            self.assertTrue(program.meaning.clock_mode3)
            text = render_program(program)
            self.assertIn('source-linked table48 return PS0', text)
            self.assertIn('Conditional table63 mode3', text)
            self.assertIn('@t59+0x6', text)

    def test_malformed_instruction_row_iio_hash_and_pointer_are_rejected(self) -> None:
        summary = routine_return(self.report)
        mutations = []
        for location in (summary.source.rom_offset + 0x21, summary.rows[1].fields[1].rom_offset):
            data = bytearray(self.data)
            data[location] = 0
            if location == summary.rows[1].fields[1].rom_offset:
                data[location + 1] = 0
            mutations.append(bytes(data))
        for data in mutations:
            with self.assertRaises(ValueError):
                routine_return(decode_descriptors(data))
        with self.assertRaises(ValueError):
            mode3_effects(replace(self.report, indirect_source=replace(self.report.indirect_source, sha256='bad')))
        indirect = bytearray(bytes.fromhex(self.report.indirect_source.raw))
        indirect[8] ^= 1
        source = replace(self.report.indirect_source, raw=indirect.hex(), sha256=sha256(indirect).hexdigest())
        with self.assertRaises(ValueError):
            mode3_effects(replace(self.report, indirect_source=source))
        consumer = next(c for c in self.report.consumers if c.table == 48)
        report = replace(self.report, consumers=[replace(c, command=replace(c.command, rom_offset=0xff90)) if c.table == 48 else c for c in self.report.consumers])
        with self.assertRaises(ValueError):
            routine_return(report)

    def test_missing_duplicate_and_corrupt_mode3_physical_effects_fail_verification(self) -> None:
        case = dict(name='mode3', table=63, seed=0, inputs=dict(parameters={'0':0x3000000}))
        result = execute(self.data, self.program, 63, 0, case['inputs'])
        explanation, = explain_clock_callers(self.report, result, ())
        writes = explanation.writes
        changed = list(writes)
        changed[7], changed[8] = changed[8], changed[7]
        mutations = [(), (explanation, explanation), (replace(explanation, writes=writes[:6] + writes[7:]),),
                     (replace(explanation, writes=(*writes, writes[-1])),), (replace(explanation, writes=tuple(changed)),),
                     (replace(explanation, writes=(replace(writes[0], source=replace(writes[0].source, rom_offset=1)), *writes[1:])),),
                     (replace(explanation, writes=(*writes[:-1], replace(writes[-1], callsite_path=()))),)]
        for mutation in mutations:
            with patch('tools.gcn_oracle.verify_atom_settings.explain_clock_callers', return_value=mutation), \
                 patch('tools.gcn_oracle.verify_atom_settings.run_binary', return_value=(result, {})):
                report, _ = verify(HAWAII, HAWAII, HAWAII, cases=[case])
            self.assertFalse(report['all_match'])

    def test_wrong_return_and_conversion_transfer_fail_independent_checks(self) -> None:
        case = dict(name='root11', table=11, seed=0, inputs=dict(parameters={'0': 0x08009c40},
            reads=[dict(domain='MMIO', address=0x83, values=[0xffffff, 0x7f00])]))
        result = execute(self.data, self.program, 11, 0, case['inputs'])
        original = routine_return
        def wrong(*args, **kwargs):
            summary = original(*args, **kwargs)
            return replace(summary, expression=op('+', summary.expression, 1))
        with patch('tools.gcn_oracle.verify_atom_settings.routine_return', side_effect=wrong), \
             patch('tools.gcn_oracle.verify_atom_settings.run_binary', return_value=(result, {})):
            report, _ = verify(HAWAII, HAWAII, HAWAII, cases=[case])
        self.assertFalse(report['all_match'])
        self.assertTrue(report['runs'][0]['return_checks']['ir'][0]['difference'])
        uses = deepcopy(decompile_rom(self.data, table_index=11, explain=True).meaning.setting_uses)
        use = next(u for u in uses if u.get('modes') == (2,))
        use['conversion_clock'] = op('+', use['conversion_clock'], 1)
        with patch('tools.gcn_oracle.verify_atom_settings.caller_summaries', return_value=uses), \
             patch('tools.gcn_oracle.verify_atom_settings.run_binary', return_value=(result, {})):
            report, _ = verify(HAWAII, HAWAII, HAWAII, cases=[case])
        self.assertFalse(report['all_match'])
        self.assertTrue(any(c['difference'] for c in report['runs'][0]['static_caller_checks']))

    def test_bad_row_and_iio_disable_only_their_capabilities_and_cli_explains(self) -> None:
        row = routine_return(self.report).rows[1].fields[1]
        mutations = [('table48-return', row.rom_offset, 48),
                     ('table63-mode3', self.report.indirect_source.rom_offset + 8, 63)]
        for capability_name, offset, table in mutations:
            changed = bytearray(self.data)
            if table == 48:
                changed[offset:offset + 2] = b'\0\0'
            else:
                changed[offset] ^= 1
            report = decode_descriptors(bytes(changed))
            self.assertFalse(supported(report, capability_name))
            self.assertTrue(supported(report, 'table18'))
            other = 'table63-mode3' if table == 48 else 'table48-return'
            self.assertTrue(supported(report, other))
            self.assertTrue(any(item.startswith(capability_name + ':') for item in report.diagnostics))
            with TemporaryDirectory() as directory:
                rom = Path(directory) / 'mutated.rom'
                rom.write_bytes(changed)
                result = subprocess.run([sys.executable, '-m', 'radeation_cli.atom_decompile', str(rom),
                    '--table', str(table), '--explain'], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(capability_name + ':', result.stdout)
            self.assertNotIn('Traceback', result.stderr)

    def test_mode3_static_contracts_cover_roots_and_reject_omission_corruption_and_transfer(self) -> None:
        command11 = next(c.command for c in self.report.consumers if c.table == 11)
        program = decompile_rom(self.data)
        uses = caller_summaries(self.report, program.call_graph, {0, 11, 63}, command11=command11)
        cases = [(63, dict(parameters={'0': 0x3000000})),
                 (11, dict(parameters={'0': 0x08009c40})),
                 (0, dict(parameters={'1': 0x08009c40}, reads=[
                     dict(domain='MMIO', address=0x5cd, values=[0]),
                     dict(domain='MMIO', address=0xaf0, values=[0])]))]
        for root, inputs in cases:
            result = execute(self.data, self.program, root, 0, inputs)
            checks = check_mode3_static(self.report, uses, result, command11=command11)
            self.assertTrue(checks)
            self.assertTrue(all(check['matching_contracts'] == 1 and check['status'] == 'match' for check in checks))
            mode3 = [use for use in uses if use.get('modes') == (3,) and use['path'][0] == root]
            target = mode3[0]
            def altered(**values) -> tuple:
                return tuple(dict(use, **values) if use is target else use for use in uses)
            summary = target['mode3']
            mutations = [tuple(use for use in uses if use is not target), (*uses, target),
                altered(mode3=None), altered(mode3=replace(summary, source=replace(summary.source, rom_offset=1))),
                altered(mode3=replace(summary, writes=summary.writes[1:])),
                altered(mode3=replace(summary, indirect_methods=())),
                altered(mode3=replace(summary, condition=op('==', summary.condition, 0)))]
            if root != 63:
                mutations.extend([altered(parameter_shifts_dwords=(99,) * len(target['parameter_shifts_dwords'])),
                    altered(transport_sources=()), altered(parameter_sources=()),
                    altered(entry_parameters=tuple(op('+', expression, 0x1000000) for expression in target['entry_parameters'])),
                    altered(callsites=[dict(site, rom_offset=1) for site in target['callsites']])])
            for mutation in mutations:
                changed = check_mode3_static(self.report, mutation, result, command11=command11)
                self.assertTrue(any(check['status'] == 'mismatch' for check in changed), (root, mutation))
            altered_source = deepcopy(result)
            entry = next(entry for entry in altered_source.entries if entry['table'] == 63)
            entry['table_rom_offset'] ^= 1
            self.assertTrue(any(check['difference'] for check in
                check_mode3_static(self.report, uses, altered_source, command11=command11)))
            if root != 63:
                altered_result = deepcopy(result)
                entry = next(entry for entry in altered_result.entries if entry['table'] == 63)
                entry['parameter_base'] += 1
                self.assertTrue(any(check['difference'] for check in
                    check_mode3_static(self.report, uses, altered_result, command11=command11)))
            if root == 0:
                altered_result = deepcopy(result)
                entry = next(entry for entry in altered_result.entries if entry['table'] == 11)
                entry['parameter0'] ^= 1
                self.assertTrue(any(check['difference'] for check in
                    check_mode3_static(self.report, uses, altered_result, command11=command11)))
        no18 = replace(self.report, capabilities=tuple(cap for cap in self.report.capabilities if cap.name != 'table18'))
        independent = caller_summaries(no18, program.call_graph, {63}, command11=command11)
        self.assertEqual(len(independent), 1)
        root63 = execute(self.data, self.program, 63, 0, cases[0][1])
        self.assertEqual(check_mode3_static(no18, independent, root63, command11=command11)[0]['status'], 'match')

    def test_mode3_static_omission_fails_verifier_and_unsupported_return_is_inconclusive(self) -> None:
        case = dict(name='mode3-static-contract', table=63, seed=0, inputs=dict(parameters={'0': 0x3000000}))
        result = execute(self.data, self.program, 63, 0, case['inputs'])
        with patch('tools.gcn_oracle.verify_atom_settings.caller_summaries', return_value=()), \
             patch('tools.gcn_oracle.verify_atom_settings.run_binary', return_value=(result, {})):
            report, _ = verify(HAWAII, HAWAII, HAWAII, cases=[case])
        self.assertFalse(report['all_match'])
        self.assertTrue(report['runs'][0]['mode3_static_checks'][0]['difference'])
        unsupported = replace(self.report, capabilities=tuple(cap for cap in self.report.capabilities if cap.name != 'table48-return'))
        case = dict(name='unsupported-return', table=48, seed=0, inputs={})
        result = execute(self.data, self.program, 48, 0, {})
        with patch('tools.gcn_oracle.verify_atom_settings.decode_descriptors', return_value=unsupported), \
             patch('tools.gcn_oracle.verify_atom_settings.run_binary', return_value=(result, {})):
            report, _ = verify(HAWAII, HAWAII, HAWAII, cases=[case])
        self.assertFalse(report['all_match'])
        self.assertEqual(report['runs'][0]['status'], 'inconclusive')
        self.assertIn('unavailable', report['runs'][0]['return_checks']['ir'][0]['diagnostic'])
