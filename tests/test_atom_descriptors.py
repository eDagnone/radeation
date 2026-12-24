"""Descriptor bounds, consumer contracts, and caller-aware verification behavior."""
import copy
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

from radeation_cli.atom_decompile import decompile_rom
from radeation_cli.atom_descriptors import (assess_inputs, decode_descriptors, stop_reason,
                                           target_visited)
from radeation_cli.binary import Image
from radeation_cli.atom_capabilities import supported
from tools.gcn_oracle.generate_atom_descriptor_cases import generate_cases, retained_failures
from tools.gcn_oracle.verify_atom_decompile import execute, verify


ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/R9290X.Asus.4096.140805.rom'


class DescriptorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = ROM.read_bytes()
        cls.image = Image(cls.data)
        cls.report = decode_descriptors(cls.data)
        cls.program = decompile_rom(cls.data).to_dict()

    def changed(self, offset, raw):
        data = bytearray(self.data)
        data[offset:offset + len(raw)] = raw
        return decode_descriptors(bytes(data))

    def test_schema_counts_boundaries_and_packed_requests(self) -> None:
        self.assertEqual(self.report.applicability, 'supported')
        modules = [d for d in self.report.descriptors if d.kind == 'vram-module']
        self.assertEqual([d.fields['module_size'] for d in modules], [33, 44, 44])
        self.assertEqual([d.fields['ordinal'] for d in modules], [0, 1, 2])
        self.assertEqual([d.fields['shift_count'] for d in modules], [9, 9, 9])
        profiles = [d for d in self.report.descriptors if d.kind == 'profiling-record']
        self.assertEqual([d.fields['selector'] for d in profiles], list(range(5)))
        self.assertEqual([d.fields['name'] for d in profiles], ['sCACm', 'sCACb', 'sKt_b', 'sKv_m', 'sKv_b'])
        for descriptor in self.report.descriptors:
            raw = bytes.fromhex(descriptor.source.raw)
            self.assertEqual(sha256(raw).hexdigest(), descriptor.source.sha256)
            self.assertEqual(len(raw), descriptor.source.size)
            self.assertEqual(self.data[descriptor.source.rom_offset:descriptor.source.rom_offset + len(raw)], raw)
        blocks = [d for d in self.report.descriptors if d.kind == 'init-register-block']
        self.assertEqual([len(d.fields['data_records']) for d in blocks], [2, 20])
        self.assertTrue(all(b.fields['register_indices'][-1]['register'] == 65535 for b in blocks))

    def test_schema_truncation_and_consumer_guards(self) -> None:
        vram = self.image.table('data', 28)['offset']
        profile = self.image.table('data', 31)['offset']
        command = self.image.table('command', 62)['offset']
        for offset, raw in ((vram + 3, b'\x02'), (vram + 18, b'\x08'),
                            (vram + 24, b'\x00\x00')):
            with self.subTest(offset=offset):
                report = self.changed(offset, raw)
                self.assertEqual(report.applicability, 'unsupported-descriptor')
                self.assertFalse(any('-caller-' in c['name'] for c in generate_cases(report)))
        changed = self.changed(command + 12, b'\xff')
        self.assertEqual(changed.applicability, 'supported')
        self.assertFalse(supported(changed, 'module-traversal'))
        changed = self.changed(profile, struct.pack('<H', 96))
        self.assertEqual(changed.applicability, 'supported')
        self.assertFalse(supported(changed, 'profiling'))
        self.assertEqual(decode_descriptors(self.data[:45000]).applicability, 'invalid-rom')
        other = decode_descriptors((ROOT / 'bios/RX580.Asus.8192.170328.rom').read_bytes())
        self.assertTrue(supported(other, 'table18'))
        self.assertFalse(supported(other, 'table30-transport'))
        self.assertFalse(supported(other, 'table63-mode01'))

    def test_cases_are_deterministic_and_all_evidence_resolves(self) -> None:
        cases = generate_cases(self.report)
        self.assertEqual(cases, generate_cases(self.report))
        self.assertEqual(len({case['name'] for case in cases}), len(cases))
        ids = {d.id for d in self.report.descriptors} | {r.id for r in self.report.requirements}
        for case in cases:
            self.assertTrue(set(case['decoder_evidence']) <= ids, case['name'])
            self.assertTrue(case['assumptions'])
            self.assertEqual(case['source_sha256'], self.report.source_sha256)
        self.assertEqual({c['inputs']['parameters']['0'] for c in cases if c['name'].startswith('profile-selector-')}, set(range(5)))

    def test_missing_terminator_cannot_consume_the_next_register_block(self) -> None:
        block = next(d for d in self.report.descriptors if d.id == 'memory-adjust')
        terminator = block.fields['terminator_offset']
        next_record = terminator + block.fields['data_record_size']
        changed = bytearray(self.data)
        struct.pack_into('<I', changed, terminator, 1)
        struct.pack_into('<I', changed, next_record, 0)
        report = decode_descriptors(bytes(changed))
        self.assertEqual(report.applicability, 'unsupported-descriptor')
        self.assertFalse(any('-caller-' in c['name'] for c in generate_cases(report)))

    def test_empty_settings_cannot_use_preceding_index_bytes_as_a_record(self) -> None:
        block = next(d for d in self.report.descriptors if d.id == 'memory-adjust')
        first_record = block.source.rom_offset + 4 + block.fields['index_table_size']
        report = self.changed(first_record, bytes(4))
        self.assertEqual(report.applicability, 'unsupported-descriptor')
        self.assertFalse(any('-caller-' in c['name'] for c in generate_cases(report)))

    def test_index_program_reads_must_fit_each_setting_record(self) -> None:
        block = next(d for d in self.report.descriptors if d.id == 'memory-adjust')
        start = block.source.rom_offset
        first_record = start + 4 + block.fields['index_table_size']
        changed = bytearray(self.data)
        struct.pack_into('<H', changed, start + 2, 4)
        struct.pack_into('<I', changed, first_record + 4, 0)
        report = decode_descriptors(bytes(changed))
        self.assertEqual(report.applicability, 'unsupported-descriptor')
        self.assertFalse(any('-caller-' in c['name'] for c in generate_cases(report)))

    def test_real_callers_reach_register_programming_for_each_module(self) -> None:
        cases = [c for c in generate_cases(self.report) if '-caller-' in c['name']]
        self.assertEqual(len(cases), 6)
        for case in cases:
            with self.subTest(case=case['name']):
                result = execute(self.data, self.program, case['table'], case['seed'], case['inputs'])
                self.assertIsNone(result.error)
                self.assertTrue(target_visited(result, case['target_path'], case['target_offset']))
                assessment = assess_inputs(self.report, result, result)
                self.assertEqual(assessment.classification, 'satisfies-observed-requirements')
                self.assertEqual(assessment.hardware_support, 'unverified')
                self.assertTrue(any(f['requirement'] == 'caller-data-block' and f['assessment'] == 'satisfied'
                                    for f in assessment.findings))

    def test_invalid_selector_does_not_become_a_pass(self) -> None:
        inputs = {'parameters': {'0': 5}, 'reads': [dict(domain='MMIO', address=0x83, values=[0])]}
        result = execute(self.data, self.program, 27, 0, inputs)
        assessment = assess_inputs(self.report, result, result)
        self.assertEqual(assessment.classification, 'unsupported-input')
        self.assertTrue(any(f['requirement'] == 'profile-selector' for f in assessment.findings))

    def test_original_standalone_context_failure_and_pointer_query_remain_distinct(self) -> None:
        failed = execute(self.data, self.program, 18, 0)
        self.assertEqual(failed.classification, 'truncated')
        self.assertEqual(assess_inputs(self.report, failed, failed).classification, 'unsupported-input')
        self.assertEqual(stop_reason(failed).kind, 'execution-limit')
        query = execute(self.data, self.program, 18, 0, {'parameters': {'0': 0x80000000}})
        self.assertIsNone(query.error)
        self.assertFalse(target_visited(query, [18], 0x6a))
        self.assertEqual(assess_inputs(self.report, query, query).classification, 'unsupported-input')

    def test_unsigned_and_signed_shift_failures_stay_visible(self) -> None:
        for shift in (31, 32, 255):
            result = execute(self.data, self.program, 47, 0,
                             {'reads': [dict(domain='MMIO', address=0xaf0, values=[shift])]})
            self.assertEqual(result.classification, 'undefined-behavior')
            self.assertEqual(assess_inputs(self.report, result, result).classification, 'unsupported-input')
            self.assertEqual(stop_reason(result).kind, 'reference-undefined-behavior')

    def test_assessment_requires_reference_prefix_and_ignores_later_observations(self) -> None:
        result = execute(self.data, self.program, 47, 0,
                         {'reads': [dict(domain='MMIO', address=0xaf0, values=[0])]})
        reference = copy.deepcopy(result)
        result.reads.append(dict(visit_index=len(reference.visits), table=47, offset=9,
                                 domain='MMIO', address=0xaf0, value=255))
        self.assertEqual(assess_inputs(self.report, result, reference).classification, 'satisfies-observed-requirements')
        result.visits[0]['offset'] += 1
        self.assertEqual(assess_inputs(self.report, result, reference).classification, 'unknown')

    def test_classification_cannot_suppress_mismatch(self) -> None:
        reference = execute(self.data, self.program, 47, 0,
                            {'reads': [dict(domain='MMIO', address=0xaf0, values=[0])]})
        actual = copy.deepcopy(reference)
        actual.final['shared']['shift'] ^= 1
        actual.reads[0]['value'] = 255
        with patch('tools.gcn_oracle.verify_atom_decompile.execute', return_value=actual), \
             patch('tools.gcn_oracle.verify_atom_decompile.run_binary', return_value=(reference, {})):
            report = verify(ROM, ROM, self.program, [47], [0])
        self.assertEqual(report['runs'][0]['input_assessment']['classification'], 'unsupported-input')
        self.assertEqual(report['runs'][0]['status'], 'mismatch')
        self.assertFalse(report['all_comparable_match'])

    def test_changed_rom_case_evidence_is_rejected(self) -> None:
        case = generate_cases(self.report)[0]
        case['source_sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'another ROM'):
            verify(ROM, ROM, self.program, [], [], cases=[case])

    def test_reference_failure_does_not_hide_prefix_mismatch(self) -> None:
        reference = execute(self.data, self.program, 47, 0,
                            {'reads': [dict(domain='MMIO', address=0xaf0, values=[31])]})
        actual = copy.deepcopy(reference)
        actual.visits[-1]['offset'] += 1
        with patch('tools.gcn_oracle.verify_atom_decompile.execute', return_value=actual), \
             patch('tools.gcn_oracle.verify_atom_decompile.run_binary', return_value=(reference, {})):
            report = verify(ROM, ROM, self.program, [47], [0])
        row = report['runs'][0]
        self.assertEqual(row['status'], 'mismatch')
        self.assertEqual(row['reference_stop']['kind'], 'reference-undefined-behavior')
        self.assertEqual(row['input_assessment']['classification'], 'unknown')

    def test_original_failures_keep_their_inputs(self) -> None:
        investigation = {'original_failures': [dict(table=18, seed=7, classification='truncated'),
                           dict(table=27, seed=7, inputs={'parameters': {'0': 7}}, classification='undefined-behavior')]}
        retained = retained_failures(investigation)
        self.assertEqual([(c['table'], c['seed'], c['inputs']) for c in retained],
                         [(18, 7, {}), (27, 7, {'parameters': {'0': 7}})])
        self.assertTrue(all(c['original_failure'] for c in retained))


if __name__ == '__main__':
    unittest.main()
