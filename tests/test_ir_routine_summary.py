from functools import lru_cache
from pathlib import Path
from unittest import TestCase

from radeation_cli.atombios.capabilities import supported
from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.descriptors import decode_descriptors
from radeation_cli.atombios.disasm import disassemble_table
from radeation_cli.atombios.ir import Program
from radeation_cli.atombios.routine_summary import SummaryLimits, summarize_routine
from radeation_cli.binary import Image
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_ir_summaries import (compare_prediction, entry_bindings, predict,
                                                  raw_observations)


ROOT = Path(__file__).resolve().parents[1]
ROMS = ('R9290X.Asus.4096.140805.rom', 'R9280X.Sapphire.3072.140727.rom', 'R9285.Gigabyte.2048.F4.rom')


@lru_cache(maxsize=4)
def lifted(data: bytes) -> tuple[Program, dict]:
    """Return the program and its dictionary. Callers must not change them."""
    program = decompile_rom(data)
    return program, program.to_dict()


def install_table(data: bytes | bytearray, index: int, raw: bytes | bytearray) -> bytes:
    changed = bytearray(data)
    offset = data[:0x10000].find(b'\xff' * max(512, len(raw)))
    if offset < 0:
        raise AssertionError('fixture has no free command-addressable space')
    changed[offset:offset + len(raw)] = raw
    image = Image(data)
    master = image.u16(image.header + 30)
    changed[master + 4 + index * 2:master + 6 + index * 2] = offset.to_bytes(2, 'little')
    return bytes(changed)


def command(body: bytes, workspace: int = 0, parameter_bytes: int = 0) -> bytes:
    return (len(body) + 6).to_bytes(2, 'little') + bytes([1, 1, workspace, parameter_bytes]) + body


def changed_layout(data: bytes, *, change_constant: bool = False, renumber: bool = False) -> bytes:
    image = Image(data)
    table = image.table('command', 48)
    raw = image.span(table['offset'], table['size'])
    decoded = disassemble_table(raw)
    changed = bytearray(raw[:6] + b'\x5a' + raw[6:])
    changed[:2] = len(changed).to_bytes(2, 'little')
    for instruction in decoded['instructions']:
        if instruction['name'] == 'JUMP':
            pos = instruction['offset'] + 2
            changed[pos:pos + 2] = (instruction['target'] + 1).to_bytes(2, 'little')
        for operand in instruction['operands']:
            if instruction['name'] == 'ADD' and operand.get('space') == 'IMM' and operand['value'] == 0x83:
                pos = operand['encoded_offset'] + 1
                changed[pos:pos + 2] = (0x84).to_bytes(2, 'little')
            if change_constant and instruction['name'] == 'MUL' and operand.get('space') == 'IMM' and operand['value'] == 2700:
                pos = operand['encoded_offset'] + 1
                changed[pos:pos + 4] = (2711).to_bytes(4, 'little')
    result = bytearray(install_table(data, 48, bytes(changed)))
    if renumber:
        master = image.u16(image.header + 30)
        a, b = master + 4 + 48 * 2, master + 4 + 49 * 2
        result[a:a + 2], result[b:b + 2] = result[b:b + 2], result[a:a + 2]
    return bytes(result)


