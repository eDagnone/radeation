"""Cross-ROM schema isolation and strict structural consumer contracts."""
from dataclasses import replace
import copy
from pathlib import Path
import struct
import unittest

from radeation_cli.atom_capabilities import capability, supported
from radeation_cli.atom_decompile import decompile_rom
from radeation_cli.atom_descriptors import DescriptorReport, decode_descriptors
from radeation_cli.atom_setting_callers import caller_summaries
from radeation_cli.atom_settings import (conditional_settings, explain_callers, explain_clock_callers,
    observe_setting_writes, observe_clock_writes, predict_settings, predict_clock_payload)
from radeation_cli.binary import Image
from tools.gcn_oracle.generate_atom_descriptor_cases import generate_cases
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_atom_settings import check_static_callers

ROOT = Path(__file__).resolve().parents[1]
ROMS = dict(hawaii='R9290X.Asus.4096.140805.rom', tahiti='R9280X.Sapphire.3072.140727.rom',
            tonga='R9285.Gigabyte.2048.F4.rom')


class StructuralSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = {name: (ROOT / 'bios' / file).read_bytes() for name, file in ROMS.items()}
        cls.reports = {name: decode_descriptors(data) for name, data in cls.data.items()}

    def changed(self, chip: str, kind: str, table: int, offset: int, raw: bytes) -> DescriptorReport:
        data = bytearray(self.data[chip])
        start = Image(data).table(kind, table)['offset'] + offset
        data[start:start + len(raw)] = raw
        return decode_descriptors(bytes(data))

    def test_variants_and_schema_are_independent(self) -> None:
        for chip, report in self.reports.items():
            self.assertEqual(report.applicability, 'supported')
            for name in ('table18', 'table30-transport', 'table63-mode01', 'table63-mode2'):
                self.assertTrue(supported(report, name), (chip, name))
            self.assertEqual(supported(report, 'profiling'), chip == 'hawaii')
            self.assertEqual(supported(report, 'module-shift'), chip == 'hawaii')
        modules = [d for d in self.reports['tonga'].descriptors if d.kind == 'vram-module']
        self.assertEqual([d.fields['module_size'] for d in modules], [45, 56, 56])
        self.assertEqual([d.fields['tuning_set_id'] for d in modules], [0, 0, 1])
        self.assertTrue(all('shift_count' not in d.fields for d in modules))
        self.assertEqual(capability(self.reports['tonga'], 'table31-transport').variant, 'tonga')

    def test_critical_register_rom_offset_branch_and_revision_mutations_reject_only_dependents(self) -> None:
        for table, offset, raw, dependent in ((63, 0x34, b'\xac\x0a', 'table63-mode01'),
                (30, 0xbe, b'\x17\x00', 'table30-transport'),
                (63, 0x1c, b'\x4a\x00', 'table63-mode2'),
                (63, 3, b'\xff', 'table63-mode01')):
            report = self.changed('tonga', 'command', table, offset, raw)
            self.assertFalse(supported(report, dependent))
            self.assertTrue(supported(report, 'memory-adjust'))
            self.assertTrue(supported(report, 'memory-clock-patch'))
        report = self.changed('tonga', 'command', 18, 0x17, b'\xff')
        self.assertFalse(supported(report, 'table18'))
        self.assertTrue(supported(report, 'memory-clock-patch-schema'))
        self.assertFalse(conditional_settings(report))

    def test_conversion_change_does_not_disable_mode01(self) -> None:
        report = self.changed('tonga', 'command', 38, 0x1b, b'\xff')
        self.assertFalse(supported(report, 'table63-mode2'))
        self.assertTrue(supported(report, 'table63-mode01'))
        block = next(d for d in report.descriptors if d.id == 'memory-clock-patch')
        selection = predict_settings(report, block.source.rom_offset, 40000, reg_block=0).selection
        self.assertEqual(len(predict_clock_payload(report, selection, reg_block=0)), 4)
        with self.assertRaises(ValueError):
            predict_clock_payload(report, selection, reg_block=0, mode=2)

    def test_unrelated_profile_and_root_changes_leave_settings_supported(self) -> None:
        for kind, table, offset, raw in (('data', 31, 0, struct.pack('<H', 96)),
                ('command', 0, 6, b'\xff')):
            report = self.changed('hawaii', kind, table, offset, raw)
            self.assertEqual(report.applicability, 'supported')
            self.assertEqual(len(conditional_settings(report)), 22)
        report = self.changed('hawaii', 'command', 62, 12, b'\xff')
        self.assertFalse(supported(report, 'table30-transport'))
        self.assertTrue(supported(report, 'table63-mode2'))
        self.assertFalse(any('-caller-' in c['name'] for c in generate_cases(report)))

    def test_unreachable_trailing_bytes_are_not_a_hash_gate(self) -> None:
        table = Image(self.data['tonga']).table('command', 63)
        report = self.changed('tonga', 'command', 63, 0, struct.pack('<H', table['size'] + 2))
        self.assertTrue(supported(report, 'table63-mode01'))
        self.assertTrue(supported(report, 'table63-mode2'))
        before = next(c.command for c in self.reports['tonga'].consumers if c.table == 63)
        after = next(c.command for c in report.consumers if c.table == 63)
        self.assertNotEqual(before.sha256, after.sha256)

    def test_v8_module_cannot_run_into_following_block(self) -> None:
        report = self.changed('tonga', 'data', 28, 24, struct.pack('<H', 178))
        self.assertFalse(supported(report, 'vram-schema'))
        self.assertFalse(any(d.kind == 'vram-module' for d in report.descriptors))
        self.assertFalse(supported(report, 'table30-transport'))

    def test_one_invalid_block_does_not_hide_the_other(self) -> None:
        report = self.reports['tonga']
        block = next(d for d in report.descriptors if d.id == 'memory-adjust')
        data = bytearray(self.data['tonga'])
        struct.pack_into('<H', data, block.source.rom_offset, 1)
        report = decode_descriptors(bytes(data))
        self.assertFalse(supported(report, 'memory-adjust'))
        self.assertTrue(supported(report, 'memory-clock-patch'))
        self.assertTrue(any(c['name'].startswith('signed-mask-') for c in generate_cases(report)))
        clock = next(d for d in report.descriptors if d.id == 'memory-clock-patch')
        self.assertTrue(predict_settings(report, clock.source.rom_offset, 40000, reg_block=0).writes)

    def test_invalid_clock_block_preserves_real_adjust_callers(self) -> None:
        block = next(d for d in self.reports['tonga'].descriptors if d.id == 'memory-clock-patch')
        data = bytearray(self.data['tonga'])
        struct.pack_into('<H', data, block.source.rom_offset, 1)
        report = decode_descriptors(bytes(data))
        self.assertFalse(supported(report, 'memory-clock-patch'))
        self.assertTrue(supported(report, 'table30-transport'))
        self.assertEqual(len([c for c in generate_cases(report) if '-caller-' in c['name']]), 3)

    def test_invalid_decoding_propagates_and_no_empty_module_support(self) -> None:
        report = self.changed('tonga', 'command', 63, 6, b'\xff')
        self.assertEqual(capability(report, 'table63-mode01').status, 'invalid')
        report = self.changed('tonga', 'data', 28, 16, b'\x00')
        self.assertFalse(supported(report, 'module-traversal'))
        self.assertFalse(supported(report, 'module-shift'))
        for module in [d for d in self.reports['tonga'].descriptors if d.kind == 'vram-module']:
            tuning = module.source.rom_offset + 0x16
            self.assertFalse(any(r.rom_offset <= tuning < r.rom_offset + r.size for r in module.unknown_ranges))

    def test_v8_per_tile_block_stops_at_remap_boundary(self) -> None:
        report = self.reports['tonga']
        block = next(d for d in report.descriptors if d.id == 'memory-per-tile')
        image = Image(self.data['tonga'])
        vram = image.table('data', 28)['offset']
        remap = vram + image.u16(vram + 12)
        data = bytearray(self.data['tonga'])
        position = block.fields['terminator_offset']
        while position + 4 <= remap:
            struct.pack_into('<I', data, position, 1)
            position += block.fields['data_record_size']
        report = decode_descriptors(bytes(data))
        self.assertFalse(supported(report, 'memory-per-tile'))
        self.assertTrue(supported(report, 'memory-clock-patch'))

    def test_tonga_programming_saved_bit_and_fresh_reads(self) -> None:
        report = self.reports['tonga']
        data = self.data['tonga']
        program = decompile_rom(data).to_dict()
        result = execute(data, program, 63, 0, dict(parameters={'0':40000}, reads=[
            dict(domain='MMIO', address=0x5cd, values=[0]),
            dict(domain='MMIO', address=0xa2f, values=[0x20000000, 0x12345678]),
            dict(domain='MMIO', address=0xa30, values=[0x89abcdef]),
            dict(domain='MMIO', address=0xa81, values=[0x11223344, 0x55667788])]))
        explanations = explain_callers(report, result)
        self.assertFalse(explanations[0].prediction.selection.query)
        self.assertEqual(explanations[0].prediction.physical_sequence(), observe_setting_writes(result)[explanations[0].call])
        clock = explain_clock_callers(report, result, explanations)[0]
        self.assertEqual([w.table_offset for w in clock.writes], [0x32, 0x38, 0x3e, 0x44])
        self.assertEqual([w.value & 0xffff for w in clock.writes[:2]], [0x3344, 0x5566])
        self.assertTrue(all(w.value & 0x20000000 for w in clock.writes[2:]))
        self.assertEqual([(63,w.table_offset,w.domain,w.address,w.value) for w in clock.writes], observe_clock_writes(result)[clock.call])

    def test_tonga_loop_uses_fresh_module_and_source_contract_each_iteration(self) -> None:
        report, data = self.reports['tonga'], self.data['tonga']
        program = decompile_rom(data)
        result = execute(data, program.to_dict(), 30, 0, {'reads':[
            dict(domain='MMIO',address=0x5cd,values=[i << 16 for i in (0,2,1,2,0,2,1,0)])]})
        explanations = explain_callers(report, result)
        uses = caller_summaries(report, program.call_graph, {30})
        checks = check_static_callers(uses, result, explanations)
        self.assertEqual(len(checks), 7)
        self.assertTrue(all(c['status'] == 'match' for c in checks), checks)
        self.assertEqual([e.prediction.selection.request >> 24 for e in explanations], [0,6,1,8,3,10,5])
        wrong_site = copy.deepcopy(result)
        child = next(e for e in wrong_site.entries if e['table'] == 62)
        wrong_site.visits[child['visit_index'] - 1]['offset'] = 0xff
        self.assertEqual(check_static_callers(uses, wrong_site, explanations)[0]['status'], 'mismatch')
        result.entries[0]['reg_block'] = 1
        self.assertEqual(check_static_callers(uses, result, explanations)[0]['status'], 'inconclusive')

    def test_schema_evidence_rejects_mutated_sources_and_metadata(self) -> None:
        report = self.reports['tonga']
        program = decompile_rom(self.data['tonga'])
        for field, value in (('ordinal', 12), ('tuning_set_id', 15), ('module_size', 14)):
            changed = copy.deepcopy(report)
            module = next(d for d in changed.descriptors if d.id == 'module-0')
            module.fields[field] = value
            with self.assertRaises(ValueError):
                caller_summaries(changed, program.call_graph, {30})
        changed = copy.deepcopy(report)
        block = next(d for d in changed.descriptors if d.id == 'memory-adjust')
        block.fields['data_record_size'] += 4
        with self.assertRaises(ValueError):
            conditional_settings(changed)
        changed = replace(report, descriptors=[replace(d, source=replace(d.source, rom_offset=d.source.rom_offset+1))
            if d.id == 'memory-adjust' else d for d in report.descriptors])
        with self.assertRaises(ValueError):
            conditional_settings(changed)

    def test_hawaii_names_remain_pci_guarded(self) -> None:
        for chip in ('tahiti', 'tonga'):
            report = self.reports[chip]
            block = next(d for d in report.descriptors if d.id == 'memory-clock-patch')
            profile = {'pci_vendor_id':0x1002,'pci_device_ids':[0x67b0]}
            with self.assertRaises(ValueError):
                predict_settings(report, block.source.rom_offset, 40000, reg_block=0, profile=profile)


if __name__ == '__main__':
    unittest.main()
