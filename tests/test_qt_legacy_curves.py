"""Legacy ROM curves through the real Qt window, editing, and save path."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for legacy curve checks') from error
    raise

from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument
from radeation_qt.widgets import CurveWidget

ROOT = Path(__file__).resolve().parents[1]
ROMS = ('HD3450.Asus.512.080905.rom', 'HD3450.Dell.256.081105.rom',
        'HD5870.Asus.1024.090914.rom', 'HD5870.Asus.2048.100218.rom',
        'HD6970.ATI.2048.101124.rom', 'HD6970.Powercolor.2048.110110.rom')


class LegacyCurvesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_all_legacy_roms_draw_and_drag_save_reopen(self) -> None:
        for filename in ROMS:
            with self.subTest(rom=filename), tempfile.TemporaryDirectory() as folder:
                window = MainWindow()
                self.assertTrue(window.open_path(str(ROOT / 'bios' / filename)))
                index = next(i for i in range(window.curve_tabs.count())
                             if window.curve_tabs.tabText(i) == 'Core / memory clock records')
                window.curve_tabs.setCurrentIndex(index)
                window.show()
                self.app.processEvents()
                widget = window.curve_tabs.widget(index).findChild(CurveWidget)
                self.assertTrue(widget.isVisible())
                self.assertFalse(widget.grab().isNull())
                traces = widget.series.plot_traces()
                expected = ['Core frequency', 'Memory frequency', 'VDDC']
                if 'HD3450' not in filename:
                    expected.append('VDDCI')
                self.assertEqual([trace.label for trace in traces], expected)
                self.assertTrue(widget.series.index_x)
                for trace in traces:
                    self.assertTrue(any(point is not None for point in widget.trace_points(trace)))
                trace = traces[-1]
                point = next(i for i, value in enumerate(widget.trace_points(trace)) if value is not None)
                binding = trace.points[point].binding(window.document)
                before = binding.value
                start = widget.screen_point(widget.trace_points(trace)[point], trace.axis).toPoint()
                QTest.mousePress(widget, Qt.LeftButton, pos=start)
                QTest.mouseMove(widget, start + QPoint(0, -12))
                QTest.mouseRelease(widget, Qt.LeftButton, pos=start + QPoint(0, -12))
                self.assertGreater(binding.value, before, widget.last_error)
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

    def test_existing_json_gets_curves_without_becoming_dirty(self) -> None:
        for filename in ROMS:
            document = EditorDocument.load(ROOT / 'bios/json' / filename.replace('.rom', '.json'))
            self.assertIn('pp/clocks/0/EngineClock', document.by_key)
            self.assertFalse(document.dirty)
            if 'pp/header/0/FormatID' in document.by_key:
                self.assertFalse(document.by_key['pp/header/0/FormatID'].editable)


if __name__ == '__main__':
    unittest.main()
