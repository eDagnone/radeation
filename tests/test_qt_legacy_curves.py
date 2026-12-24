"""Legacy ROM curves through the real Qt window, editing, and save path."""
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for legacy curve checks') from error
    raise

from radeation_qt.curve_table import CurveTable
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument


ROOT = Path(__file__).resolve().parents[1]
ROMS = ('HD3450.Asus.512.080905.rom', 'HD3450.Dell.256.081105.rom',
        'HD5870.Asus.1024.090914.rom', 'HD5870.Asus.2048.100218.rom',
        'HD6970.ATI.2048.101124.rom', 'HD6970.Powercolor.2048.110110.rom')


class LegacyCurvesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_table_edit_and_undo(self):
        window = MainWindow()
        self.assertTrue(window.open_path(next((ROOT / 'bios').glob('*5770*.rom'))))
        clocks, fan = window.curve_tabs.widget(0).findChildren(CurveTable)
        self.assertEqual(fan.item(1, 0).text(), 'Temperature (°C)')
        self.assertEqual(clocks.item(1, 1).text(), '850')
        self.assertFalse(clocks.item(1, 2).flags() & Qt.ItemIsEditable)
        window.show()
        self.app.processEvents()
        clocks.setCurrentCell(1, 1)
        QTest.keyClicks(clocks, '8')
        QTest.keyClicks(self.app.focusWidget(), '51')
        QTest.keyClick(self.app.focusWidget(), Qt.Key_Return)
        self.app.processEvents()
        self.assertEqual(clocks.item(1, 2).text(), '+0.12%')
        self.assertEqual(window.document.by_key['pp/clocks/0/EngineClock'].value, 85100)
        window.document.undo()
        self.assertEqual(clocks.item(1, 1).text(), '850')
        self.assertEqual(clocks.item(1, 2).text(), '0%')
        window.close()

    def test_all_legacy_roms_table_edit_save_reopen(self) -> None:
        for filename in ROMS:
            with self.subTest(rom=filename), tempfile.TemporaryDirectory() as folder:
                window = MainWindow()
                self.assertTrue(window.open_path(str(ROOT / 'bios' / filename)))
                window.show()
                self.app.processEvents()
                table = next(t for t in window.findChildren(CurveTable) if t.series.title == 'Core / memory clock records')
                self.assertTrue(table.isVisible())
                traces = table.series.table_rows()
                expected = ['Core frequency', 'Memory frequency', 'VDDC']
                if 'HD3450' not in filename:
                    expected.append('VDDCI')
                self.assertEqual([trace.label for trace in traces], expected)
                row = len(traces)
                col = next(c for r, c in table.targets if r == row)
                binding, scale = table.targets[row, col]
                before = binding.value
                table.item(row, col).setText(str(before + 1))
                self.assertGreater(binding.value, before)
                changed = binding.value
                window.document.undo()
                self.assertEqual(binding.value, before)
                window.document.redo()
                for suffix, rom in (('json', False), ('rom', True)):
                    path = Path(folder) / f'edited.{suffix}'
                    window.document.save(path, rom)
                    self.assertEqual(EditorDocument.load(path).by_key[binding.key].value, changed)
                window.close()
                self.app.processEvents()

    def test_project_gets_curves_without_becoming_dirty(self) -> None:
        for filename in ROMS:
            project = EditorDocument.load(ROOT / 'bios' / filename).project_bytes()
            document = EditorDocument.from_project(json.loads(project))
            self.assertIn('pp/clocks/0/EngineClock', document.by_key)
            self.assertFalse(document.dirty)
            if 'pp/header/0/FormatID' in document.by_key:
                self.assertFalse(document.by_key['pp/header/0/FormatID'].editable)


if __name__ == '__main__':
    unittest.main()
