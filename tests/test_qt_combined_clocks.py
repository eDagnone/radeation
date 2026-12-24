import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for combined editor checks') from error
    raise

from radeation_cli import engine
from radeation_qt.curve_table import CurveTable
from radeation_qt.app import MainWindow


class DirectClockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_linked_edits_conflicts_and_independent_records(self):
        window = MainWindow()
        path = Path(__file__).resolve().parents[1] / 'bios/HD7770.Asus.2048.130410.rom'
        self.assertTrue(window.open_path(path))
        window.show()
        self.app.processEvents()
        page = window.curve_tabs.widget(0)
        self.assertFalse(page.findChildren(QPushButton))
        tables = page.findChildren(CurveTable)
        document = window.document

        def cell(key):
            return next((table, r, c) for table in tables
                        for (r, c), (binding, _) in table.targets.items() if binding.key == key)

        def edit(key, value):
            table, row, col = cell(key)
            table.setCurrentCell(row, col)
            QTest.keyClicks(table, value[0])
            QTest.keyClicks(self.app.focusWidget(), value[1:])
            QTest.keyClick(self.app.focusWidget(), Qt.Key_Return)
            self.app.processEvents()

        self.assertEqual(window.tabs.tabText(0), "Overclocking")
        self.assertEqual(tables[0].columnSpan(0, 1), 2)
        self.assertIn('Boot', tables[0].item(0, 1).text())
        self.assertIn('VCE Vid encoding', tables[0].item(0, 3).text())
        source = 'pp/clocks/0/EngineClock'
        dependency = 'pp/vddc_sclk_dependency/2/Clock'
        table, row, col = cell(dependency)
        edit(source, '1100')
        self.assertEqual(table.item(row, col).text(), '1100')
        self.assertEqual(table.item(row, col).background().color().name(), '#ffe066')
        self.assertEqual(table.item(row, col + 1).text(), '+7.84%')
        output = engine.import_document(document.data)
        before = document.values()
        with patch.object(QMessageBox, 'warning') as warning:
            edit(dependency, '1019')
            warning.assert_called_once()
        self.assertEqual(document.values(), before)
        self.assertEqual(table.item(row, col).text(), '1100')
        document.undo()
        self.assertEqual(table.item(row, col).text(), '1020')
        self.assertEqual(table.item(row, col).background().style(), Qt.NoBrush)
        self.assertEqual(engine.import_document(document.data), path.read_bytes())
        document.redo()
        self.assertEqual(engine.import_document(document.data), output)
        edit('pp/clocks/2/EngineClock', '410')
        self.assertEqual(document.by_key['pp/clocks/2/EngineClock'].value, 41000)
        self.assertEqual(document.by_key['pp/clocks/4/EngineClock'].value, 40000)
        document.undo()
        document.undo()
        window.close()
