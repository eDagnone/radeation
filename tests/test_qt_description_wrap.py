"""Large tables size only the rows that are visible."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest

try:
    from PySide6.QtCore import QAbstractTableModel, QSortFilterProxyModel, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for Qt description checks') from error
    raise

from radeation_qt.widgets import Spreadsheet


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

        def settle() -> None:
            """Rows are measured in several passes, which take longer on a busy machine."""
            for _ in range(500):
                QTest.qWait(20)
                if not table._row_size_timer.isActive():
                    return
            self.fail('The table never finished measuring rows')

        model = Model()
        proxy = Filter()
        proxy.setSourceModel(model)
        table = Table()
        self.addCleanup(table.close)
        table.setModel(proxy)
        table.resize(500, 350)
        table.setColumnWidth(0, 100)
        table.setColumnWidth(1, 250)
        settle()
        self.assertEqual(table.sized_rows, [], 'Hidden tabs must not measure rows')
        table.show()
        settle()
        self.assertLess(len(model.read_rows), 100)
        self.assertGreater(len(table.sized_rows), 0)
        self.assertLess(len(table.sized_rows), 100)

        table.scrollToTop()
        model.description = 'A description that wraps onto several lines. ' * 3
        table.resize(600, 600)
        table.setColumnWidth(1, 100)
        settle()
        table.setColumnWidth(1, 400)
        settle()
        last = table.rowAt(table.viewport().height() - 1)
        for row in range(table.rowAt(0), last + 1):
            self.assertEqual(table.rowHeight(row), table.sizeHintForRow(row))

        table.sized_rows.clear()
        model.read_rows.clear()
        table.scrollTo(proxy.index(5000, 1), Spreadsheet.PositionAtTop)
        settle()
        self.assertIn(5000, table.sized_rows)
        self.assertLess(len(table.sized_rows), 100)
        self.assertLess(len(model.read_rows), 100)
        self.assertGreaterEqual(table.rowHeight(5000), table.sizeHintForRow(5000))

        proxy.odd_only = True
        proxy.invalidateFilter()
        settle()
        row = table.rowAt(0)
        self.assertEqual(int(proxy.index(row, 0).data()) % 2, 1)
        self.assertGreaterEqual(table.rowHeight(row), table.sizeHintForRow(row))

        original_height = table.rowHeight(row)
        model.description *= 2
        source_row = proxy.mapToSource(proxy.index(row, 1)).row()
        model.dataChanged.emit(model.index(source_row, 1), model.index(source_row, 1))
        settle()
        self.assertGreater(table.rowHeight(row), original_height)

        table.sized_rows.clear()
        model.read_rows.clear()
        model.beginResetModel()
        model.endResetModel()
        table.resize(450, 400)
        settle()
        self.assertLess(len(table.sized_rows), 100)
        self.assertLess(len(model.read_rows), 100)
        row = table.rowAt(0)
        self.assertGreaterEqual(table.rowHeight(row), table.sizeHintForRow(row))

        last_row = proxy.rowCount() - 1
        table.scrollTo(proxy.index(last_row, 1), Spreadsheet.PositionAtBottom)
        settle()
        self.assertGreaterEqual(table.rowHeight(last_row), table.sizeHintForRow(last_row))
        self.assertGreater(table.visualRect(proxy.index(last_row, 1)).bottom(), 0)

        table.hide()
        table.sized_rows.clear()
        for width in range(200, 220):
            table.setColumnWidth(1, width)
        settle()
        self.assertEqual(table.sized_rows, [])
        table.show()
        settle()
        self.assertGreater(len(table.sized_rows), 0)
        self.assertLess(len(table.sized_rows), 100)


if __name__ == '__main__':
    unittest.main()
