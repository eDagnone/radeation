import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for modern graph checks') from error
    raise

from radeation_qt.document import EditorDocument, curves


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ('RXVega64.AMD.8192.170320', 'RX5700XT.Dicasver.8192.230213',
           'RX6700XT.Biostar.12288.210125', 'RX7700XT.XFX.12288.230801',
           'RX9070XT.PowerColor.16384.250813')


class ModernCurveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.docs = [EditorDocument.load(ROOT / 'bios' / (name + '.rom')) for name in SAMPLES]

    def test_invalid_or_missing_descriptors_do_not_invent_graphs(self) -> None:
        doc = self.docs[1]
        graph = curves(doc)[0]
        count = next(b for b in graph.sources if b.name == 'NumDiscreteLevels')
        original = count.value
        try:
            for value in (0, 3, 999):
                count.entry['value'] = value
                self.assertFalse(any(g.title == graph.title for g in curves(doc)))
        finally:
            count.entry['value'] = original
        policy = doc.data['powerplay'][0]
        descriptors = policy['sections'].pop('smc_pptable.DpmDescriptor')
        try:
            self.assertEqual(curves(doc), [])
        finally:
            policy['sections']['smc_pptable.DpmDescriptor'] = descriptors
