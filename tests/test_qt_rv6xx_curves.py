"""Exercise the new legacy BIOSes through the Qt window and ROM save path."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for Qt checks') from error
    raise

from radeation_cli import engine
from tests.qt_edit_assertions import automatic_edit_offsets
from radeation_cli.binary import Image
from radeation_qt.app import MainWindow
from radeation_qt.clock_context import clock_record_labels
from radeation_qt.document import EditorDocument
from radeation_qt.widgets import CurveWidget

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ('HD2600XT.RV630_sapphire_agp.rom', 7, (800, 700, 1200)),
    ('HD3850.RV670msi_V112.rom', 10, (669, 829, 1214)),
    ('HD3850.RV670sapphire.bin', 10, (723, 900, 1214)),
    ('HD3870X2.R680sapphire.rom', 10, (825, 901, 1304)),
    ('HD3870.RV670_sapphire.rom', 10, (810, 1200, 1300)),
)


class RV6xxCurvesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_open_plot_drag_undo_save_reopen(self) -> None:
        for filename, count, boot in CASES:
            with self.subTest(rom=filename), tempfile.TemporaryDirectory() as folder:
                source = ROOT / 'bios' / filename
                original = source.read_bytes()
                window = MainWindow()
                self.addCleanup(window.deleteLater)
                with patch.object(QMessageBox, 'critical') as error:
                    self.assertTrue(window.open_path(str(source)), error.call_args)
                window.show()
                self.app.processEvents()
                graph = window.curve_tabs.widget(0).findChild(CurveWidget)
                self.assertTrue(graph.isVisible())
                self.assertFalse(graph.grab().isNull())
                traces = graph.series.plot_traces()
                self.assertEqual([t.label for t in traces], ['Core frequency', 'Memory frequency', 'VDDC'])
                for trace, value in zip(traces, boot):
                    points = graph.trace_points(trace)
                    self.assertEqual(len(points), count)
                    self.assertEqual(points[0], (0, value))
                    self.assertEqual([p[0] for p in points], list(range(count)))
                document = window.document
                self.assertIn('Boot', clock_record_labels(document)[0])
                self.assertGreater(len(document.data['fields']), 800)
                self.assertEqual(engine.import_document(document.data), original)
                before = document.values()
                key = 'pp/clocks/0/VDDC'
                trace = traces[-1]
                start = graph.screen_point(graph.trace_points(trace)[0], trace.axis).toPoint()
                QTest.mousePress(graph, Qt.LeftButton, pos=start)
                QTest.mouseMove(graph, start - QPoint(0, 20))
                QTest.mouseRelease(graph, Qt.LeftButton, pos=start - QPoint(0, 20))
                changed = document.by_key[key].value
                self.assertGreater(changed, before[key], graph.last_error)
                self.assertEqual({b.key for b in document.bindings if b.editable and not b.automatically_changed and b.value != before[b.key]}, {key})
                document.undo()
                self.assertEqual(engine.import_document(document.data), original)
                document.redo()
                output = engine.import_document(document.data)
                offset = Image(original).table('data', 15)['offset'] + document.by_key[key].entry['offset']
                self.assertEqual(len(output), len(original))
                self.assertFalse({i for i, (a, b) in enumerate(zip(original, output)) if a != b} - ({0x21, offset, offset + 1} | automatic_edit_offsets(document, original)))
                for suffix, rom in (('json', False), ('rom', True)):
                    path = Path(folder) / f'edited.{suffix}'
                    document.save(path, rom=rom)
                    reopened = EditorDocument.load(path)
                    self.assertEqual(reopened.by_key[key].value, changed)
                    self.assertEqual(engine.import_document(reopened.data), output)
                window.close()
                self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
