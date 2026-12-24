"""Behavior checks for binding-backed, linked Qt curves."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for linked curve checks') from error
    raise
from radeation_qt.document import EditorDocument, curves
from radeation_qt.widgets import CurveWidget, CurveValueModel
from radeation_qt.app import MainWindow

ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/RX580.Asus.8192.170328.rom'


class LinkedCurvesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.doc = EditorDocument.load(ROM)
        self.graph = next(g for g in curves(self.doc) if 'Vddc Lookup' in g.title)

    def test_actual_lookup_join_and_virtual_voltage_gap(self) -> None:
        widget = CurveWidget(self.doc, self.graph)
        voltage = self.graph.traces[0]
        core = next(t for t in self.graph.traces if t.label == 'Core frequency')
        memory = next(t for t in self.graph.traces if t.label == 'Memory frequency')
        self.assertEqual(voltage.axis, 'right')
        self.assertEqual(memory.axis, 'left')
        self.assertEqual(core.axis, 'left')
        point = memory.points[0]
        reference = point.index_reference
        before = widget.trace_points(memory)[0]
        target_index = (reference.value + 1) % len(voltage.points)
        self.doc.set_values({reference.key: target_index})
        self.assertEqual(widget.trace_points(memory)[0][0], target_index)
        self.doc.undo()
        self.assertEqual(widget.trace_points(memory)[0], before)
        virtual_index = next(i for i,p in enumerate(voltage.points) if p.y.value >= 0xff00)
        binding = voltage.points[virtual_index].y
        self.assertIsNone(widget.trace_points(voltage)[virtual_index])
        model = CurveValueModel(self.doc, self.graph)
        row = model.bindings.index(binding)
        self.assertIn('VIRTUAL ID', model.data(model.index(row, 0)))
        self.assertTrue(model.setData(model.index(row, 1), '975'))
        self.assertEqual(widget.trace_points(voltage)[virtual_index][1], 975)
        self.doc.undo()
        self.assertIsNone(widget.trace_points(voltage)[virtual_index])

    def test_real_drag_both_axes_sidebar_undo_and_persistence(self) -> None:
        voltage = self.graph.traces[0]
        for p in voltage.points:
            if p.y.value >= 0xff00:
                self.doc.set_values({p.y.key: 975 + p.index})
        widget = CurveWidget(self.doc, self.graph)
        widget.resize(900, 500)
        widget.show()
        self.app.processEvents()
        model = CurveValueModel(self.doc, self.graph)
        targets = [voltage, next(t for t in self.graph.traces if t.label == 'Memory frequency')]
        for trace in targets:
            pi = next(i for i, value in enumerate(widget.trace_points(trace))
                      if value is not None and all(
                          (widget.screen_point(value, trace.axis) - widget.screen_point(other, later.axis)).manhattanLength() >= 18
                          for later in self.graph.traces[self.graph.traces.index(trace) + 1:]
                          for other in widget.trace_points(later) if other is not None))
            b = trace.points[pi].binding(self.doc)
            before = b.value
            start = widget.screen_point(widget.trace_points(trace)[pi], trace.axis).toPoint()
            QTest.mousePress(widget, Qt.LeftButton, pos=start)
            QTest.mouseMove(widget, start + QPoint(0, -12))
            self.assertEqual(b.value, before)
            QTest.mouseRelease(widget, Qt.LeftButton, pos=start + QPoint(0, -12))
            self.assertGreater(b.value, before, widget.last_error)
            row = model.bindings.index(b)
            self.assertEqual(model.data(model.index(row, 1)), str(b.value))
            self.doc.undo()
            self.assertEqual(b.value, before)
        memory = targets[1].points[0].y
        row = model.bindings.index(memory)
        self.assertTrue(model.setData(model.index(row, 1), str(memory.value + 100)))
        with tempfile.TemporaryDirectory() as folder:
            for suffix, rom in (('json', False), ('rom', True)):
                path = Path(folder) / ('edited.' + suffix)
                self.doc.save(path, rom)
                self.assertEqual(EditorDocument.load(path).by_key[memory.key].value, memory.value)
        widget.close()

    def test_curves_first_and_real_sidebar(self) -> None:
        window = MainWindow()
        self.assertTrue(window.open_path(str(ROM)))
        self.assertEqual(window.tabs.tabText(0), 'Curves')
        self.assertEqual(window.tabs.currentIndex(), 0)
        window.show()
        self.app.processEvents()
        self.assertTrue(window.curve_tabs.widget(0).findChildren(CurveWidget))
        window.document.undo_stack.clear()
        window.document.saved_values = window.document.values()
        window.close()

    def test_tonga_rail_selection_rebuilds_and_undoes(self) -> None:
        window = MainWindow()
        self.assertTrue(window.open_path(str(ROOT / 'bios/R9380X.Asus.4096.151105.rom')))
        def core_graph():
            return next(widget for widget in window.tabs.widget(0).findChildren(CurveWidget) if widget.series.index_x and any(t.label == 'Core frequency' for t in widget.series.plot_traces()))
        self.assertIn('Vddgfx', core_graph().series.title)
        caps = window.document.by_key['pp/header/0/PlatformCaps']
        window.document.set_values({caps.key: caps.value & ~1})
        self.assertIn('Vddc', core_graph().series.title)
        self.assertTrue(any(t.label == 'Memory frequency' for t in core_graph().series.traces))
        window.document.undo()
        self.assertIn('Vddgfx', core_graph().series.title)
        window.close()

    def test_independent_pp6_tables_only_overlay_verified_alignment(self) -> None:
        samples = ('HD7770.Asus.2048.130410.rom', 'HD7870.Sapphire.2048.original.rom',
                   'HD7970.XFX.3072.120715.rom', 'R7260X.Asus.2048.140611.rom',
                   'R9280X.Sapphire.3072.140727.rom', 'R9290X.Asus.4096.140805.rom')
        for sample in samples:
            doc = EditorDocument.load(ROOT / 'bios' / sample)
            graphs = curves(doc)
            dependencies = [g for g in graphs if any(p.y and p.y.key.startswith(
                ('pp/vddc_sclk_dependency/', 'pp/vddc_mclk_dependency/'))
                for t in g.traces or [] for p in t.points)]
            self.assertTrue(dependencies, sample)
            for graph in dependencies:
                sources = {p.y.key.split('/')[1] for t in graph.traces for p in t.points if p.y}
                if len(sources) > 1:
                    self.assertEqual(sources, {'vddc_sclk_dependency', 'vddc_mclk_dependency'})
                    voltages = [t for t in graph.traces if t.voltage]
                    self.assertEqual(len(voltages), 2)
                    self.assertEqual([p.y.value for p in voltages[0].points],
                                     [p.y.value for p in voltages[1].points])
                    self.assertTrue(voltages[0].points)
                else:
                    self.assertEqual(len(sources), 1)
                self.assertEqual({t.axis for t in graph.traces}, {'left', 'right'})


if __name__ == '__main__':
    unittest.main()
