"""Description cells remain readable as the real R9700 table is resized."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest

try:
    from PySide6.QtCore import QAbstractTableModel, QSortFilterProxyModel, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for Qt description checks') from error
    raise

from radeation_qt.app import MainWindow
from radeation_qt.widgets import BINDING_ROLE, Spreadsheet

ROOT = Path(__file__).resolve().parents[1]


class DescriptionWrapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_large_tables_size_only_visible_rows_on_show_scroll_filter_and_edit(self) -> None:
        class Model(QAbstractTableModel):
            def __init__(self) -> None:
                super().__init__()
                self.read_rows = set()
                self.description = 'A wrapped description with enough words to fill several lines. ' * 3

            def rowCount(self, parent=None) -> int:
                return 10000

            def columnCount(self, parent=None) -> int:
                return 2

            def data(self, index, role=Qt.DisplayRole):
                self.read_rows.add(index.row())
                if role == Qt.DisplayRole:
                    return str(index.row()) if index.column() == 0 else self.description

        class Filter(QSortFilterProxyModel):
            odd_only = False

            def filterAcceptsRow(self, row, parent):
                return not self.odd_only or row % 2 == 1

        class Table(Spreadsheet):
            def __init__(self) -> None:
                self.sized_rows = []
                super().__init__()

            def resizeRowToContents(self, row) -> None:
                self.sized_rows.append(row)
                super().resizeRowToContents(row)

        model = Model()
        proxy = Filter()
        proxy.setSourceModel(model)
        table = Table()
        self.addCleanup(table.close)
        table.setModel(proxy)
        table.resize(500, 350)
        table.setColumnWidth(0, 100)
        table.setColumnWidth(1, 250)
        QTest.qWait(20)
        self.assertEqual(table.sized_rows, [], 'Hidden tabs must not measure rows')
        table.show()
        QTest.qWait(20)
        self.assertLess(len(model.read_rows), 100)
        self.assertGreater(len(table.sized_rows), 0)
        self.assertLess(len(table.sized_rows), 100)

        table.scrollToTop()
        model.description = 'A description that wraps onto several lines. ' * 3
        table.resize(600, 600)
        table.setColumnWidth(1, 100)
        QTest.qWait(20)
        table.setColumnWidth(1, 400)
        QTest.qWait(100)
        last = table.rowAt(table.viewport().height() - 1)
        for row in range(table.rowAt(0), last + 1):
            self.assertEqual(table.rowHeight(row), table.sizeHintForRow(row))

        table.sized_rows.clear()
        model.read_rows.clear()
        table.scrollTo(proxy.index(5000, 1), Spreadsheet.PositionAtTop)
        QTest.qWait(20)
        self.assertIn(5000, table.sized_rows)
        self.assertLess(len(table.sized_rows), 100)
        self.assertLess(len(model.read_rows), 100)
        self.assertGreaterEqual(table.rowHeight(5000), table.sizeHintForRow(5000))

        proxy.odd_only = True
        proxy.invalidateFilter()
        QTest.qWait(20)
        row = table.rowAt(0)
        self.assertEqual(int(proxy.index(row, 0).data()) % 2, 1)
        self.assertGreaterEqual(table.rowHeight(row), table.sizeHintForRow(row))

        original_height = table.rowHeight(row)
        model.description *= 2
        source_row = proxy.mapToSource(proxy.index(row, 1)).row()
        model.dataChanged.emit(model.index(source_row, 1), model.index(source_row, 1))
        QTest.qWait(20)
        self.assertGreater(table.rowHeight(row), original_height)

        table.sized_rows.clear()
        model.read_rows.clear()
        model.beginResetModel()
        model.endResetModel()
        table.resize(450, 400)
        QTest.qWait(20)
        self.assertLess(len(table.sized_rows), 100)
        self.assertLess(len(model.read_rows), 100)
        row = table.rowAt(0)
        self.assertGreaterEqual(table.rowHeight(row), table.sizeHintForRow(row))

        last_row = proxy.rowCount() - 1
        table.scrollTo(proxy.index(last_row, 1), Spreadsheet.PositionAtBottom)
        QTest.qWait(20)
        self.assertGreaterEqual(table.rowHeight(last_row), table.sizeHintForRow(last_row))
        self.assertGreater(table.visualRect(proxy.index(last_row, 1)).bottom(), 0)

        table.hide()
        table.sized_rows.clear()
        for width in range(200, 220):
            table.setColumnWidth(1, width)
        QTest.qWait(20)
        self.assertEqual(table.sized_rows, [])
        table.show()
        QTest.qWait(20)
        self.assertGreater(len(table.sized_rows), 0)
        self.assertLess(len(table.sized_rows), 100)

    def test_r9700_descriptions_fit_at_initial_size_and_after_resizing(self) -> None:
        window = MainWindow()
        self.addCleanup(window.close)
        self.assertTrue(window.open_path(str(ROOT / 'bios/R9700.R300.021024.rom')))
        tab = next(i for i in range(window.register_tabs.count())
                   if window.register_tabs.tabText(i) == 'Memory timings')
        window.tabs.setCurrentWidget(window.register_tabs)
        window.register_tabs.setCurrentIndex(tab)
        table = window.register_tabs.widget(tab).findChild(Spreadsheet)
        window.show()
        heights = []
        for width in (1280, 1800, 1100, 1500):
            with self.subTest(window_width=width):
                window.resize(width, 820)
                QTest.qWait(20)
                row = next(row for row in range(table.model().rowCount())
                           if table.model().index(row, 1).data(BINDING_ROLE).key == 'memory.timings.tr2w')
                index = table.model().index(row, 5)
                heights.append(table.rowHeight(row))
                self.assertIn('time_seconds = (CL + value + 1) / MCLK_Hz', index.data())
                self.assertGreater(table.sizeHintForRow(row), table.fontMetrics().height())
                self.assertGreaterEqual(table.visualRect(index).height() + 1,
                                        table.sizeHintForRow(row))
        self.assertLessEqual(heights[1], heights[0], 'Wider descriptions must not need more lines')
        self.assertGreaterEqual(heights[2], heights[0], 'Narrower descriptions must not need fewer lines')
        self.assertLessEqual(heights[3], heights[2], 'Rows must not grow when widened')


if __name__ == '__main__':
    unittest.main()
