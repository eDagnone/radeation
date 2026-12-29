"""Descriptor bounds, consumer contracts, and caller-aware verification behavior."""
from hashlib import sha256
from pathlib import Path
import struct
import unittest

from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.descriptors import (assess_inputs, decode_descriptors, target_visited)
from radeation_cli.binary import Image
from radeation_cli.atombios.capabilities import supported
from tools.gcn_oracle.generate_atom_descriptor_cases import generate_cases
from tools.gcn_oracle.verify_atom_decompile import execute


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


if __name__ == '__main__':
    unittest.main()
