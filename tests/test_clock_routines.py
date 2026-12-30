from pathlib import Path
from unittest import TestCase

from radeation_cli.atombios.clock_routines import bind_reads, routine_return
from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.descriptors import decode_descriptors
from radeation_cli.atombios.settings import explain_clock_callers, observe_clock_writes
from radeation_cli.atombios.setting_expr import evaluate
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_atom_settings import check_routine_returns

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
        program = decompile_rom(data).to_dict() if data else self.program
        return execute(data or self.data, program, 48, 0,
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
