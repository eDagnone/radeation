import shutil
import tempfile
import unittest
from pathlib import Path

from tests.test_atom_verification import REFERENCE, command, fixture
from tools.gcn_oracle.build_atom_interpreter import build as build_reference
from tools.gcn_oracle.build_decompiled_atom import build as build_rendered
from tools.gcn_oracle.verify_routine_contract import verify


@unittest.skipUnless(shutil.which('cc') and (REFERENCE / 'atom.c').exists(),
                     'C compiler and saved Linux reference required')
class RoutineContractVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.directory = Path(cls.tmp.name)
        cls.rom = cls.directory / 'poll.rom'
        cls.rom.write_bytes(fixture({0: command('4a6583001f4906005b')}))
        build_reference(REFERENCE / 'atom.c', REFERENCE / 'atom.h', cls.directory / 'oracle')
        build_rendered(cls.rom, cls.directory / 'oracle/atom_oracle.c', cls.directory / 'compiled')

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def check_query(self, cases):
        query = dict(table=0, context=dict(reg_block=0, io_mode=0),
                     read_constraints=[dict(domain='MMIO', address=0x83, mask=0xff, value=7)],
                     cases=[dict(name=name, expected=expected,
                                 inputs=dict(reads=[dict(domain='MMIO', address=0x83, values=values)]))
                            for name, expected, values in cases])
        return verify(self.rom, query, self.directory / 'oracle/atom_oracle',
                      self.directory / 'compiled/decompiled_atom')[0]

    def test_conditional_returns_and_matching_truncation_stay_distinct(self) -> None:
        report = self.check_query([('ready', 'complete', [0x107, 7]),
                                   ('never', 'truncated', [0x107])])
        self.assertTrue(report['passed'])
        self.assertEqual(len(report['runs']), 6)
        self.assertTrue(all(r['completed'] for r in report['runs'][:3]))
        self.assertTrue(all(not r['completed'] and 'prediction_error' in r for r in report['runs'][3:]))

    def test_matching_truncation_cannot_hide_violated_assumptions(self) -> None:
        report = self.check_query([('wrong-read-fact', 'truncated', [0x100])])
        self.assertFalse(report['passed'])
        self.assertTrue(all(r['classification'] == 'truncated' for r in report['runs']))
        self.assertTrue(all(not r['assumptions_satisfied'] and not r['passed'] for r in report['runs']))
