"""Real Qt fan editing uses decoded units and preserves old documents."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from PySide6.QtWidgets import QApplication, QMessageBox
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for early fan checks') from error
    raise

from radeation_qt.curve_table import CurveTable
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument, fan_curve_falls

ROOT = Path(__file__).resolve().parents[1]


class EarlyFanQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_lm63_table_units_edit_undo_save_and_reopen(self) -> None:
        window = MainWindow()
        try:
            self.assertTrue(window.open_path(str(ROOT / 'bios/X1800XT.PowerColor.256.051123.rom')))
            window.show()
            self.app.processEvents()
            table = next(t for t in window.findChildren(CurveTable) if t.series.title == 'Fan temperature / PWM')
            self.assertTrue(table.isVisible())
            points = [(int(table.item(1, c).text()), int(table.item(2, c).text()))
                      for c in range(1, table.columnCount(), 2)]
            self.assertEqual(points, [(0, 23), (55, 27), (65, 32), (75, 36),
                                      (80, 45), (91, 59), (95, 68), (98, 100)])
            doc = window.document
            self.assertFalse(doc.by_key['features.fan.0.temperature'].editable)
            for key, value in (('features.fan.2.duty', 50), ('features.fan.hysteresis', 5)):
                binding = doc.by_key[key]
                if key.endswith('duty'):
                    table.item(2, 5).setText(str(value))
                else:
                    doc.set_values({key: value})
                doc.undo()
                self.assertNotEqual(binding.value, value)
                doc.redo()
                self.assertEqual(binding.value, value)
            table.item(1, 7).setText('76')
            temperature = doc.by_key['features.fan.3.temperature'].value
            self.assertGreater(temperature, 75)
            doc.undo()
            self.assertEqual(doc.by_key['features.fan.3.temperature'].value, 75)
            doc.redo()
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'fan.rom'
                doc.save(path, rom=True)
                reopened = EditorDocument.load(path)
                self.assertEqual(reopened.by_key['features.fan.2.duty'].value, 50)
                self.assertEqual(reopened.by_key['features.fan.hysteresis'].value, 5)
                self.assertEqual(reopened.by_key['features.fan.3.temperature'].value, temperature)
                self.assertEqual(reopened.by_key['features.fan.0.temperature'].value, 0)
        finally:
            window.close()

    def test_cards_without_decoded_clocks_show_the_fan_curve(self) -> None:
        window = MainWindow()
        self.assertTrue(window.open_path(ROOT / 'bios/ATI Radeon X1950 GT__sapphire_X1950GT.VBI'))
        clocks, table = window.findChildren(CurveTable)
        self.assertEqual((clocks.series.title, table.series.title), ('Boot clocks', 'Fan temperature / PWM'))
        table.item(2, 7).setText('80')
        self.assertEqual(window.document.by_key['features.fan.3.duty'].value, 80)
        # Point 4 is now slower than point 3.
        with patch('radeation_qt.app.QMessageBox.warning', return_value=QMessageBox.Cancel) as warning, \
                patch('radeation_qt.app.QFileDialog.getSaveFileName', return_value=('', '')) as choose:
            window.save(rom=True)
            self.assertEqual((warning.call_count, choose.call_count), (1, 0))
            window.document.undo()
            window.save(rom=True)
            self.assertEqual((warning.call_count, choose.call_count), (1, 1))

    def test_a_curve_that_falls_in_the_source_does_not_warn(self) -> None:
        document = EditorDocument.load(ROOT / 'bios/ATI Radeon X700__Sapphire_X700_398-500mhz_256mb.VBI')
        document.set_values({'features.fan.6.duty': 80})
        self.assertFalse(fan_curve_falls(document))
        document.set_values({'features.fan.7.temperature': 1})
        self.assertTrue(fan_curve_falls(document))


if __name__ == '__main__':
    unittest.main()
