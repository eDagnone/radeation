"""Independent payload prediction, source bounds and observed caller attribution."""
import copy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import struct
import unittest
from collections.abc import Sequence
from typing import Any

from radeation_cli.atom_decompile import decompile_rom, render_program
from radeation_cli.atom_descriptors import DescriptorReport, RawRange, decode_descriptors
from radeation_cli.atom_capabilities import SchemaEvidence
from radeation_cli.atom_settings import (SettingsPrediction, conditional_settings, explain_callers, explain_clock_callers,
    observe_setting_writes, observe_clock_writes, predict_settings, predict_clock_payload, validate_profile)
from tools.gcn_oracle.generate_atom_descriptor_cases import generate_cases
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_atom_settings import compare_invocations, prediction_controls, setting_cases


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

    def test_mode6_reversed_empty_range_and_bit7_ignored_modes(self) -> None:
        report = self.synthetic([(10, 0x85), (9, 0x86), (11, 0x86)], [(0x100000a, bytes(12))])
        prediction = self.predict(report)
        self.assertEqual([w.address for w in prediction.writes], [10])
        self.assertEqual([c.write_count for c in prediction.controls], [1, 0, 0])
        self.assertEqual(prediction.writes[0].ignored_control_bits, 0x80)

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

    def test_bounds_bad_hash_and_unknown_flags_remain_explicit(self) -> None:
        report = self.synthetic([(1, 31)], [(0x100000a, bytes(12))])
        with self.assertRaisesRegex(ValueError, 'bounded ROM'):
            self.predict(report)
        report = self.synthetic([(1, 0x24)], [(0x100000a, bytes(12))])
        prediction = self.predict(report)
        self.assertEqual(prediction.writes[0].ignored_control_bits, 0x20)
        self.assertIsNone(prediction.writes[0].name)
        self.assertEqual(prediction.writes[0].unknown_mask, 0xffffffff)
        descriptor = report.descriptors[0]
        report.descriptors[0] = replace(descriptor, source=replace(descriptor.source, sha256='0' * 64))
        with self.assertRaisesRegex(ValueError, 'bytes/hash'):
            self.predict(report)

    def test_fields_identity_and_inherited_register_block(self) -> None:
        report = self.synthetic([(5, 4)], [(0x100000a, struct.pack('<III', 0x12345678, 0, 0))])
        profile = dict(pci_vendor_id=self.report.pci_vendor_id, pci_device_ids=[self.report.pci_device_id], registers={'MMIO': {'5': dict(name='MEMORY_TEST', fields=[dict(name='LOW', mask=255, shift=0)])}})
        write = self.predict(report, profile=profile).writes[0]
        self.assertEqual((write.name, write.fields[0].value, write.unknown_mask), ('MEMORY_TEST', 0x78, 0xffffff00))
        profile['pci_device_ids'] = []
        with self.assertRaisesRegex(ValueError, 'identity'):
            self.predict(report, profile=profile)
        with self.assertRaisesRegex(ValueError, 'identity'):
            validate_profile(self.data, profile)
        prediction = self.predict(report, reg_block=4)
        self.assertEqual(prediction.writes[0].domain, 'unresolved-indirect-port')
        self.assertEqual([(p.address, p.value) for p in prediction.writes[0].physical_writes], [(4, 5), (5, 0x12345678)])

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

    def test_observer_rejects_missing_write_and_call_attribution_errors(self) -> None:
        case = setting_cases(self.report)[0]
        result = execute(self.data, self.program, case['table'], 0, case['inputs'])
        explanations = explain_callers(self.report, result)
        broken = copy.deepcopy(result)
        del broken.writes[next(i for i, w in enumerate(broken.writes) if w[0] == 18)]
        with self.assertRaisesRegex(ValueError, 'count'):
            observe_setting_writes(broken)
        observed = observe_setting_writes(result)
        wrong_call = {999: next(iter(observed.values()))}
        with self.assertRaisesRegex(ValueError, 'invocation IDs'):
            compare_invocations(explanations, wrong_call)

    def test_clock_payload_keeps_unobserved_preserved_bits_unknown(self) -> None:
        selection = predict_settings(self.report, self.clock.source.rom_offset, 0x81009c40, reg_block=0).selection
        writes = predict_clock_payload(self.report, selection, reg_block=0)
        self.assertEqual(len(writes), 13)
        self.assertEqual(writes[0].known_mask, 0x80c0f0ff)
        self.assertIsNone(writes[0].value)
        self.assertEqual(writes[2].known_mask, 0xffffffff)
        self.assertEqual(writes[-1].known_mask, 0)
        self.assertIsNone(writes[-1].data_source)
        self.assertEqual(writes[2].data_source.rom_offset, selection.selected_record.rom_offset + 8)

    def test_clock_prediction_mutations_and_extra_writes_are_rejected(self) -> None:
        case = next(c for c in setting_cases(self.report) if c['table'] == 63)
        result = execute(self.data, self.program, 63, 0, case['inputs'])
        selected = explain_callers(self.report, result)
        explanation, = explain_clock_callers(self.report, result, selected)
        expected = [(getattr(w, 'table', 63), w.table_offset, w.domain, w.address, w.value) for w in explanation.writes]
        actual = observe_clock_writes(result)[explanation.call]
        self.assertTrue(all(c['rejected'] for c in prediction_controls(expected, actual)))
        broken = copy.deepcopy(result)
        event = next(e for e in broken.write_events if e['call'] == explanation.call)
        broken.writes.append(broken.writes[event['write_index']])
        broken.write_events.append(dict(event, write_index=len(broken.writes) - 1))
        self.assertEqual(len(observe_clock_writes(broken)[explanation.call]), len(expected) + 1)
        broken.write_events[-1]['call'] += 1
        with self.assertRaisesRegex(ValueError, 'attributed instruction'):
            observe_clock_writes(broken)

    def test_memory_profile_cli_choice_resolves_fields(self) -> None:
        program = decompile_rom(self.data, 30, explain=True, profile='hawaii-memory')
        writes = [w for s in program.meaning.settings for w in s.prediction.writes]
        direct = next(w for w in writes if w.domain == 'MMIO' and w.address == 0xa2f)
        self.assertEqual(direct.name, 'MC_SEQ_WR_CTL_D0')
        self.assertIn('DQS_DLY', {f.name for f in direct.fields})

    def test_static_explain_includes_sources_conditions_and_caller_paths(self) -> None:
        program = decompile_rom(self.data, 30, explain=True)
        self.assertTrue(program.meaning.settings)
        self.assertTrue(any(u['path'] == [30, 18] for u in program.meaning.setting_uses))
        text = render_program(program)
        for phrase in ('Conditional setting caller path 30 -> 18', 'terminal-fallback', 'index ROM', 'data ROM', 'conditional table63 mode0/1'):
            self.assertIn(phrase, text)


if __name__ == '__main__':
    unittest.main()
