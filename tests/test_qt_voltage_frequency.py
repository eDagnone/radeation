import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for voltage curve checks') from error
    raise

from radeation_qt.curve_table import CurveTable
from radeation_qt.document import RecordTable, EditorDocument, RecordCell, TableRow, curves


ROOT = Path(__file__).resolve().parents[1]
ROMS = [('RX480.MSI.8192.161128_1.rom', 800), ('RX580.Asus.8192.170328.rom', 750)]


class VoltageFrequencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def load(self, filename) -> tuple:
        doc = EditorDocument.load(ROOT / 'bios' / filename)
        graph = next(graph for graph in curves(doc) if graph.voltage_x)
        widget = CurveTable(doc, graph)
        widget.resize(900, 550)
        widget.show()
        self.addCleanup(widget.close)
        self.app.processEvents()
        return doc, graph, widget

    def test_lookup_values_undo_and_missing_reference(self):
        for filename, voltage in ROMS:
            doc, series, table = self.load(filename)
            self.assertEqual(int(table.item(1, 1).text()), voltage)
            self.assertTrue(table.item(1, 3).text().startswith('ID '))
            table.item(1, 1).setText('825')
            self.assertEqual(doc.by_key['pp/vddc_lookup/0/Vdd'].value, 825)
            doc.undo()
            self.assertEqual(int(table.item(1, 1).text()), voltage)
            series.traces[0].points[0].lookup_section = 'absent_lookup'
            table.refresh()
            self.assertEqual(table.item(1, 1).text(), '—')

    def test_live_lookup_resolution_shared_consumers_and_protected_core_reference(self) -> None:
        doc, graph, widget = self.load(ROMS[1][0])
        core_reference = graph.traces[0].points[0].x_reference
        self.assertFalse(core_reference.editable)
        with self.assertRaises(ValueError):
            doc.set_values({core_reference.key: 8})
        memory = doc.by_key['pp/mclk_dependency/1/Mclk']
        reference = doc.by_key['pp/mclk_dependency/1/VddcInd']
        point = RecordCell(None, memory, 0, lookup_section='vddc_lookup', x_reference=reference)
        dynamic = RecordTable('Binding check', [], 'mV', voltage_x=True,
                              traces=[TableRow('Memory', [point], 100)])
        memory_widget = CurveTable(doc, dynamic)
        self.addCleanup(memory_widget.close)
        doc.set_values({reference.key: 0})
        self.assertEqual(int(memory_widget.item(1, 1).text()), 750)
        doc.set_values({reference.key: 8})
        self.assertEqual(int(memory_widget.item(1, 1).text()), 800)
        doc.undo()
        self.assertEqual(int(memory_widget.item(1, 1).text()), 750)
        doc.set_values({'pp/vddc_lookup/0/Vdd': 825})
        self.assertEqual(int(memory_widget.item(1, 1).text()), 825)
        self.assertEqual(int(widget.item(1, 1).text()), 825)


if __name__ == '__main__':
    unittest.main()
