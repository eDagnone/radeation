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
        raise unittest.SkipTest('Install requirements-qt.txt for dependency graph checks') from error
    raise

from radeation_cli import engine
from tests.qt_edit_assertions import automatic_edit_offsets
from radeation_cli.binary import Image
from radeation_qt.document import EditorDocument, curves
from radeation_qt.widgets import CurveWidget, CurveValueModel

ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/R7260X.Asus.2048.140611.rom'


def vddc_graphs(document) -> list:
    return [series for series in curves(document)
            if any(point.y and point.y.key.startswith(('pp/vddc_sclk_dependency/', 'pp/vddc_mclk_dependency/'))
                   for trace in series.traces or [] for point in trace.points)]


class AlignedDependencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_r7260x_combines_matching_rail_and_voltage_sequence(self) -> None:
        document = EditorDocument.load(ROM)
        self.assertEqual(engine.import_document(document.data), ROM.read_bytes())
        graphs = vddc_graphs(document)
        self.assertEqual(len(graphs), 1)
        series = graphs[0]
        self.assertIn('Independent', series.x_label)
        self.assertEqual({t.label for t in series.traces}, {
            'Core frequency', 'Memory frequency', 'Core VDDC stored voltage', 'Memory VDDC stored voltage'})
        graph = CurveWidget(document, series)
        self.addCleanup(graph.close)
        for trace in series.traces:
            self.assertEqual(len(trace.points), 8)
            if trace.voltage:
                self.assertEqual([p.y.value for p in trace.points], list(range(0xff01, 0xff09)))
                self.assertFalse(any(graph.trace_points(trace)))
        clock_series = curves(document)[0]
        self.assertFalse(any(t.voltage for t in clock_series.traces))
        self.assertIn('stores no voltages', clock_series.note)
        sidebar = {b.key for b in series.sidebar_bindings(document)}
        for section in ('vddc_sclk_dependency', 'vddc_mclk_dependency'):
            self.assertTrue({f'pp/{section}/{i}/Voltage' for i in range(8)} <= sidebar)

    def test_mismatched_sequences_do_not_merge(self) -> None:
        for change in ('value', 'order', 'length', 'rail'):
            with self.subTest(change=change):
                document = EditorDocument.load(ROM)
                if change == 'value':
                    document.set_values({'pp/vddc_mclk_dependency/0/Voltage': 0xff09})
                elif change == 'order':
                    document.set_values({'pp/vddc_mclk_dependency/0/Voltage': 0xff02,
                                         'pp/vddc_mclk_dependency/1/Voltage': 0xff01})
                elif change == 'length':
                    # Model a shorter decoded table without changing ROM structure.
                    document.bindings = [b for b in document.bindings
                                         if not b.key.startswith('pp/vddc_mclk_dependency/7/')]
                    document.by_key = {b.key: b for b in document.bindings}
                else:
                    for binding in document.bindings:
                        if binding.key.startswith('pp/vddc_mclk_dependency/'):
                            binding.key = binding.key.replace('vddc_mclk_dependency', 'mvdd_mclk_dependency')
                    document.by_key = {b.key: b for b in document.bindings}
                graphs = curves(document)
                core = next(g for g in graphs if any(t.label == 'Core VDDC stored voltage' for t in g.traces or []))
                self.assertFalse(any(t.label == 'Memory frequency' for t in core.traces))
                if change != 'rail':
                    self.assertEqual(len(vddc_graphs(document)), 2)

    def test_hd7770_combines_matching_vddc_but_keeps_vddci_separate(self) -> None:
        document = EditorDocument.load(ROOT / 'bios/HD7770.Asus.2048.130410.rom')
        self.assertEqual(len(vddc_graphs(document)), 1)
        self.assertTrue(any(g.title == 'Vddci Mclk Dependency' for g in curves(document)))
        self.assertTrue(curves(document)[0].clock_record_axis)

    def test_drag_preserves_other_table_and_roundtrips(self) -> None:
        for label, section in (('Core frequency', 'vddc_sclk_dependency'),
                               ('Memory frequency', 'vddc_mclk_dependency')):
            with self.subTest(trace=label), tempfile.TemporaryDirectory() as folder:
                document = EditorDocument.load(ROM)
                before = document.values()
                graph = CurveWidget(document, vddc_graphs(document)[0])
                self.addCleanup(graph.close)
                graph.resize(1200, 800)
                graph.show()
                self.app.processEvents()
                trace = next(t for t in graph.series.traces if t.label == label)
                start = graph.screen_point(graph.trace_points(trace)[3], trace.axis).toPoint()
                QTest.mousePress(graph, Qt.LeftButton, pos=start)
                QTest.mouseMove(graph, start - QPoint(0, 25))
                self.assertEqual(document.values(), before)
                QTest.mouseRelease(graph, Qt.LeftButton, pos=start - QPoint(0, 25))
                key = f'pp/{section}/3/Clock'
                self.assertGreater(document.by_key[key].value, before[key], graph.last_error)
                self.assertEqual({b.key for b in document.bindings if b.editable and not b.automatically_changed and b.value != before[b.key]}, {key})
                output = engine.import_document(document.data)
                entry = document.by_key[key].entry
                offset = Image(ROM.read_bytes()).table('data', 15)['offset'] + entry['offset']
                allowed = {0x21} | automatic_edit_offsets(document, ROM.read_bytes()) | set(range(offset, offset + (entry['bits'] + 7) // 8))
                diff = {i for i, (old, new) in enumerate(zip(ROM.read_bytes(), output)) if old != new}
                self.assertTrue(diff)
                self.assertEqual(len(output), len(ROM.read_bytes()))
                self.assertFalse(diff - allowed)
                document.undo()
                self.assertEqual(engine.import_document(document.data), ROM.read_bytes())
                document.redo()
                self.assertEqual(engine.import_document(document.data), output)
                for suffix in ('rom', 'json'):
                    path = Path(folder) / ('edited.' + suffix)
                    document.save(path, rom=suffix == 'rom')
                    reopened = EditorDocument.load(path)
                    self.assertEqual(engine.import_document(reopened.data), output)
                    self.assertEqual(len(vddc_graphs(reopened)), 1)
                graph.close()

    def test_overlapping_physical_voltages_keep_both_fields_editable(self) -> None:
        document = EditorDocument.load(ROOT / 'bios/HD7770.Asus.2048.130410.rom')
        before = document.values()
        graph = CurveWidget(document, vddc_graphs(document)[0])
        self.addCleanup(graph.close)
        graph.resize(1200, 800)
        graph.show()
        self.app.processEvents()
        memory = next(t for t in graph.series.traces if t.label == 'Memory VDDC stored voltage')
        start = graph.screen_point(graph.trace_points(memory)[0], memory.axis).toPoint()
        QTest.mousePress(graph, Qt.LeftButton, pos=start)
        QTest.mouseMove(graph, start - QPoint(0, 25))
        QTest.mouseRelease(graph, Qt.LeftButton, pos=start - QPoint(0, 25))
        memory_key = 'pp/vddc_mclk_dependency/0/Voltage'
        core_key = 'pp/vddc_sclk_dependency/0/Voltage'
        self.assertGreater(document.by_key[memory_key].value, before[memory_key])
        self.assertEqual(document.by_key[core_key].value, before[core_key])
        sidebar = CurveValueModel(document, graph.series)
        row = sidebar.bindings.index(document.by_key[core_key])
        self.assertTrue(sidebar.setData(sidebar.index(row, 1), '975'))
        self.assertEqual(document.by_key[core_key].value, 975)
        self.assertEqual({b.key for b in document.bindings if b.editable and not b.automatically_changed and b.value != before[b.key]},
                         {core_key, memory_key})
        output = engine.import_document(document.data)
        reopened = EditorDocument(engine.export_document(output))
        for key in (core_key, memory_key):
            self.assertEqual(reopened.by_key[key].value, document.by_key[key].value)

    def test_overlaid_voltage_fields_remain_independent_after_edit(self) -> None:
        document = EditorDocument.load(ROM)
        series = vddc_graphs(document)[0]
        before = document.values()
        core = next(t for t in series.traces if t.label == 'Core VDDC stored voltage')
        memory = next(t for t in series.traces if t.label == 'Memory VDDC stored voltage')
        key = core.points[0].binding(document).key
        document.set_values({key: 1000})
        self.assertEqual(core.points[0].binding(document).value, 1000)
        self.assertEqual(memory.points[0].binding(document).value, 0xff01)
        self.assertEqual({b.key for b in document.bindings if b.editable and not b.automatically_changed and b.value != before[b.key]}, {key})
        self.assertEqual(len(vddc_graphs(document)), 2)
        document.undo()
        self.assertEqual(len(vddc_graphs(document)), 1)


if __name__ == '__main__':
    unittest.main()