class IRRoutineSummaryTests(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = (ROOT / 'bios' / ROMS[0]).read_bytes()
        cls.program = decompile_rom(cls.data)

    def summary(self, data=None, table=48, **kwargs):
        data = data or self.data
        return summarize_routine(lifted(data)[0], data, table,
                                 entry_context=dict(reg_block=0, io_mode=0), **kwargs)

    def check(self, data, table, inputs, summary=None) -> tuple:
        summary = summary or self.summary(data, table)
        result = execute(data, lifted(data)[1], table, 0, inputs)
        self.assertIsNone(result.error)
        predicted = predict(summary, raw_observations(result), entry_bindings(inputs))
        self.assertIsNone(compare_prediction(predicted, result))
        return predicted, result

    def test_real_corpus_paths_outputs_context_and_order(self) -> None:
        for name in ROMS:
            data = (ROOT / 'bios' / name).read_bytes()
            summary = self.summary(data)
            if '.Sapphire.' in name:
                self.assertEqual(len(summary.returning_paths), 1)
                self.assertEqual(sum(e.kind == 'read' for e in summary.returning_paths[0].effects), 3)
                self.assertTrue(any(e.guard is not None for e in summary.returning_paths[0].effects))
            else:
                self.assertEqual(len(summary.returning_paths), 5)
                self.assertIn('escapes bounded', summary.incomplete_paths[0].reason)
                payload = next(f for f in decompile_rom(data).functions if f.table['index'] == 48).classified_spans[0]['payload']
                final = summary.returning_paths[-1]
                reads = [r for r in final.rom_reads if r.rom_offset == payload['rom_offset'] + payload['size'] - 2]
                self.assertTrue(reads)
                self.assertTrue(all(r.size == 4 and len(bytes.fromhex(r.raw)) == 4 for r in reads))
            for selector in (0, 1, 7, 8, 63, 64, 95, 96, 127):
                self.check(data, 48, dict(reads=[dict(domain='MMIO', address=0x83, values=[0x3ffffff, selector << 8]),
                    dict(domain='MMIO', address=0x182, values=[0x3ffffff]),
                    dict(domain='MMIO', address=0x180, values=[0x100000, 0x200000])]), summary)
            for branch in (0, 0x2000):
                inputs = dict(parameters={'0': 0x03000000}, reads=[dict(domain='MMIO', address=0xaec, values=[branch])])
                mode = self.summary(data, 63, entry_parameters={0: 0x03000000})
                predicted, _ = self.check(data, 63, inputs, mode)
                self.assertEqual(len(predicted['writes']), 27)
                self.assertEqual([e[0] for e in predicted['writes'][-3:]], [59, 59, 59])
                self.assertEqual(len({e.value.value for e in mode.returning_paths[0].effects if e.kind == 'read'}), 16)
                indirect = [e for e in mode.returning_paths[0].effects if e.method_source]
                self.assertTrue(all(e.method_instruction and e.method_source.raw and e.method_instruction.raw for e in indirect))
            self.check(data, 59, {})

    def test_tahiti_conditional_fresh_reads_and_zero_divisor(self) -> None:
        data = (ROOT / 'bios' / ROMS[1]).read_bytes()
        summary = self.summary(data)
        for test, divisor in ((0, 0x200000), (0x100000, 0), (0x100000, 0x200000)):
            predicted, result = self.check(data, 48, dict(reads=[dict(domain='MMIO', address=0x182, values=[0x3ffffff]),
                dict(domain='MMIO', address=0x180, values=[test, divisor])]), summary)
            self.assertEqual(len(result.reads), 3 if test else 2)
            if test and not divisor:
                self.assertEqual(predicted['parameters'][0], 0)

    def test_valid_encoded_layout_renumber_and_constant_changes(self) -> None:
        inputs = dict(reads=[dict(domain='MMIO', address=0x83, values=[0xffffff, 0])])
        baseline, _ = self.check(self.data, 48, inputs)
        for renumber in (False, True):
            changed = changed_layout(self.data, renumber=renumber)
            self.assertFalse(supported(decode_descriptors(changed), 'table48-return'))
            predicted, _ = self.check(changed, 49 if renumber else 48, inputs)
            self.assertEqual(predicted['parameters'], baseline['parameters'])
        changed = changed_layout(self.data, change_constant=True)
        predicted, _ = self.check(changed, 48, inputs)
        self.assertNotEqual(predicted['parameters'], baseline['parameters'])

    def test_synthetic_shifted_caller_preserves_own_workspace(self) -> None:
        set_caller_workspace = bytes.fromhex('0305004d000000')
        call_table48 = bytes([0x52, 48])
        copy_workspace_to_parameter = bytes.fromhex('02020000')
        end_table = bytes([0x5b])
        body = set_caller_workspace + call_table48 + copy_workspace_to_parameter + end_table
        data = install_table(self.data, 49, command(body, workspace=1, parameter_bytes=4))
        summary = self.summary(data, 49)
        predicted, _ = self.check(data, 49, dict(reads=[dict(domain='MMIO', address=0x83, values=[0xffffff, 0])]), summary)
        self.assertEqual(predicted['parameters'][0], 77)
        self.assertIn(1, predicted['parameters'])
        self.assertEqual(predicted['workspace'], [77])
        self.assertEqual(predicted['calls'], [(48, 1)])
        self.assertTrue(all(e.call_path for e in summary.returning_paths[0].effects if e.source.table_index == 48))

    def test_explicit_budget_recursion_unknown_unlifted_and_escape(self) -> None:
        tiny = self.summary(limits=SummaryLimits(steps=1))
        self.assertFalse(tiny.complete)
        self.assertIn('budget', tiny.incomplete_paths[0].reason)
        recursive = install_table(self.data, 49, command(bytes.fromhex('52315b')))
        self.assertEqual(self.summary(recursive, 49).incomplete_paths[0].reason, 'recursive call')
        absent = next(i for i in range(80) if i not in {f.table['index'] for f in self.program.functions})
        missing = install_table(self.data, 49, command(bytes([0x52, absent, 0x5b])))
        self.assertTrue(self.summary(missing, 49).complete)
        unlifted = install_table(self.data, 49, command(bytes.fromhex('ff5b')))
        self.assertFalse(self.summary(unlifted, 49).complete)
        result = execute(self.data, self.program.to_dict(), 48, 0,
                         dict(reads=[dict(domain='MMIO', address=0x83, values=[16, 128 << 8])]))
        with self.assertRaises(ValueError):
            predict(self.summary(), raw_observations(result), entry_bindings({}))
