"""Independent payload prediction, source bounds and observed caller attribution."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import struct
import unittest
from collections.abc import Sequence
from typing import Any

from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.descriptors import DescriptorReport, RawRange, decode_descriptors
from radeation_cli.atombios.capabilities import SchemaEvidence
from radeation_cli.atombios.settings import (SettingsPrediction, conditional_settings, explain_callers, explain_clock_callers,
                                             observe_setting_writes, observe_clock_writes, predict_settings)
from tools.gcn_oracle.generate_atom_descriptor_cases import generate_cases
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_atom_settings import compare_invocations, prediction_controls


ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/R9290X.Asus.4096.140805.rom'


class SettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = ROM.read_bytes()
        cls.report = decode_descriptors(cls.data)
        cls.program = decompile_rom(cls.data).to_dict()
        cls.adjust, cls.clock = [d for d in cls.report.descriptors if d.kind == 'init-register-block']

    def synthetic(self, indices: Sequence[tuple[int, int]], records: Sequence[tuple[int, bytes]],
                  size: int = 16) -> DescriptorReport:
        raw = struct.pack('<HH', (len(indices) + 1) * 3, size)
        raw += b''.join(struct.pack('<HB', address, control) for address, control in [*indices, (0xffff, 0)])
        raw += b''.join(struct.pack('<I', key) + payload.ljust(size - 4, b'\0') for key, payload in records) + bytes(4)
        source = RawRange(1000, len(raw), raw.hex(), sha256(raw).hexdigest())
        descriptor = replace(self.adjust, source=source, fields={})
        evidence = SchemaEvidence(descriptor.id, source.rom_offset, source.size, source.sha256, '{}')
        capabilities = tuple(replace(c, schema_evidence=(evidence,)) if c.name == 'memory-adjust-schema' else c
                             for c in self.report.capabilities)
        return replace(self.report, descriptors=[descriptor], capabilities=capabilities)

    def predict(self, report: DescriptorReport, request: int = 0x1000001, **kwargs: Any) -> SettingsPrediction:
        return predict_settings(report, report.descriptors[0].source.rom_offset, request, reg_block=kwargs.pop('reg_block', 0), **kwargs)

    def test_mode5_range6_reuses_word_and_starts_after_previous_register(self) -> None:
        report = self.synthetic([(10, 5), (13, 6), (20, 0)], [(0x100000a, struct.pack('<III', 0x12345678, 9, 10))])
        prediction = self.predict(report)
        self.assertEqual([(w.address, w.value) for w in prediction.writes], [(10, 0x12345678), (11, 0x12345678), (12, 0x12345678), (13, 0x12345678), (20, 0x12345678)])
        self.assertEqual(prediction.controls[1].write_count, 3)
        self.assertEqual(len({w.data_source for w in prediction.writes}), 1)
        self.assertEqual(prediction.physical_sequence()[:2], [(18, 0xeb, 'MMIO', 0, 40), (18, 0xf0, 'MMIO', 1, 0x12345678)])
        self.assertEqual(prediction.writes[0].index_source.rom_offset, 1004)
        self.assertEqual(prediction.writes[0].control_source.rom_offset, 1006)

    def test_skip_advance_reuse_and_alternate_ports(self) -> None:
        report = self.synthetic([(5, 0x84), (6, 0x40), (7, 0x44), (8, 0)], [(0x100000a, struct.pack('<III', 0xaa, 0xbb, 0xcc))])
        prediction = self.predict(report)
        self.assertTrue(prediction.controls[0].skipped)
        self.assertEqual([(w.address, w.value) for w in prediction.writes], [(6, 0xaa), (7, 0xbb), (8, 0xbb)])
        self.assertEqual(prediction.writes[0].domain, 'MC_SEQ')
        self.assertEqual([(p.address, p.value) for p in prediction.writes[0].physical_writes], [(0xa91, 6), (0xa92, 0xaa)])

    def test_threshold_previous_module_and_unmatched_terminal_fallback(self) -> None:
        report = self.synthetic([(1, 4)], [(0x100000a, bytes(12)), (0x1000014, bytes(12)), (0x2000005, bytes(12))])
        expected = [(0x1000000, 0x100000a, 'first-matching-module-threshold'),
                    (0x100000a, 0x100000a, 'first-matching-module-threshold'),
                    (0x100000b, 0x1000014, 'first-matching-module-threshold'),
                    (0x1000015, 0x1000014, 'previous-record-at-module-transition'),
                    (0x2000006, 0x2000005, 'terminal-previous-record'),
                    (0x3000000, 0x2000005, 'terminal-fallback-without-module-match')]
        for request, key, reason in expected:
            selection = self.predict(report, request).selection
            self.assertEqual((selection.selected_key, selection.reason), (key, reason))
        query = self.predict(report, 0x8100000b)
        self.assertEqual((query.selection.module, query.selection.clock), (1, 11))
        self.assertTrue(query.selection.query)
        self.assertEqual(query.writes, ())

    def test_static_conditions_partition_module_clock_space(self) -> None:
        summaries = conditional_settings(self.report)
        self.assertEqual(len(summaries), 22)
        for block in (self.adjust, self.clock):
            subset = [s for s in summaries if s.descriptor == block.id]
            cuts = {0, 0xffffff}
            for record in block.fields['data_records']:
                clock = record['clock_range']
                cuts.update((clock, min(0xffffff, clock + 1), max(0, clock - 1)))
            for module in (0, 1, 2, 3, 127):
                for clock in cuts:
                    matched = [s for s in subset if any(module in c.modules and c.clock_min <= clock <= c.clock_max for c in s.conditions)]
                    selected = predict_settings(self.report, block.source.rom_offset, (module << 24) | clock, reg_block=0)
                    self.assertEqual([s.record_source for s in matched], [selected.selection.selected_record])
        self.assertTrue(all(len(s.caller_payload_writes) == 13 for s in summaries if s.descriptor == 'memory-clock-patch'))

    def test_real_callers_attribute_every_invocation_and_reject_prediction_mutations(self) -> None:
        for case in [c for c in generate_cases(self.report) if '-caller-' in c['name']]:
            result = execute(self.data, self.program, case['table'], case['seed'], case['inputs'])
            explanations = explain_callers(self.report, result)
            observed = observe_setting_writes(result)
            checks = compare_invocations(explanations, observed)
            self.assertTrue(checks)
            self.assertTrue(all(c['difference'] is None for c in checks))
            programming = next(e for e in explanations if not e.prediction.selection.query)
            self.assertEqual([t for _, t in programming.ancestry], case['target_path'])
            self.assertTrue(all(c['rejected'] for c in prediction_controls(programming.prediction.physical_sequence(), observed[programming.call])))
            clock = explain_clock_callers(self.report, result, explanations)
            clock_observed = observe_clock_writes(result)
            for explanation in clock:
                self.assertEqual([(getattr(w, 'table', 63), w.table_offset, w.domain, w.address, w.value) for w in explanation.writes], clock_observed[explanation.call])


if __name__ == '__main__':
    unittest.main()
