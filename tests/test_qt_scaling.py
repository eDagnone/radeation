"""Pointer behavior and retained bounds for overlapping dual-axis curves."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from pathlib import Path
try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for curve scaling checks') from error
    raise
from radeation_qt.document import EditorDocument, CurveSeries, PlotTrace, PlotPoint, curves
from radeation_qt.widgets import CurveWidget, CurveValueModel

ROOT = Path(__file__).resolve().parents[1]


class ScalingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.doc = EditorDocument.load(ROOT / 'bios/RX580.Asus.8192.170328.rom')
        source = next(g for g in curves(self.doc) if 'Vddc Lookup' in g.title)
        self.voltage = source.traces[0].points[0].y
        memory = next(t for t in source.traces if t.label == 'Memory frequency')
        self.memory = memory.points[-1].y
        self.doc.set_values({self.voltage.key: 1500, self.memory.key: 200000})
        self.series = CurveSeries('Overlap', [], 'Index', 'Voltage', index_x=True, traces=[
            PlotTrace('Voltage', 'right', [PlotPoint(None, self.voltage, 11)], voltage=True),
            PlotTrace('Memory', 'left', [PlotPoint(None, self.memory, 11)], scale=100)])
        self.widget = CurveWidget(self.doc, self.series)
        self.widget.resize(900, 500)
        self.widget.show()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.widget.close()

    def point(self, ti):
        trace = self.series.traces[ti]
        return self.widget.screen_point(self.widget.trace_points(trace)[0], trace.axis).toPoint()

    def test_topmost_drag_separates_then_exposes_underlying_point(self) -> None:
        start = self.point(1)
        self.assertEqual(start, self.point(0))
        before_bounds = (self.widget.bounds('right'), self.widget.bounds('left'))
        model = CurveValueModel(self.doc, self.series)
        history = len(self.doc.undo_stack)
        QTest.mousePress(self.widget, Qt.LeftButton, pos=start)
        self.assertEqual(self.widget.selected, (1, 0))
        for _ in range(4):
            QTest.mouseMove(self.widget, start + QPoint(0, 25))
            self.widget.repaint()
            self.assertEqual(self.widget.bounds('left'), before_bounds[1])
        self.assertEqual(self.memory.value, 200000)
        QTest.mouseRelease(self.widget, Qt.LeftButton, pos=start + QPoint(0, 25))
        self.assertEqual(len(self.doc.undo_stack), history + 1)
        self.assertLess(self.memory.value, 200000)
        self.assertEqual(self.voltage.value, 1500)
        self.assertGreater(self.point(1).y(), start.y())
        self.assertEqual((self.widget.bounds('right'), self.widget.bounds('left')), before_bounds)
        row = model.bindings.index(self.memory)
        self.assertEqual(model.data(model.index(row, 1)), str(self.memory.value))
        QTest.mousePress(self.widget, Qt.LeftButton, pos=start)
        self.assertEqual(self.widget.selected, (0, 0))
        QTest.mouseMove(self.widget, start + QPoint(0, 25))
        memory = self.memory.value
        QTest.mouseRelease(self.widget, Qt.LeftButton, pos=start + QPoint(0, 25))
        self.assertLess(self.voltage.value, 1500)
        self.assertEqual(self.memory.value, memory)
        self.doc.undo()
        self.assertEqual(self.voltage.value, 1500)
        self.doc.undo()
        self.assertEqual(self.memory.value, 200000)

    def test_half_range_threshold_and_independent_axes(self) -> None:
        self.assertEqual(self.widget.bounds('right')[3], 1800)
        self.assertEqual(self.widget.bounds('left')[3], 2400)
        self.doc.set_values({self.voltage.key: 901})
        self.assertEqual(self.widget.bounds('right')[3], 1800)
        self.doc.set_values({self.voltage.key: 900})
        self.assertEqual(self.widget.bounds('right')[3], 1080)
        self.assertEqual(self.widget.bounds('left')[3], 2400)
        self.doc.set_values({self.voltage.key: 1080})
        self.assertEqual(self.widget.bounds('right')[3], 1080)
        self.doc.set_values({self.voltage.key: 1081})
        self.assertAlmostEqual(self.widget.bounds('right')[3], 1081 * 1.2)
        for _ in range(4):
            self.widget.repaint()
            self.assertAlmostEqual(self.widget.bounds('right')[3], 1081 * 1.2)

    def test_drag_beyond_edge_grows_only_on_release(self) -> None:
        start = self.point(1)
        target = QPoint(start.x(), round(self.widget.plot_rect().top()) - 30)
        before = self.widget.bounds('left')
        QTest.mousePress(self.widget, Qt.LeftButton, pos=start)
        for _ in range(4):
            QTest.mouseMove(self.widget, target)
            self.assertEqual(self.widget.bounds('left'), before)
            self.assertGreater(self.widget.preview[1], before[3])
        preview = self.widget.preview
        QTest.mouseRelease(self.widget, Qt.LeftButton, pos=target)
        self.assertEqual(self.memory.value, round(preview[1] * 100))
        self.assertGreater(self.widget.bounds('left')[3], before[3])
        self.assertEqual(self.widget.bounds('right')[3], 1800)

    def test_x_range_retains_scale_and_fan_duty_is_physical(self) -> None:
        fan = next(series for series in curves(self.doc) if series.fan)
        widget = CurveWidget(self.doc, fan)
        widget.resize(900, 500)
        widget.show()
        self.app.processEvents()
        original = widget.bounds()
        last_x = fan.points[-1][0]
        lower = max(x.value for x, _ in fan.points[:-1]) + 1
        self.doc.set_values({last_x.key: lower})
        self.assertEqual(widget.bounds()[1], original[1])
        r = widget.plot_rect()
        x, y = widget.value_point(r.topRight() + QPoint(30, -30))
        self.assertGreater(x, original[1])
        self.assertEqual(y, 100)
        self.assertEqual(widget.bounds()[3], 100)
        self.doc.undo()
        self.doc.set_values({last_x.key: round(original[1] * fan.x_scale) + 100})
        self.assertGreater(widget.bounds()[1], original[1])
        grown = widget.bounds()[1]
        self.doc.undo()
        self.assertEqual(widget.bounds()[1], grown)
        widget.close()


if __name__ == '__main__':
    unittest.main()
