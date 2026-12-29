"""Clock payload expressions against actual table63 and table38 behavior."""
from pathlib import Path
from unittest import TestCase

from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.descriptors import decode_descriptors
from radeation_cli.atombios.settings import (explain_callers,
                                             explain_clock_callers, observe_clock_writes)
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_atom_settings import check_conversions, prediction_controls, setting_cases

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
