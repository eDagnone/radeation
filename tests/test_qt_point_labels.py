"""Rendered point values and legend ordering."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPainter, QPixmap
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for point label checks') from error
    raise

from radeation_qt.document import CurveSeries, FieldBinding, PlotPoint, PlotTrace
from radeation_qt.widgets import CurveWidget


class PointLabelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def binding(self, value):
        return FieldBinding(str(value), {'value': value}, 'Value', 'Test', 'PowerPlay', True, value)

    def render(self, widget) -> tuple:
        texts, points = [], []

        class RecordingPainter(QPainter):
            def drawText(self, *args):
                if isinstance(args[0], QPointF):
                    texts.append((args[0], args[-1], self.pen().color().name()))
                return super().drawText(*args)

            def drawEllipse(self, *args):
                points.append((args[0], self.pen().color().name()))
                return super().drawEllipse(*args)

        widget.resize(1000, 650)
        with patch('radeation_qt.widgets.QPainter', RecordingPainter):
            widget.render(QPixmap(widget.size()))
        return texts, points

    def test_all_points_show_converted_values_with_minimal_decimals(self) -> None:
        trace = PlotTrace('Clock', 'left', [PlotPoint(None, self.binding(value), i)
                                          for i, value in enumerate((30000, 30010, 30012, 30012.6, 0))], 100)
        widget = CurveWidget(SimpleNamespace(listeners=[]), CurveSeries('Clock', [], 'Index', '', index_x=True, traces=[trace]))
        texts, points = self.render(widget)
        self.assertEqual([text for _, text, _ in texts], ['Clock (left)', '300', '300.1', '300.12', '300.13', '0'])
        self.assertEqual(len(points), 5)
        for (position, _, _), (center, _) in zip(texts[1:], points):
            self.assertEqual(position, center + QPointF(8, -8))

    def test_legend_left_first_preserves_colors_and_painter_order(self) -> None:
        traces = [PlotTrace(label, axis, [PlotPoint(None, self.binding(value), i)])
                  for i, (label, axis, value) in enumerate((('VDDC', 'right', 900), ('MCLK', 'left', 1000),
                                                          ('MVDD', 'right', 1500), ('SCLK', 'left', 1100)))]
        widget = CurveWidget(SimpleNamespace(listeners=[]), CurveSeries('Mixed', [], 'Index', '', index_x=True, traces=traces))
        texts, points = self.render(widget)
        self.assertEqual([(text, color) for _, text, color in texts[:4]],
                         [('MCLK (left)', widget.colors[1]), ('SCLK (left)', widget.colors[3]),
                          ('VDDC (right)', widget.colors[0]), ('MVDD (right)', widget.colors[2])])
        self.assertEqual([color for _, color in points], list(widget.colors[:4]))
        self.assertEqual([text for _, text, _ in texts[4:]], ['900', '1000', '1500', '1100'])

    def test_voltage_gaps_have_no_labels_and_drag_preview_updates(self) -> None:
        voltage = PlotTrace('Voltage', 'right', [PlotPoint(None, self.binding(value), i)
                                               for i, value in enumerate((950, 0xff01))], voltage=True)
        widget = CurveWidget(SimpleNamespace(listeners=[]), CurveSeries('Voltage', [], 'Index', '', index_x=True, traces=[voltage]))
        texts, points = self.render(widget)
        self.assertEqual([text for _, text, _ in texts], ['Voltage (right)', '950'])
        self.assertEqual(len(points), 1)
        widget.selected, widget.preview = (0, 0), (0, 975.125)
        texts, points = self.render(widget)
        self.assertEqual([text for _, text, _ in texts], ['Voltage (right)', '975.12'])
        self.assertEqual(texts[-1][0], widget.screen_point(widget.preview, 'right') + QPointF(8, -8))

    def test_fan_duty_uses_percentage_conversion(self) -> None:
        widget = CurveWidget(SimpleNamespace(listeners=[]), CurveSeries('Fan', [(self.binding(4500), self.binding(2375))],
                                                                      'Temperature (°C)', '', 100, 100, fan=True))
        texts, points = self.render(widget)
        self.assertEqual([text for _, text, _ in texts], ['Fan duty (left)', '23.75'])
        self.assertEqual(len(points), 1)


if __name__ == '__main__':
    unittest.main()
