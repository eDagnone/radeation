from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from radeation_cli.atom_capabilities import supported
from radeation_cli.atom_decompile import decompile_rom, render_program
from radeation_cli.atom_descriptors import decode_descriptors
from radeation_cli.atom_disasm import disassemble_table
from radeation_cli.atom_ir import constant, intrinsic, variable
from radeation_cli.atom_routine_summary import SummaryLimits, expression_value, render_summary, summarize_routine
from radeation_cli.binary import Image
from tools.gcn_oracle.verify_atom_decompile import execute
from tools.gcn_oracle.verify_ir_summaries import (compare_prediction, entry_bindings, predict,
                                                raw_observations, validate_summary)


ROOT = Path(__file__).resolve().parents[1]
ROMS = ('R9290X.Asus.4096.140805.rom', 'R9280X.Sapphire.3072.140727.rom', 'R9285.Gigabyte.2048.F4.rom')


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
        return summarize_routine(self.program if data == self.data else decompile_rom(data), data, table,
                                 entry_context=dict(reg_block=0, io_mode=0), **kwargs)

    def check(self, data, table, inputs, summary=None) -> tuple:
        program = self.program if data == self.data else decompile_rom(data)
        summary = summary or self.summary(data, table)
        result = execute(data, program.to_dict(), table, 0, inputs)
        self.assertIsNone(result.error)
        predicted = predict(summary, raw_observations(result), entry_bindings(inputs))
        self.assertIsNone(compare_prediction(predicted, result))
        return predicted, result

    def test_declared_entry_parameters_require_storage(self) -> None:
        empty = self.summary(table=59, entry_parameters={})
        self.assertEqual(empty.required_parameter_dwords, 0)

        declared = self.summary(table=59, entry_parameters={99: 7})
        self.assertEqual(declared.required_parameter_dwords, 100)
        self.assertEqual(len(declared.returning_paths), 1)
        self.assertEqual(dict(declared.returning_paths[0].parameters)[99], constant(7))

        read_parameter100 = bytes.fromhex('030100645b')
        data = install_table(self.data, 49, command(read_parameter100, workspace=1))
        read = self.summary(data, 49, entry_parameters={99: 7})
        self.assertEqual(read.required_parameter_dwords, 101)
        self.assertEqual(len(read.returning_paths), 1)
        self.assertEqual(read.returning_paths[0].workspace, (variable('entry.PS[100]'),))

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

    def test_read_and_source_corruption_controls(self) -> None:
        inputs = dict(parameters={'0': 0x03000000})
        summary = self.summary(table=63, entry_parameters={0: 0x03000000})
        _, result = self.check(self.data, 63, inputs, summary)
        reads = raw_observations(result)
        for changed in (reads[:-1], [*reads, reads[-1]], [reads[1], reads[0], *reads[2:]],
                        [dict(reads[0], offset=reads[0]['offset'] + 1), *reads[1:]]):
            with self.assertRaises(ValueError):
                predict(summary, changed, entry_bindings(inputs))
        with self.assertRaises(ValueError):
            validate_summary(replace(summary, source_sha256='0' * 64), self.program, self.data)
        damaged = bytearray(self.data)
        damaged[0] ^= 1
        with self.assertRaises(ValueError):
            summarize_routine(self.program, bytes(damaged), 48)
        source = summary.sources[0]
        with self.assertRaises(ValueError):
            validate_summary(replace(summary, sources=(replace(source, raw='00' * source.size), *summary.sources[1:])), self.program, self.data)

    def test_program_metadata_and_payload_corruption_rejected(self) -> None:
        def rejected(change) -> None:
            program = deepcopy(self.program)
            function = next(f for f in program.functions if f.table['index'] == 48)
            change(function)
            with self.assertRaises(ValueError):
                summarize_routine(program, self.data, 48)

        for key in ('index', 'offset', 'size', 'format', 'revision'):
            rejected(lambda f, key=key: f.table.update({key: f.table[key] + 1}))
        for key in ('workspace_dwords', 'parameter_bytes'):
            rejected(lambda f, key=key: setattr(f, key, getattr(f, key) + 1))
        source = next(f for f in self.program.functions if f.table['index'] == 48).instructions[0]
        for changes in (dict(table_index=49), dict(table_offset=source.table_offset + 1),
                        dict(rom_offset=source.rom_offset + 1), dict(size=source.size + 1),
                        dict(table_offset=-1), dict(raw='00' * source.size)):
            rejected(lambda f, changes=changes: setattr(f, 'instructions', (replace(source, **changes), *f.instructions[1:])))
        for key in ('table_index', 'offset', 'rom_offset', 'size'):
            rejected(lambda f, key=key: f.classified_spans[0].update({key: f.classified_spans[0][key] + 1}))
        for key in ('offset', 'rom_offset', 'size'):
            rejected(lambda f, key=key: f.classified_spans[0]['payload'].update({key: f.classified_spans[0]['payload'][key] + 1}))
        rejected(lambda f: f.classified_spans[0]['payload'].update(raw='00'))
        rejected(lambda f: f.classified_spans[0].update(id='forged'))
        function = next(f for f in self.program.functions if f.table['index'] == 48)
        span = function.classified_spans[0]
        damaged = bytearray(self.data)
        damaged[span['rom_offset']] = 0
        program = deepcopy(self.program)
        program.source_sha256 = sha256(damaged).hexdigest()
        target = next(f for f in program.functions if f.table['index'] == 48).classified_spans[0]
        target['raw'] = bytes(damaged[span['rom_offset']:span['rom_offset'] + span['size']]).hex()
        with self.assertRaisesRegex(ValueError, 'PROCESS_DS framing'):
            summarize_routine(program, bytes(damaged), 48)

    def test_ws_bit_and_finite_analysis_budgets(self) -> None:
        data = install_table(self.data, 49, command(bytes.fromhex('0305004d0000005b'), workspace=1))
        for count in (variable('ctx.shift', 8), constant(31), constant(32), constant(0xffffffff)):
            program = decompile_rom(data)
            function = next(f for f in program.functions if f.table['index'] == 49)
            operation = function.blocks[0].operations[0]
            function.blocks[0].operations[0] = replace(operation, arguments=(*operation.arguments[:-1], intrinsic('ws_bit', count)))
            summary = summarize_routine(program, data, 49)
            self.assertEqual(bool(summary.returning_paths), count.kind == 'variable')
            self.assertIn('ws_bit count', summary.incomplete_paths[0].reason)
        for key in ('paths', 'expression_nodes'):
            for value in (float('inf'), float('nan'), 1.5, 0, -1):
                with self.assertRaises(ValueError):
                    self.summary(limits=replace(SummaryLimits(), **{key: value}))
        for limits in (SummaryLimits(paths=1), SummaryLimits(expression_nodes=2)):
            summary = self.summary(limits=limits)
            self.assertTrue(summary.incomplete_paths)
            self.assertTrue(any('budget' in p.reason for p in summary.incomplete_paths))

    def test_repeated_callee_freshness_and_duplicate_identity_rejection(self) -> None:
        call_table48, end_table = bytes([0x52, 48]), bytes([0x5b])
        data = install_table(self.data, 49, command(call_table48 + call_table48 + end_table))
        summary = self.summary(data, 49)
        inputs = dict(reads=[dict(domain='MMIO', address=0x83, values=[16, 0, 32, 0])])
        predicted, result = self.check(data, 49, inputs, summary)
        self.assertEqual(predicted['calls'], [(48, 0), (48, 0)])
        path = next(p for p in summary.returning_paths if len([e for e in p.effects if e.kind == 'read']) == 4)
        reads = [e for e in path.effects if e.kind == 'read']
        self.assertEqual(len({e.value.value for e in reads}), 4)
        observations = raw_observations(result)
        wrong_ancestry = [dict(r, call_path=()) for r in observations]
        with self.assertRaises(ValueError):
            predict(summary, wrong_ancestry, entry_bindings(inputs))
        for duplicate in (replace(reads[1], value=reads[0].value),
                          replace(reads[1], source=reads[0].source, call_path=reads[0].call_path, occurrence=reads[0].occurrence)):
            effects = tuple(duplicate if e is reads[1] else e for e in path.effects)
            damaged = replace(summary, returning_paths=(replace(path, effects=effects),))
            with self.assertRaisesRegex(ValueError, 'raw-read identity'):
                predict(damaged, observations, entry_bindings(inputs))

    def test_text_renders_outputs_and_ordered_effect_provenance(self) -> None:
        summary = self.summary(table=63, entry_parameters={0: 0x03000000})
        text = render_summary(summary)
        path = summary.returning_paths[0]
        self.assertIn('ctx.reg_block =', text)
        self.assertIn('WS[0] =', text)
        self.assertIn('call table 59, PS base', text)
        self.assertIn('read.', text)
        self.assertIn('IIO method ROM', text)
        self.assertIn('IIO instruction ROM', text)
        self.assertIn('identity ', text)
        self.assertIn('source t63+', text)
        self.assertEqual(text.count(' *   Effect '), sum(len(p.effects) for p in (*summary.returning_paths, *summary.incomplete_paths)))

    def test_ir_summary_does_not_call_any_executor_and_cli_schema(self) -> None:
        with patch('tools.gcn_oracle.execute_atom_ir.Machine.call', side_effect=AssertionError('executor')):
            program = decompile_rom(self.data, table_index=63, explain=True)
            summary, = program.meaning.ir_routine_summaries
            self.assertEqual(len(summary.returning_paths), 1)
            self.assertEqual(summary.entry_parameters[0][1].value, 'insert')
            self.assertIn('IR-derived routine summary', render_program(program))
            encoded = program.meaning.to_dict()['ir_routine_summaries'][0]
            self.assertEqual(encoded['schema'], 'atombios-ir-routine-summary-v1')
            self.assertIn('Independent', encoded['relationship_to_audited_summaries'])
