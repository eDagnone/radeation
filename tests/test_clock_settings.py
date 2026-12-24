"""Clock payload expressions against actual table63 and table38 behavior."""
from dataclasses import replace
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from radeation_cli.atom_decompile import decompile_rom, render_program
from radeation_cli.atom_descriptors import decode_descriptors
from radeation_cli.atom_ir import variable
from radeation_cli.atom_settings import (clock_conversions, conditional_settings, explain_callers,
    explain_clock_callers, observe_clock_writes, predict_clock_payload, predict_settings)
from radeation_cli.setting_expr import evaluate, op
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_atom_settings import check_conversions, prediction_controls, setting_cases, verify

ROM = Path(__file__).resolve().parents[1] / 'bios/R9290X.Asus.4096.140805.rom'


class ClockSettingsTests(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = ROM.read_bytes()
        cls.report = decode_descriptors(cls.data)
        cls.program = decompile_rom(cls.data).to_dict()
        cls.block = next(d for d in cls.report.descriptors if d.id == 'memory-clock-patch')

    def run_clock(self, data=None, clock=40000, select=40000, module=1, extra_reads=()) -> tuple:
        data = self.data if data is None else data
        inputs = dict(parameters={'0': 0x2000000 | clock, '1': select},
                      reads=[dict(domain='MMIO', address=0x5cd, values=[module << 16]), *extra_reads])
        result = execute(data, self.program, 63, 0, inputs)
        self.assertEqual(result.classification, 'complete', result.error)
        report = decode_descriptors(data)
        selected = explain_callers(report, result)
        explained, = explain_clock_callers(report, result, selected)
        actual = observe_clock_writes(result)[explained.call]
        expected = [(63, w.table_offset, w.domain, w.address, w.value) for w in explained.writes]
        self.assertEqual(expected, actual)
        self.assertTrue(all(c['difference'] is None for c in check_conversions([explained], result, result)))
        return result, explained

    def test_every_record_mode2_boundary_is_explained_with_nine_returns(self) -> None:
        selected = set()
        for case in setting_cases(self.report):
            if case['table'] != 63 or case['inputs']['parameters']['0'] >> 24 != 2:
                continue
            result = execute(self.data, self.program, 63, 0, case['inputs'])
            explanations = explain_clock_callers(self.report, result, explain_callers(self.report, result))
            explained, = explanations
            selected.add(explained.selection.selected_record.rom_offset)
            self.assertEqual(len(explained.writes), 10)
            self.assertEqual(len(explained.conversions), 9)
            self.assertTrue(all(c['difference'] is None for c in check_conversions(explanations, result, result)))
            self.assertEqual([(63, w.table_offset, w.domain, w.address, w.value) for w in explained.writes],
                             observe_clock_writes(result)[explained.call])
        self.assertEqual(selected, {r['source']['rom_offset'] for r in self.block.fields['data_records']})

    def test_zero_divisor_through_real_table63_selection(self) -> None:
        data = bytearray(self.data)
        record = next(r for r in self.block.fields['data_records'] if r['module_id'] == 1)
        offset = record['source']['rom_offset']
        data[offset:offset + 4] = (0x01000000).to_bytes(4, 'little')
        _, explained = self.run_clock(bytes(data), clock=0xffffff, select=0)
        self.assertEqual(explained.selection.selected_record.rom_offset, offset)
        self.assertEqual([c.value for c in explained.conversions], [0] * 9)
        self.assertEqual(explained.writes[-1].known_value & 31, 0)

    def test_maximum_product_and_quotient_byte_truncation(self) -> None:
        data = bytearray(self.data)
        record = next(r for r in self.block.fields['data_records'] if r['module_id'] == 1)
        offset, key = record['source']['rom_offset'], record['clock_range']
        data[offset + 44:offset + 52] = bytes([255]) * 8
        _, explained = self.run_clock(bytes(data), clock=0xffffff, select=key)
        expected = (((0xffffff * 255) & 0xffffffff) // key) & 255
        self.assertEqual([c.value for c in explained.conversions[:8]], [expected] * 8)
        self.assertEqual(explained.conversions[0].factor_source.rom_offset, offset + 44)

    def test_each_update_uses_a_fresh_read_and_subtraction_wraps(self) -> None:
        _, explained = self.run_clock(extra_reads=[
            dict(domain='MMIO', address=0x9dd, values=[0, 0xffffffff, 0x12345678, 0x87654321]),
            dict(domain='MMIO', address=0x9de, values=[1, 2, 3, 4, 0])])
        self.assertEqual(explained.writes[8].value, 0xfffefeff)
        self.assertEqual([w.read_inputs[0][1] for w in explained.writes[:4]],
                         [0, 0xffffffff, 0x12345678, 0x87654321])
        self.assertEqual(len({w.dependencies[0] for w in explained.writes[:4]}), 4)
        expected = [(63, w.table_offset, w.domain, w.address, w.value) for w in explained.writes]
        self.assertTrue(all(c['rejected'] for c in prediction_controls(expected, expected)))

    def test_unknown_inputs_and_expression_corruption(self) -> None:
        selection = predict_settings(self.report, self.block.source.rom_offset, 0x81009c40, reg_block=0).selection
        unknown = predict_clock_payload(self.report, selection, reg_block=0, mode=2)
        self.assertTrue(all(w.value is None for w in unknown))
        with_clock = predict_clock_payload(self.report, selection, reg_block=0, mode=2, request=40000)
        self.assertEqual(with_clock[0].known_mask, 255)
        self.assertEqual(with_clock[1].known_mask, 0xff00)
        self.assertEqual(with_clock[8].known_mask, 0)
        self.assertEqual(with_clock[-1].known_mask, 31)
        c = clock_conversions(self.report, selection, request=40000)[0]
        self.assertNotEqual(evaluate(c.expression, {'table63.PS0': 40000}),
                            evaluate(op('+', c.expression, 1), {'table63.PS0': 40000}))
        self.assertNotEqual(clock_conversions(self.report, selection, request=40000)[0].value,
                            clock_conversions(self.report, selection, request=80000)[0].value)

    def test_fingerprint_source_and_profile_are_guards(self) -> None:
        selection = predict_settings(self.report, self.block.source.rom_offset, 0x81009c40, reg_block=0).selection
        consumer = next(c for c in self.report.consumers if c.table == 38)
        for command in (replace(consumer.command, sha256='wrong'), replace(consumer.command, raw='00' * consumer.command.size)):
            report = replace(self.report, consumers=[replace(c, command=command) if c.table == 38 else c for c in self.report.consumers])
            with self.assertRaises(ValueError):
                predict_clock_payload(report, selection, reg_block=0, mode=2)
        with self.assertRaises(ValueError):
            predict_clock_payload(self.report, selection, reg_block=0, mode=2,
                                  profile=dict(pci_vendor_id=0, pci_device_ids=[]))
        wrong = replace(selection, selected_record=replace(selection.selected_record, rom_offset=1))
        with self.assertRaises(ValueError):
            predict_clock_payload(self.report, wrong, reg_block=0, mode=2)

    def test_clock_inputs_must_be_u32(self) -> None:
        selection = predict_settings(self.report, self.block.source.rom_offset, 0x81009c40, reg_block=0).selection
        for value in (-1, 0x100000000):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    predict_clock_payload(self.report, selection, reg_block=0, request=value)
                with self.assertRaises(ValueError):
                    clock_conversions(self.report, selection, request=value)
                with self.assertRaises(ValueError):
                    predict_clock_payload(self.report, selection, reg_block=0, reads=[(0x40, 0xa2f, value)])

    def test_partially_known_named_fields_keep_bit_metadata(self) -> None:
        selection = predict_settings(self.report, self.block.source.rom_offset, 0x81009c40, reg_block=0).selection
        profile = dict(pci_vendor_id=self.report.pci_vendor_id, pci_device_ids=[self.report.pci_device_id],
                       registers={'MMIO': {str(0x9dd): {'name': 'latency', 'fields': [
                           dict(name='two_bytes', mask=0xffff, shift=0),
                           dict(name='one_byte', mask=0xff, shift=0)]}}})
        write = predict_clock_payload(self.report, selection, reg_block=0, mode=2,
                                      request=40000, profile=profile)[0]
        self.assertEqual([f.name for f in write.fields], ['one_byte'])
        partial, complete = write.field_known_bits
        self.assertEqual(partial, dict(name='two_bytes', mask=0xffff,
                                       known_mask=0xff, known_value=write.known_value & 0xff))
        self.assertEqual(complete['known_mask'], complete['mask'])

    def test_table11_ancestor_bit_test_is_source_linked(self) -> None:
        program = decompile_rom(self.data, table_index=11, explain=True)
        use = next(u for u in program.meaning.setting_uses if u.get('modes') == (2,))
        expression = use['ancestor_condition_expression']
        sources = use['ancestor_condition_sources']
        base = next(f.table['offset'] for f in program.functions if f.table['index'] == 11)
        self.assertEqual([s.rom_offset - base for s in sources], [0x89, 0x8d])
        self.assertEqual([s.raw for s in sources], ['4be50004', '49a600'])
        for byte3, allowed in ((5, False), (8, True)):
            request = (byte3 << 24) | 40000
            self.assertEqual(evaluate(expression, {'root11.PS0': request}), (0xffffffff, int(allowed)))
            result = execute(self.data, self.program, 11, 0, dict(parameters={'0': request}))
            reached = {result.visits[e['visit_index'] - 1]['offset'] for e in result.entries if e['table'] == 63}
            self.assertEqual({0x98, 0xa4} <= reached, allowed)

    def test_verifier_requires_one_contract_for_the_full_observed_callsite_path(self) -> None:
        case = dict(name='static-mode2-coverage', table=63, seed=0,
                    inputs=dict(parameters={'0': 0x02009c40, '1': 40000},
                        reads=[dict(domain='MMIO', address=0x5cd, values=[1 << 16])]), target_path=[63, 18])
        executed = execute(self.data, self.program, 63, 0, case['inputs'])
        uses = decompile_rom(self.data, table_index=63, explain=True).meaning.setting_uses
        mode2 = next(u for u in uses if u.get('modes') == (2,))
        mutations = [('omission', ()), ('duplicate', (*uses, mode2))]
        for field in ('caller', 'callee', 'offset', 'rom_offset'):
            altered = deepcopy(mode2)
            altered['callsites'][-1][field] += 1
            mutations.append((field, tuple(altered if u is mode2 else u for u in uses)))
        for label, mutation in mutations:
            with self.subTest(mutation=label), \
                 patch('tools.gcn_oracle.verify_atom_settings.caller_summaries', return_value=mutation), \
                 patch('tools.gcn_oracle.verify_atom_settings.run_binary', return_value=(executed, {})):
                report, _ = verify(ROM, ROM, ROM, cases=[case])
                self.assertFalse(report['all_match'])
                self.assertEqual(report['runs'][0]['status'], 'mismatch')
                checks = report['runs'][0]['static_caller_checks']
                self.assertEqual(len(checks), 1)
                self.assertIsNotNone(checks[0]['difference'])

    def test_verifier_checks_every_ancestor_callsite(self) -> None:
        case = dict(name='static-root11-coverage', table=11, seed=0,
                    inputs=dict(parameters={'0': 0x08009c40}), target_path=[11, 63, 18])
        executed = execute(self.data, self.program, 11, 0, case['inputs'])
        uses = decompile_rom(self.data, table_index=11, explain=True).meaning.setting_uses
        altered = deepcopy(uses)
        for use in altered:
            if use.get('modes') in ((1,), (2,)):
                use['callsites'][0]['rom_offset'] += 1
        with patch('tools.gcn_oracle.verify_atom_settings.caller_summaries', return_value=altered), \
             patch('tools.gcn_oracle.verify_atom_settings.run_binary', return_value=(executed, {})):
            report, _ = verify(ROM, ROM, ROM, cases=[case])
        self.assertFalse(report['all_match'])
        self.assertEqual(report['runs'][0]['status'], 'mismatch')
        self.assertTrue(all(c['difference'] for c in report['runs'][0]['static_caller_checks']))

    def test_verifier_marks_explicitly_unresolved_contracts_inconclusive(self) -> None:
        case = dict(name='unresolved-static-contract', table=63, seed=0,
                    inputs=dict(parameters={'0': 0x02009c40, '1': 40000}), target_path=[63, 18])
        executed = execute(self.data, self.program, 63, 0, case['inputs'])
        uses = decompile_rom(self.data, table_index=63, explain=True).meaning.setting_uses
        for selection in (None, variable('unresolved.caller.PS0')):
            altered = deepcopy(uses)
            mode2 = next(u for u in altered if u.get('modes') == (2,))
            mode2.update(selection_request=selection, unsupported_reasons=['unresolved caller parameter transfer'])
            with self.subTest(selection=selection), \
                 patch('tools.gcn_oracle.verify_atom_settings.caller_summaries', return_value=altered), \
                 patch('tools.gcn_oracle.verify_atom_settings.run_binary', return_value=(executed, {})):
                report, _ = verify(ROM, ROM, ROM, cases=[case])
            self.assertFalse(report['all_match'])
            self.assertEqual(report['runs'][0]['status'], 'inconclusive')
            self.assertEqual(report['runs'][0]['static_caller_checks'][0]['status'], 'inconclusive')

    def test_static_explain_never_needs_an_observer_and_keeps_caller_roles(self) -> None:
        with patch('tools.gcn_oracle.execute_atom_ir.Machine.call', side_effect=AssertionError('executor called')), \
             patch('radeation_cli.atom_settings.explain_callers', side_effect=AssertionError('observer called')):
            program = decompile_rom(self.data, table_index=63, explain=True, profile='hawaii-memory')
            text = render_program(program)
            self.assertIn('conditional table63 mode2', text)
            self.assertIn('root63.PS1', text)
            self.assertIn('conversion_clock', text)
            clock_records = {s.record_source.rom_offset for s in program.meaning.settings if s.descriptor == 'memory-clock-patch'}
            self.assertTrue(all(set(u['setting_record_offsets']) <= clock_records for u in program.meaning.setting_uses))
            self.assertTrue(all(s.mode2_conversions for s in program.meaning.settings if s.descriptor == 'memory-clock-patch'))
            root30 = decompile_rom(self.data, table_index=30, explain=True)
            self.assertEqual({u['descriptor'] for u in root30.meaning.setting_uses}, {'memory-adjust'})
            root11 = decompile_rom(self.data, table_index=11, explain=True)
        uses = root11.meaning.setting_uses
        mode2 = next(u for u in uses if u.get('modes') == (2,))
        self.assertEqual(evaluate(mode2['requested_clock'], {'root11.PS0': 0x123456}), (0xffffffff, 0x123456))
        self.assertEqual(evaluate(mode2['conversion_clock'])[0], 0xff000000)
        self.assertIn('table48', str(mode2['conversion_clock']))
        self.assertTrue(all(u['descriptor'] is None for u in uses if u.get('modes') == (3,)))
        serialized = program.to_dict()['meaning']
        clock = next(s for s in serialized['settings'] if s['descriptor'] == 'memory-clock-patch')
        self.assertTrue(clock['mode2_payload_writes'][0]['expression'])

    def test_verifier_rejects_missing_clock_or_conversion_predictions(self) -> None:
        case = dict(name='mode2-coverage', table=63, seed=0,
                    inputs=dict(parameters={'0': 0x02009c40, '1': 40000},
                        reads=[dict(domain='MMIO', address=0x5cd, values=[1 << 16])]), target_path=[63, 38])
        executed = execute(self.data, self.program, 63, 0, case['inputs'])
        explained = explain_clock_callers(self.report, executed, explain_callers(self.report, executed))
        mutations = ((), (replace(explained[0], conversions=()),),
                     (replace(explained[0], conversions=explained[0].conversions[:-1]),),
                     (explained[0], explained[0]))
        for mutation in mutations:
            with patch('tools.gcn_oracle.verify_atom_settings.explain_clock_callers', return_value=mutation), \
                 patch('tools.gcn_oracle.verify_atom_settings.run_binary', return_value=(executed, {})):
                report, _ = verify(ROM, ROM, ROM, cases=[case])
            self.assertFalse(report['all_match'])
            self.assertEqual(report['runs'][0]['status'], 'mismatch')
