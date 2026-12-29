from unittest import TestCase

from radeation_cli.atombios.routine_summary import SummaryLimits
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
