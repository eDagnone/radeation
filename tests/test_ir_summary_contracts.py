from pathlib import Path
from unittest import TestCase

from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.routine_summary import summarize_routine
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_ir_summaries import compare_prediction, entry_bindings, predict, raw_observations
from tests.test_ir_routine_summary import command, install_table

ROOT = Path(__file__).resolve().parents[1]


class SummaryContractTests(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.original = (ROOT / 'bios/R9290X.Asus.4096.140805.rom').read_bytes()

    def fixture(self, body, **kwargs) -> tuple:
        data = install_table(self.original, 49, command(bytes.fromhex(body), **kwargs))
        return data, decompile_rom(data)

    def summary(self, data, program, **kwargs):
        return summarize_routine(program, data, 49, entry_context=dict(io_mode=0, reg_block=0, fb_base=0), **kwargs)

    def compare(self, data, program, summary, inputs=None) -> tuple:
        inputs = inputs or {}
        result = execute(data, program.to_dict(), 49, 0, inputs)
        self.assertIsNone(result.error)
        predicted = predict(summary, raw_observations(result), entry_bindings(inputs))
        self.assertIsNone(compare_prediction(predicted, result))
        return predicted, result

    def test_polling_loop_relates_last_state_and_repeated_fresh_reads(self) -> None:
        data, program = self.fixture('4a6594031f 490600 5b')
        summary = self.summary(data, program)
        self.assertEqual(len(summary.returning_paths), 1)
        self.assertEqual(len(summary.incomplete_paths), 1)
        self.assertIn('forever', summary.incomplete_paths[0].reason)
        self.assertEqual(summary.loops[0].members, (6,))
        for values in ([0], [0x100, 0x200, 0], [0x100] * 300 + [0]):
            _, result = self.compare(data, program, summary, dict(reads=[dict(domain='MMIO', address=0x394, values=values)]))
            self.assertEqual(len(result.physical_reads), len(values))
        _, result = self.compare(data, program, summary, dict(reads=[dict(domain='MMIO', address=0x394, values=[0])]))
        reads = raw_observations(result)
        with self.assertRaises(ValueError):
            predict(summary, [dict(reads[0], value=0x100)], entry_bindings({}))

    def test_loop_preserves_ordered_per_iteration_writes(self) -> None:
        data, program = self.fixture('0105100007000000 4a6594031f 490600 5b')
        summary = self.summary(data, program)
        predicted, _ = self.compare(data, program, summary, dict(reads=[dict(domain='MMIO', address=0x394, values=[0x100, 0x200, 0])]))
        self.assertEqual(len(predicted['writes']), 3)

    def test_scratch_write_read_unaligned_and_undefined_boundary(self) -> None:
        data, program = self.fixture('3b0501000000 04050007000000 02030100 5b')
        summary = self.summary(data, program)
        predicted, _ = self.compare(data, program, summary)
        self.assertEqual(predicted['scratch'], {0: 7})
        self.assertEqual(predicted['parameters'][1], 7)
        for base, index in ((16384, 0), (0xfffffffc, 1)):
            body = '3b05' + base.to_bytes(4, 'little').hex() + '020300' + bytes([index]).hex() + ' 5b'
            data, program = self.fixture(body)
            summary = self.summary(data, program)
            self.assertFalse(summary.returning_paths)
            self.assertTrue(any('out-of-range' in p.reason or 'wrap' in p.reason for p in summary.incomplete_paths))

    def test_call_contract_cache_and_context_specialization(self) -> None:
        data, program = self.fixture('523b 523b 5b')
        summary = self.summary(data, program)
        self.compare(data, program, summary)
        self.assertEqual([a.cache_hit for a in summary.call_applications], [False, True])
        reads = [e.value for e in summary.returning_paths[0].effects if e.kind == 'read']
        self.assertEqual(len(set(reads)), 6)
        other = summarize_routine(program, data, 49, entry_context=dict(io_mode=0, reg_block=4))
        self.assertNotEqual(summary.returning_paths[0].effects[1].address, other.returning_paths[0].effects[1].address)
        changed, changed_program = self.fixture('523b 5a 523b 5b')
        self.assertNotEqual(summary.source_sha256, self.summary(changed, changed_program).source_sha256)

    def test_ordinary_data_table_reads_have_source_bounds_and_raw_evidence(self) -> None:
        data, program = self.fixture('661c 0204000000 5b')
        summary = self.summary(data, program)
        self.assertTrue(summary.complete)
        self.compare(data, program, summary)
        reads = summary.returning_paths[0].rom_reads
        data_read = next(r for r in reads if r.purpose == 'rom_read32le')
        self.assertIn('data:28', data_read.containers)
        region = next(r for r in summary.memory_regions if r.identity == 'data:28')
        self.assertLessEqual(region.rom_offset, data_read.rom_offset)
        self.assertLess(data_read.rom_offset, region.rom_offset + region.size)
        self.assertEqual(data_read.raw, data[data_read.rom_offset:data_read.rom_offset + 4].hex())
        data, program = self.fixture('6600 0204000018 5b')
        self.assertFalse(self.summary(data, program).complete)
