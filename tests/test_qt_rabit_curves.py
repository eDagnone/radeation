"""Early ATI clocks in the real Qt editor."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for early ATI graph checks') from error
    raise

from radeation_qt.curve_table import CurveTable
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ('X1800XT.PowerColor.256.051123.rom', 'PowerPlay clock states',
     [[600, 625], [700, 750], [1250, 1350]], 'powerplay.0.sclk'),
    ('X550.RV370.256.050809.rom', 'Boot clocks', [[400], [250]], 'boot.sclk'),
    ('R9700.R300.021024.rom', 'Boot clocks', [[276.75], [270]], 'boot.sclk'),
)


class EarlyAtiTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_tables_edit_undo_and_save(self) -> None:
        for filename, title, expected, key in CASES:
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as folder:
                window = MainWindow()
                self.assertTrue(window.open_path(str(ROOT / 'bios' / filename)))
                window.show()
                self.app.processEvents()
                table = next(t for t in window.findChildren(CurveTable) if t.series.title == title)
                self.assertTrue(table.isVisible())
                self.assertEqual([[float(table.item(r, c).text()) for c in range(1, table.columnCount(), 2)]
                                  for r in range(1, table.rowCount())], expected)
                binding = window.document.by_key[key]
                before = binding.value
                table.item(1, 1).setText(str(before / 100 + 5))
                self.assertGreater(binding.value, before)
                changed = binding.value
                window.document.undo()
                self.assertEqual(binding.value, before)
                window.document.redo()
                output = Path(folder) / 'edited.rom'
                window.document.save(output, rom=True)
                reopened = EditorDocument.load(output)
                if key == 'boot.sclk':
                    expected_rom = window.document.data['bios']['clock_control']
                    reference = reopened.data['bios']['clock']
                    data = output.read_bytes()
                    feedback = data[expected_rom['ref_fb'] + 2]
                    refclock = int.from_bytes(data[reference + 14:reference + 16], 'little')
                    expected_clock = ((feedback * refclock // 4 + 25) // 50) * 50
                    self.assertEqual(reopened.by_key[key].value, expected_clock)
                    self.assertGreater(expected_clock, before)
                else:
                    self.assertEqual(reopened.by_key[key].value, changed)
                window.close()
                self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
