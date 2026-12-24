from dataclasses import replace
from pathlib import Path
from unittest import TestCase

from radeation_cli.atom_decompile import decompile_rom
from radeation_cli.atom_ir import constant, variable
from radeation_cli.atom_routine_summary import SummaryLimits, summarize_routine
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

    def test_two_block_polling_scc_keeps_optional_reads(self) -> None:
        data, program = self.fixture('4a6594031f 490600 4a6595031f 490600 5b')
        summary = self.summary(data, program)
        self.assertEqual(summary.loops[0].members, (6, 14))
        loop = summary.returning_paths[0].effects[0].loop
        self.assertEqual(len(loop.iterations), 3)
        for first, second in (([0], [0]), ([0x100, 0, 0], [0x100, 0])):
            self.compare(data, program, summary, dict(reads=[dict(domain='MMIO', address=0x394, values=first), dict(domain='MMIO', address=0x395, values=second)]))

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

    def test_unknown_scratch_write_invalidates_alias_and_has_guard(self) -> None:
        data, program = self.fixture('04050007000000 3b0100 04050009000000 3b0500000000 02030100 5b')
        summary = self.summary(data, program)
        self.assertFalse(summary.returning_paths)
        self.assertIn('invalidated', summary.incomplete_paths[0].reason)
        self.assertIsNotNone(summary.incomplete_paths[0].effects[-1].guard)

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

    def test_declared_raw_read_constraints_are_checked(self) -> None:
        data, program = self.fixture('0200009403 5b')
        summary = self.summary(data, program, read_constraints={('MMIO', 0x394): (0xff, 7)})
        self.compare(data, program, summary, dict(reads=[dict(domain='MMIO', address=0x394, values=[0x10007])]))
        result = execute(data, program.to_dict(), 49, 0, dict(reads=[dict(domain='MMIO', address=0x394, values=[8])]))
        with self.assertRaises(ValueError):
            predict(summary, raw_observations(result), entry_bindings({}))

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

    def test_loop_survives_encoded_nop_rebase_and_mask_change(self) -> None:
        for body, values in (('5a 4a6594031f 490700 5b', [0x100, 0]),
                             ('4a65940303 490600 5b', [0x400])):
            data, program = self.fixture(body)
            summary = self.summary(data, program)
            self.assertTrue(summary.loops)
            self.compare(data, program, summary, dict(reads=[dict(domain='MMIO',address=0x394,values=values)]))

    def test_selector_reads_and_loop_read_preconditions_stay_independent(self) -> None:
        data, program = self.fixture('0105820034120000 0200008200 5b')
        summary = self.summary(data, program)
        predicted, result = self.compare(data, program, summary)
        self.assertEqual(predicted['parameters'][0], 0x1234)
        self.assertEqual(result.physical_reads[0]['address'], 0x82)
        data, program = self.fixture('4a6594031f 490600 5b')
        summary = self.summary(data, program, read_constraints={('MMIO',0x394):(0x200000,0)})
        _, result = self.compare(data, program, summary, dict(reads=[dict(domain='MMIO',address=0x394,values=[0x100,0])]))
        changed = raw_observations(result)
        changed[0] = dict(changed[0], value=changed[0]['value'] | 0x200000)
        with self.assertRaises(ValueError):
            predict(summary, changed, entry_bindings({}))
