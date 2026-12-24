import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest

try:
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication, QScrollArea
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for clock label checks') from error
    raise

from radeation_cli import engine
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument, curves
from radeation_qt.clock_context import clock_record_labels, shorten_clock_label
from radeation_qt.widgets import CurveWidget

ROOT = Path(__file__).resolve().parents[1]
ASUS = 'HD3450.Asus.512.080905.rom'


class ClockRoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def graph(self, name=ASUS) -> tuple:
        document = EditorDocument.load(ROOT / 'bios' / name)
        series = next(g for g in curves(document) if g.clock_record_axis)
        return document, CurveWidget(document, series)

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
        self.assertEqual(widget.x_ticks()[0], (0, '0\n3D Lo'))
        document.set_values({'pp/nonclock/0/Classification': 0x6})
        self.assertEqual(widget.x_ticks()[0], (0, '0'))
        document.set_values({'pp/states/3/ClockInfoIndex2': 8})
        self.assertEqual(widget.x_ticks()[9], (9, '9'))
        pp = document.data['powerplay']
        pp['table']['format_revision'] = 99
        self.assertEqual(widget.x_ticks(), [(i, str(i)) for i in range(10)])
        pp['table']['format_revision'] = 3
        self.assertIn('Perf', widget.x_ticks()[1][1])
        state = pp['sections']['states']['records'][1]['fields']
        del state['ClockInfoIndex2']
        self.assertNotIn('Lo', widget.x_ticks()[1][1])

    def test_edits_undo_redo_refresh_existing_graph_and_do_not_change_serialization(self) -> None:
        document, widget = self.graph()
        baseline = document.values()
        document.set_values({'pp/nonclock/1/Classification': 1})
        self.assertIn('Battery', widget.x_ticks()[1][1])
        self.assertNotIn('Perf', widget.x_ticks()[1][1])
        document.undo()
        self.assertIn('Perf', widget.x_ticks()[1][1])
        document.redo()
        self.assertIn('Battery', widget.x_ticks()[1][1])
        document.undo()
        document.set_values({'pp/states/1/ClockInfoIndex0': 0})
        self.assertIn('Perf', widget.x_ticks()[0][1])
        document.undo()
        self.assertFalse(document.dirty)
        self.assertEqual(document.values(), baseline)
        self.assertEqual(engine.import_document(document.data), (ROOT / 'bios' / ASUS).read_bytes())

    def test_painted_labels_stay_between_midpoints_and_above_axis_title(self) -> None:
        for filename in (ASUS, 'HD6770.172721.rom', 'HD6970.Powercolor.2048.110110.rom'):
            for width in (460, 1000):
                for font_size in (9, 16):
                    with self.subTest(rom=filename, width=width, font=font_size):
                        document, widget = self.graph(filename)
                        widget.setFont(QFont('Sans Serif', font_size))
                        widget.resize(width, 600)
                        widget.show()
                        self.app.processEvents()
                        self.assertFalse(widget.grab().isNull())
                        plot = widget.plot_rect()
                        self.assertGreaterEqual(plot.height(), 119)
                        layouts = widget.x_tick_layouts()
                        centers = [widget.screen_point((index, 0)).x() for index, _, _ in layouts]
                        for i, (_, rect, layout) in enumerate(layouts):
                            if i:
                                self.assertAlmostEqual(rect.left(), (centers[i - 1] + centers[i]) / 2)
                            if i + 1 < len(layouts):
                                self.assertAlmostEqual(rect.right(), (centers[i] + centers[i + 1]) / 2)
                            self.assertLessEqual(plot.bottom() + 5 + rect.height(), widget.height() - 28)
                            for j in range(layout.lineCount()):
                                self.assertLessEqual(layout.lineAt(j).naturalTextWidth(), rect.width() - 8 + 0.01)
                        widget.close()

    def test_full_window_scrolls_labels_without_forcing_window_taller(self) -> None:
        window = MainWindow()
        self.assertTrue(window.open_path(str(ROOT / 'bios' / ASUS)))
        tab = next(i for i in range(window.curve_tabs.count())
                   if window.curve_tabs.tabText(i) == 'Core / memory clock records')
        window.curve_tabs.setCurrentIndex(tab)
        window.resize(1000, 650)
        window.show()
        self.app.processEvents()
        graph = window.curve_tabs.widget(tab).findChild(CurveWidget)
        scroll = window.curve_tabs.widget(tab).findChild(QScrollArea)
        self.assertIs(scroll.widget(), graph)
        graph.setFont(QFont('Sans Serif', 16))
        self.app.processEvents()
        self.assertLessEqual(window.height(), 650)
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        self.assertFalse(window.grab().isNull())
        self.assertGreaterEqual(graph.plot_rect().height(), 119)
        window.close()


if __name__ == '__main__':
    unittest.main()
