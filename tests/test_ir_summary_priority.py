from dataclasses import replace
from unittest import TestCase

from radeation_cli.atom_decompile import decompile_rom
from radeation_cli.atom_ir import Expr, constant, intrinsic, variable
from radeation_cli.atom_routine_summary import SummaryLimits, expression_value, summarize_routine
from tests import test_ir_summary_contracts as contracts
from tools.gcn_oracle.verify_ir_summaries import entry_bindings, predict, raw_observations


class SummaryPriorityTests(TestCase):
    setUpClass = classmethod(contracts.SummaryContractTests.setUpClass.__func__)
    fixture = contracts.SummaryContractTests.fixture
    summary = contracts.SummaryContractTests.summary
    compare = contracts.SummaryContractTests.compare
    def test_optional_reads_and_writes_reconverge_without_path_fanout(self) -> None:
        data, program = self.fixture('4a25940301 441b00 0200019503 0105100009000000 0200029603 5b')
        summary = self.summary(data, program, limits=SummaryLimits(paths=1))
        self.assertTrue(summary.complete)
        self.assertEqual(len(summary.returning_paths), 1)
        for value in (0, 1):
            inputs = dict(reads=[dict(domain='MMIO', address=0x394, values=[value]),
                                 dict(domain='MMIO', address=0x395, values=[7]),
                                 dict(domain='MMIO', address=0x396, values=[11])])
            predicted, result = self.compare(data, program, summary, inputs)
            self.assertEqual(len(result.physical_reads), 2 + value)
            self.assertEqual(len(predicted['writes']), value)
            reads = raw_observations(result)
            if value:
                with self.assertRaises(ValueError):
                    predict(summary, reads[:1] + reads[2:], entry_bindings(inputs))
                with self.assertRaises(ValueError):
                    predict(summary, [reads[0], reads[2], reads[1]], entry_bindings(inputs))
            else:
                extra = dict(reads[0], address=0x395)
                with self.assertRaises(ValueError):
                    predict(summary, reads[:1] + [extra] + reads[1:], entry_bindings(inputs))

    def test_repeated_diamonds_keep_each_optional_observation_fresh(self) -> None:
        body = bytearray()
        for _ in range(6):
            body.extend(bytes.fromhex('4a25940301'))
            body.extend(b'\x44' + (6 + len(body) + 8).to_bytes(2, 'little'))
            body.extend(bytes.fromhex('0200019503'))
        body.append(0x5b)
        data, program = self.fixture(body.hex())
        summary = self.summary(data, program, limits=SummaryLimits(paths=1))
        self.assertTrue(summary.complete)
        for values in ([0] * 6, [1] * 6, [0, 1, 1, 0, 1, 0]):
            inputs = dict(reads=[dict(domain='MMIO', address=0x394, values=values),
                                 dict(domain='MMIO', address=0x395, values=[7, 8, 9, 10, 11, 12])])
            self.compare(data, program, summary, inputs)

    def test_symbolic_unsigned_and_signed_shift_domains(self) -> None:
        for name, body, maximum in (
                ('ws_bit', '03014300 02020144 5b', 31),
                ('shl32', '02050101000000 6e010100 5b', 32),
                ('shr32', '02050100000080 74010100 5b', 32)):
            data, program = self.fixture(body)
            summary = self.summary(data, program)
            self.assertEqual(len(summary.returning_paths), 1, name)
            self.assertTrue(any('undefined' in r.reason for r in summary.incomplete_paths), name)
            for count in (0, 30, 31, 32, 255):
                inputs = dict(parameters={'0': count})
                if count < maximum:
                    self.compare(data, program, summary, inputs)
                else:
                    with self.assertRaises(ValueError):
                        predict(summary, [], entry_bindings(inputs))

    def test_select_guards_an_undefined_shift_arm(self) -> None:
        data, program = self.fixture('0305004d000000 5b', workspace=1)
        function = next(f for f in program.functions if f.table['index'] == 49)
        operation = function.blocks[0].operations[0]
        expression = Expr('select', '', (variable('ctx.equal', 1), intrinsic('ws_bit', constant(31)), constant(7)))
        function.blocks[0].operations[0] = replace(operation, arguments=(*operation.arguments[:-1], expression))
        summary = summarize_routine(program, data, 49)
        self.assertEqual(len(summary.returning_paths), 1)
        path, = summary.returning_paths
        for condition in (0, 1):
            bindings = dict(entry_bindings({}), **{'entry.ctx.equal': condition})
            self.assertEqual(expression_value(path.condition, bindings), 1 - condition)
            self.assertEqual(expression_value(summary.incomplete_paths[0].condition, bindings), condition)
        self.assertEqual(expression_value(path.workspace[0], entry_bindings({})), 7)
        expression = replace(expression, args=(expression.args[0], intrinsic('ws_bit', variable('ctx.shift', 8)), expression.args[2]))
        function.blocks[0].operations[0] = replace(operation, arguments=(*operation.arguments[:-1], expression))
        summary = summarize_routine(program, data, 49)
        for condition, count in ((0, 31), (1, 30), (1, 31), (0, 255)):
            bindings = dict(entry_bindings({}), **{'entry.ctx.equal': condition, 'entry.ctx.shift': count})
            self.assertEqual(expression_value(summary.returning_paths[0].condition, bindings), int(not condition or count < 31))
            self.assertEqual(expression_value(summary.incomplete_paths[0].condition, bindings), int(bool(condition) and count >= 31))

    def test_calls_and_unknown_scratch_aliases_keep_ordinary_guarded_paths(self) -> None:
        data, program = self.fixture('4a25940301 441000 523b 5b')
        summary = self.summary(data, program)
        self.assertEqual(len(summary.returning_paths), 2)
        for value in (0, 1):
            self.compare(data, program, summary, dict(reads=[dict(domain='MMIO', address=0x394, values=[value])]))
        data, program = self.fixture('4a25940301 441800 3b0100 04050009000000 5b')
        summary = self.summary(data, program)
        self.assertEqual(len(summary.returning_paths), 1)
        self.assertTrue(any('invalidated' in r.reason for r in summary.incomplete_paths))
        self.compare(data, program, summary, dict(reads=[dict(domain='MMIO', address=0x394, values=[0])]))

    def test_polling_with_symbolic_shift_keeps_undefined_domain_residual(self) -> None:
        data, program = self.fixture('03014300 4a02940344 490a00 5b')
        summary = self.summary(data, program, limits=SummaryLimits(paths=4, steps=100))
        self.assertTrue(any('undefined ws_bit' in r.reason for r in summary.incomplete_paths))
        self.compare(data, program, summary, dict(parameters={'0': 0}, reads=[dict(domain='MMIO', address=0x394, values=[0])]))
        with self.assertRaises(ValueError):
            predict(summary, [], entry_bindings(dict(parameters={'0': 31})))
