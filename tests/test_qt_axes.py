"""Axis presentation and application-wide selection contrast."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest
try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for axis checks') from error
    raise
from radeation_qt.app import configure_theme
from radeation_qt.document import CurveSeries, EditorDocument, PlotPoint, PlotTrace, curves
from radeation_qt.widgets import CurveWidget, CurveValueModel, FieldModel, HIGHLIGHT, HIGHLIGHT_TEXT

ROOT = Path(__file__).resolve().parents[1]


class AxisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.doc = EditorDocument.load(ROOT / 'bios/RX580.Asus.8192.170328.rom')

    def test_drawable_axes_with_frequency_only_real_pp6(self) -> None:
        doc = EditorDocument.load(ROOT / 'bios/R9290X.Asus.4096.140805.rom')
        graph = next(g for g in curves(doc) if g.title == 'Core / memory clock records')
        widget = CurveWidget(doc, graph)
        self.assertEqual(widget.axis_labels(), {'left': 'Frequency (MHz)'})
        self.assertEqual(graph.x_label, 'Clock record index')
        self.assertTrue(all(t.axis == 'left' for t in graph.traces))

    def test_virtual_voltage_empty_and_fan_axes(self) -> None:
        graph = next(g for g in curves(self.doc) if 'Vddc Lookup' in g.title)
        voltage = graph.traces[0]
        physical = next(p for p in voltage.points if p.y.value < 0xff00)
        virtual = next(p for p in voltage.points if p.y.value >= 0xff00)
        graph = CurveSeries('Voltage', [], 'Index', 'Ignored stale caption', index_x=True,
                            traces=[PlotTrace('VDDC', 'right', [virtual], voltage=True)])
        widget = CurveWidget(self.doc, graph)
        self.assertEqual(widget.axis_labels(), {})
        self.assertEqual(widget.x_ticks(), [])
        graph.traces[0].points.append(physical)
        self.assertEqual(widget.axis_labels(), {'right': 'Voltage (mV)'})
        graph.traces[0].points.clear()
        self.assertEqual(widget.axis_labels(), {})
        self.assertEqual(widget.x_ticks(), [])
        fan = next(g for g in curves(self.doc) if g.fan)
        self.assertEqual(CurveWidget(self.doc, fan).axis_labels(), {'left': 'Fan duty (%)'})
        self.assertEqual(fan.x_label, 'Temperature (°C)')

    def test_integer_tick_positions_and_adaptive_spacing(self) -> None:
        binding = next(b for b in self.doc.bindings if b.name == 'Mclk')
        graph = CurveSeries('Index', [], 'Dependency record index', '', index_x=True,
                            traces=[PlotTrace('Clock', 'left', [PlotPoint(None, binding, 3)], 100)])
        widget = CurveWidget(self.doc, graph)
        self.assertEqual(widget.x_ticks(), [(i, str(i)) for i in range(4)])
        graph.traces[0].points[0].index = 100
        ticks = widget.x_ticks()
        self.assertLessEqual(len(ticks), 7)
        self.assertTrue(all(isinstance(value, int) and label == str(value) for value, label in ticks))
        self.assertGreater(ticks[1][0], 1)
        graph.index_x = False
        graph.traces[0].points[0].x = binding
        self.assertTrue(any('.' in label for _, label in widget.x_ticks()))

    def test_shared_dark_green_changed_values_and_selection(self) -> None:
        configure_theme(self.app)
        for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
            self.assertEqual(self.app.palette().color(group, QPalette.Highlight), QColor(HIGHLIGHT))
            self.assertEqual(self.app.palette().color(group, QPalette.HighlightedText), QColor(HIGHLIGHT_TEXT))
        graph = next(g for g in curves(self.doc) if g.fan)
        binding = graph.points[0][1]
        models = [FieldModel(self.doc, [binding]), CurveValueModel(self.doc, graph)]
        try:
            self.doc.set_values({binding.key: binding.value + 1})
            for model in models:
                index = model.index(model.bindings.index(binding), 0)
                self.assertEqual(model.data(index, Qt.BackgroundRole), QColor(HIGHLIGHT))
                self.assertEqual(model.data(index, Qt.ForegroundRole), QColor(HIGHLIGHT_TEXT))
            self.assertLess(QColor(HIGHLIGHT).lightness(), 100)
            self.assertGreater(QColor(HIGHLIGHT_TEXT).lightness(), 200)
        finally:
            self.doc.undo()


if __name__ == '__main__':
    unittest.main()
