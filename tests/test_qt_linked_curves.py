"""Behavior checks for binding-backed, linked Qt curves."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest
try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for linked curve checks') from error
    raise
from radeation_qt.document import EditorDocument, curves

from radeation_qt.curve_table import CurveTable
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
        widget = CurveTable(self.doc, self.graph)
        voltage = self.graph.traces[0]
        memory = next(t for t in self.graph.traces if t.label == 'Memory frequency')
        point = memory.points[0]
        reference = point.index_reference
        before = reference.value
        target_index = (reference.value + 1) % len(voltage.points)
        self.doc.set_values({reference.key: target_index})
        self.assertEqual(point.index_reference.value, target_index)
        self.doc.undo()
        self.assertEqual(point.index_reference.value, before)
        virtual_index = next(i for i,p in enumerate(voltage.points) if p.y.value >= 0xff00)
        binding = voltage.points[virtual_index].y
        self.assertTrue(any(widget.item(1, col).text() == f'ID {binding.value:#x}'
                            for col in range(1, widget.columnCount(), 2)))
        self.doc.set_values({binding.key: 975})
        self.assertTrue(any(widget.item(1, col).text() == '975' for col in range(1, widget.columnCount(), 2)))
        self.doc.undo()

    def test_overclocking_first_and_table(self) -> None:
        window = MainWindow()
        self.assertTrue(window.open_path(str(ROM)))
        self.assertEqual(window.tabs.tabText(0), 'Overclocking')
        self.assertEqual(window.tabs.currentIndex(), 0)
        window.show()
        self.app.processEvents()
        self.assertTrue(window.curve_tabs.widget(0).findChildren(CurveTable))
        window.document.undo_stack.clear()
        window.document.saved_values = window.document.values()
        window.close()

    def test_tonga_rail_selection_rebuilds_and_undoes(self) -> None:
        window = MainWindow()
        self.assertTrue(window.open_path(str(ROOT / 'bios/R9380X.Asus.4096.151105.rom')))
        def core_graph():
            return next(widget for widget in window.tabs.widget(0).findChildren(CurveTable) if widget.series.index_x and any(t.label == 'Core frequency' for t in widget.series.table_rows()))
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


if __name__ == '__main__':
    unittest.main()
