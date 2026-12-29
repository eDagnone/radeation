"""Cross-ROM schema isolation and strict structural consumer contracts."""
from pathlib import Path
import struct
import unittest

from radeation_cli.atombios.capabilities import capability, supported
from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.descriptors import DescriptorReport, decode_descriptors
from radeation_cli.atombios.settings import (conditional_settings, explain_callers, explain_clock_callers,
                                             observe_setting_writes, observe_clock_writes, predict_settings)
from radeation_cli.binary import Image
from tools.gcn_oracle.generate_atom_descriptor_cases import generate_cases
from tools.gcn_oracle.verify_atom_decompile import execute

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


if __name__ == '__main__':
    unittest.main()
