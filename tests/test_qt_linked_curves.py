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


if __name__ == '__main__':
    unittest.main()
