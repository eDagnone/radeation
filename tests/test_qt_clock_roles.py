import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for clock label checks') from error
    raise

from radeation_cli import engine
from radeation_qt.curve_table import CurveTable
from radeation_qt.document import EditorDocument, curves
from radeation_qt.clock_context import clock_record_labels


ROOT = Path(__file__).resolve().parents[1]
ASUS = 'HD3450.Asus.512.080905.rom'


class ClockRoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def graph(self, name=ASUS) -> tuple:
        document = EditorDocument.load(ROOT / 'bios' / name)
        series = next(g for g in curves(document) if g.clock_records)
        return document, CurveTable(document, series)

    def test_real_rom_roles_are_state_references_not_clock_ranking(self) -> None:
        document, widget = self.graph()
        labels = clock_record_labels(document)
        self.assertEqual(labels[0], 'Boot')
        self.assertEqual(labels[1], 'Perf / Overdrive template / Single display · Lo')
        self.assertEqual(labels[6], 'Perf · Hi')
        self.assertEqual(labels[9], 'UVD Vid · Hi')
        document, widget = self.graph('HD6770.172721.rom')
        self.assertEqual(clock_record_labels(document)[0].splitlines(),
                         ['Boot', 'Perf / Single display · Hi', 'Perf · Hi', 'MVC Vid'])
        document, widget = self.graph('HD6970.Powercolor.2048.110110.rom')
        labels = clock_record_labels(document)
        self.assertEqual(labels[0], 'Boot')
        self.assertEqual(labels[3], 'Perf · Hi')
        self.assertEqual(labels[2].splitlines(),
                         ['Perf · Medium', 'UVD Vid · Lo/Medium', 'MVC Vid · Lo/Medium'])

    def test_edits_undo_redo_refresh_existing_table_and_do_not_change_serialization(self) -> None:
        document, widget = self.graph()
        baseline = document.values()
        document.set_values({'pp/nonclock/1/Classification': 1})
        self.assertIn('Battery', widget.item(0, 3).text())
        self.assertNotIn('Perf', widget.item(0, 3).text())
        document.undo()
        self.assertIn('Perf', widget.item(0, 3).text())
        document.redo()
        self.assertIn('Battery', widget.item(0, 3).text())
        document.undo()
        document.set_values({'pp/states/1/ClockInfoIndex0': 0})
        self.assertIn('Perf', widget.item(0, 1).text())
        document.undo()
        self.assertFalse(document.dirty)
        self.assertEqual(document.values(), baseline)
        self.assertEqual(engine.import_document(document.data), (ROOT / 'bios' / ASUS).read_bytes())


if __name__ == '__main__':
    unittest.main()
