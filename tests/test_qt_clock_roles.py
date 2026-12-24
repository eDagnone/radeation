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
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument, curves
from radeation_qt.clock_context import clock_record_labels, shorten_clock_label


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

    def test_regex_shortening_is_case_insensitive_and_not_word_limited(self) -> None:
        self.assertEqual(shorten_clock_label('PERFORMANCE high Low viDeo POWER LowPower'),
                         'Perf Hi Lo Vid Pwr LoPwr')

    def test_unknown_unreferenced_and_unrecognized_levels_keep_numeric_index(self) -> None:
        document, widget = self.graph()
        document.set_values({'pp/nonclock/0/Classification': 0x800})
        self.assertEqual(widget.item(0, 1).text(), '0\n3D Lo')
        document.set_values({'pp/nonclock/0/Classification': 0x6})
        self.assertEqual(widget.item(0, 1).text(), '0')
        document.set_values({'pp/states/3/ClockInfoIndex2': 8})
        self.assertEqual(widget.item(0, 19).text(), '9')
        pp = document.data['powerplay']
        pp['table']['format_revision'] = 99
        widget.refresh()
        self.assertEqual([widget.item(0, 2*i+1).text() for i in range(10)], list(map(str, range(10))))
        pp['table']['format_revision'] = 3
        widget.refresh()
        self.assertIn('Perf', widget.item(0, 3).text())
        state = pp['sections']['states']['records'][1]['fields']
        del state['ClockInfoIndex2']
        widget.refresh()
        self.assertNotIn('Lo', widget.item(0, 3).text())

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

    def test_full_window_scrolls_labels_without_forcing_window_taller(self) -> None:
        window = MainWindow()
        self.assertTrue(window.open_path(str(ROOT / 'bios' / ASUS)))
        window.resize(1000, 420)
        window.show()
        self.app.processEvents()
        scroll = window.curve_tabs.widget(0)
        table = scroll.findChild(CurveTable)
        self.assertEqual(table.item(0, 1).text(), '0\nBoot')
        self.assertEqual(table.item(0, 3).text(), '1\nPerf / Overdrive template / Single display · Lo')
        self.assertGreater(table.rowHeight(0), table.rowHeight(1) * 2)
        self.assertGreater(table.horizontalScrollBar().maximum(), 0)
        self.assertLessEqual(window.height(), 420)
        self.assertFalse(window.grab().isNull())
        window.close()


if __name__ == '__main__':
    unittest.main()
