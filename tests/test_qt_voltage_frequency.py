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
        raise unittest.SkipTest('Install requirements-qt.txt for voltage curve checks') from error
    raise

from radeation_qt.document import CurveSeries, EditorDocument, PlotPoint, PlotTrace, curves
from radeation_qt.widgets import CurveValueModel, CurveWidget

ROOT = Path(__file__).resolve().parents[1]
ROMS = [('RX480.MSI.8192.161128_1.rom', 800), ('RX580.Asus.8192.170328.rom', 750)]


class VoltageFrequencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def load(self, filename) -> tuple:
        doc = EditorDocument.load(ROOT / 'bios' / filename)
        graph = next(graph for graph in curves(doc) if graph.voltage_x)
        widget = CurveWidget(doc, graph)
        widget.resize(900, 550)
        widget.show()
        self.addCleanup(widget.close)
        self.app.processEvents()
        return doc, graph, widget

    def test_literal_initial_point_and_every_unresolved_state(self) -> None:
        for filename, voltage in ROMS:
            with self.subTest(rom=filename):
                doc, graph, widget = self.load(filename)
                self.assertEqual(widget.points(), [(voltage, 300)] + [None] * 7)
                self.assertEqual(graph.x_label, 'VDDC stored/base voltage (mV)')
                self.assertLess(widget.bounds()[1], 2000)
                self.assertFalse(doc.dirty)
                sidebar = graph.sidebar_bindings(doc)
                self.assertEqual([binding.key for binding in sidebar[:8]],
                                 [f'pp/vddc_lookup/{index}/Vdd' for index in range(8)])
                self.assertFalse(any(binding.key.startswith('pp/mclk_dependency/') for binding in sidebar))
                self.assertNotIn('pp/vddc_lookup/8/Vdd', [binding.key for binding in sidebar])
                self.assertIn('target GPU', widget.unresolved_label.text())
                for state in range(1, 8):
                    self.assertIn(f'State {state}, lookup {state}: 0x{0xff01 + state:04x}',
                                  widget.unresolved_label.text())
                self.assertLessEqual(widget.unresolved_label.geometry().bottom(), widget.plot_rect().top())

    def test_sidebar_literal_drag_atomic_undo_redo_and_rom_reopen(self) -> None:
        for filename, _ in ROMS:
            with self.subTest(rom=filename):
                doc, graph, widget = self.load(filename)
                model = CurveValueModel(doc, graph)
                point = graph.traces[0].points[1]
                voltage = point.x_binding(doc)
                model_index = model.index(model.bindings.index(voltage), 1)
                test_only_voltage_mV = 975
                self.assertTrue(model.setData(model_index, str(test_only_voltage_mV)))
                self.assertEqual(widget.points()[1], (test_only_voltage_mV, point.y.value / 100))
                self.assertNotIn('State 1,', widget.unresolved_label.text())
                self.assertIn('State 2,', widget.unresolved_label.text())
                before = doc.values()
                history = len(doc.undo_stack)
                start = widget.screen_point(widget.points()[1]).toPoint()
                destination = start + QPoint(28, -20)
                QTest.mousePress(widget, Qt.LeftButton, pos=start)
                QTest.mouseMove(widget, destination)
                self.assertEqual(doc.values(), before)
                QTest.mouseRelease(widget, Qt.LeftButton, pos=destination)
                self.assertEqual(widget.last_error, '')
                self.assertGreater(voltage.value, test_only_voltage_mV)
                self.assertGreater(point.y.value, before[point.y.key])
                self.assertEqual(len(doc.undo_stack), history + 1)
                self.assertEqual(model.data(model_index), str(voltage.value))
                for binding in doc.bindings:
                    if binding.name in ('VddInd', 'VddcOffset', 'VddgfxOffset', 'SclkOffset'):
                        self.assertEqual(binding.value, before[binding.key])
                after = doc.values()
                doc.undo()
                self.assertEqual(doc.values(), before)
                doc.redo()
                self.assertEqual(doc.values(), after)
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / 'edited.rom'
                    doc.save(path, True)
                    reopened = EditorDocument.load(path)
                    self.assertEqual(reopened.by_key[voltage.key].value, voltage.value)
                    self.assertEqual(reopened.by_key[point.y.key].value, point.y.value)
                    self.assertEqual(reopened.by_key[point.x_reference.key].value, point.x_reference.value)
                doc.undo()
                doc.undo()
                self.assertIsNone(widget.points()[1])
                self.assertIn('State 1, lookup 1: 0xff02', widget.unresolved_label.text())

    def test_all_virtual_and_missing_references_remain_visible_as_gaps(self) -> None:
        for filename, _ in ROMS:
            with self.subTest(rom=filename):
                doc, graph, widget = self.load(filename)
                voltage = graph.traces[0].points[0].x_binding(doc)
                doc.set_values({voltage.key: 0xff01})
                self.assertEqual(widget.points(), [None] * 8)
                self.assertEqual(widget.bounds()[1], 1)
                self.assertIn('State 0, lookup 0: 0xff01', widget.unresolved_label.text())
                widget.grab()
                doc.undo()
                point = graph.traces[0].points[0]
                point.lookup_section = 'absent_lookup'
                widget.refresh_layout()
                self.assertIsNone(widget.points()[0])
                self.assertIn('State 0, lookup 0: missing entry', widget.unresolved_label.text())

    def test_live_lookup_resolution_shared_consumers_and_protected_core_reference(self) -> None:
        doc, graph, widget = self.load(ROMS[1][0])
        core_reference = graph.traces[0].points[0].x_reference
        self.assertFalse(core_reference.editable)
        with self.assertRaises(ValueError):
            doc.set_values({core_reference.key: 8})
        memory = doc.by_key['pp/mclk_dependency/1/Mclk']
        reference = doc.by_key['pp/mclk_dependency/1/VddcInd']
        point = PlotPoint(None, memory, 0, lookup_section='vddc_lookup', x_reference=reference)
        dynamic = CurveSeries('Binding check', [], 'mV', 'MHz', voltage_x=True,
                              traces=[PlotTrace('Memory', 'left', [point], 100)])
        memory_widget = CurveWidget(doc, dynamic)
        self.addCleanup(memory_widget.close)
        doc.set_values({reference.key: 0})
        self.assertEqual(memory_widget.points()[0][0], 750)
        doc.set_values({reference.key: 8})
        self.assertEqual(memory_widget.points()[0][0], 800)
        doc.undo()
        self.assertEqual(memory_widget.points()[0][0], 750)
        doc.set_values({'pp/vddc_lookup/0/Vdd': 825})
        self.assertEqual(memory_widget.points()[0][0], 825)
        self.assertEqual(widget.points()[0][0], 825)


if __name__ == '__main__':
    unittest.main()
