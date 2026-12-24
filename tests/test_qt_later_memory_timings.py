"""BIOS and JSON imports expose the same timing metadata in the Qt table."""
import copy
import json
import os
from pathlib import Path
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError:
    raise unittest.SkipTest('Install requirements-qt.txt for Qt timing checks')

from radeation_cli import engine
from radeation_cli.binary import BiosError
from radeation_qt.document import EditorDocument
from radeation_qt.app import MainWindow
from radeation_qt.widgets import FieldModel, Spreadsheet

ROOT = Path(__file__).resolve().parents[1]


class LaterMemoryTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_names_and_conversion_evidence_survive_bios_and_json_import(self) -> None:
        cases = (
            ('X1800XT.PowerColor.256.051123.rom', '.timings.trcdr', 'tRCDRD', 'MCLK_Hz'),
            ('RX580.Asus.8192.170328.rom', '/trcdr', 'tRCDRD', 'time_seconds = value / command_clock_Hz'),
            ('RXVega64.AMD.8192.170320.rom', '/hbm2/RCDRD', 'tRCDRD', 'Conversion unverified'),
            ('RX5700XT.Dicasver.8192.230213.rom', '/registers/5/gddr6/tCL', 'tCL', 'Conversion unverified'),
            ('RX6700XT.Biostar.12288.210125.rom', '/straps/0/RL', 'tRL', 'Conversion unverified'),
        )
        for filename, suffix, label, formula in cases:
            with self.subTest(filename=filename):
                data = (ROOT / 'bios' / filename).read_bytes()
                exported = engine.export_document(data)
                self.assertEqual(engine.import_document(exported), data)
                original = next(f for f in exported['fields'] if f['path'].endswith(suffix))
                self.assertEqual(original['name'], label)
                self.assertIn(formula, original['description'])
                stale = copy.deepcopy(exported)
                field = next(f for f in stale['fields'] if f['path'] == original['path'])
                field.update(name='stale name', description='stale conversion')
                with self.assertRaises(BiosError):
                    EditorDocument(stale)
                for document in (exported, json.loads(json.dumps(exported))):
                    editor = EditorDocument(document)
                    model = FieldModel(editor, [b for b in editor.bindings
                                               if b.category == 'Memory timings'])
                    row = next(i for i, b in enumerate(model.bindings) if b.key == original['path'])
                    self.assertEqual(model.index(row, 1).data(), label)
                    self.assertIn(formula, model.index(row, 5).data())
                window = MainWindow()
                try:
                    window.document = editor
                    page = window.table_page([model.bindings[row]], 'Memory timings')
                    window.setCentralWidget(page)
                    table = page.findChild(Spreadsheet)
                    window.show()
                    for width in (1280, 1800, 1100):
                        window.resize(width, 820)
                        QTest.qWait(20)
                        self.assertEqual(table.model().index(0, 1).data(), label)
                        self.assertIn(formula, table.model().index(0, 5).data())
                        self.assertGreaterEqual(table.rowHeight(0) + 1, table.sizeHintForRow(0))
                finally:
                    window.close()


if __name__ == '__main__':
    unittest.main()
