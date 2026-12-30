import os
from pathlib import Path
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication, QTableView
    from PySide6.QtCore import QItemSelectionModel, Qt
    from PySide6.QtTest import QTest
except ModuleNotFoundError:
    raise unittest.SkipTest('Qt required')

from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument
from radeation_qt.timing_matrix import timing_page


class TimingMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def load_matrix(self, prefix):
        path = next((Path(__file__).resolve().parents[1] / 'bios').glob(prefix + '*'))
        self.doc = EditorDocument.load(path)
        self.page = timing_page(self.doc)
        return self.page.findChild(QTableView).model()

    def test_shared_threshold_transaction(self) -> None:
        model = self.load_matrix('HD5870.Asus.1024')
        index = model.index(model.frequencies.index(90000), model.names.index('tRAS'))
        fields = model.targets(index)
        self.assertGreater(len(fields), 1)
        before = self.doc.values()
        value = fields[0].value + 1
        self.assertTrue(model.setData(index, str(value)))
        self.assertEqual({f.value for f in fields}, {value})
        for (name, clock), others in model.cells.items():
            if name == 'tRAS' and clock != 90000:
                for field in others:
                    self.assertEqual(field.value, before[field.key])
        self.doc.undo()
        self.assertEqual(self.doc.values(), before)

    def test_every_timing_layout_has_a_matrix(self) -> None:
        for prefix, rows in (('ati-radeon-7200', 1), ('ATI.8500.', 1), ('R9700', 1), ('ATI Radeon 9800', 1),
                             ('ATI Radeon X550__ATI', 1), ('ATI Radeon X700', 4), ('ATI Radeon X800 GTO', 6),
                             ('6288', 17), ('ATI Radeon X1300 LE', 20), ('ATI Radeon X1600', 18), ('X1800XT', 16),
                             ('ATI Radeon X1800 GTO', 16), ('ATI Radeon X1950 Pro', 12), ('ATI Radeon X1950 XT', 16),
                             ('HD2400', 6), ('ATI Radeon HD 4870', 4), ('ATI Radeon HD 5770', 12),
                             ('RXVega64', None), ('RX5700XT', None), ('RX6700XT', None), ('RX7700XT', 19),
                             ('RX9070XT', 19)):
            with self.subTest(prefix):
                model = self.load_matrix(prefix)
                self.assertIn('tRP' if prefix != 'RXVega64' and prefix != 'RX5700XT' else 'tRCDRD', model.names)
                if rows:
                    self.assertEqual(model.rowCount(), rows)

    def test_window_opens_and_edits_timings_without_other_overclocking_data(self) -> None:
        for prefix in ('6288', 'ATI Radeon X550__ATI', 'ATI Radeon X700', 'ATI Radeon X800 GTO',
                       'ATI Radeon X1300 LE', 'ATI Radeon X1800 GTO', 'ATI Radeon X1950 XT'):
            with self.subTest(prefix):
                window = MainWindow()
                self.addCleanup(window.close)
                path = next((Path(__file__).resolve().parents[1] / 'bios').glob(prefix + '*'))
                self.assertTrue(window.open_path(path))
                self.assertTrue(window.tabs.isTabEnabled(0))
                self.assertEqual(window.tabs.currentIndex(), 0)
                tabs = [window.curve_tabs.tabText(i) for i in range(window.curve_tabs.count())]
                self.assertIn(tabs, (['Memory timings'], ['Values', 'Memory timings']))  # Values holds the fan curve.
                model = window.curve_tabs.widget(len(tabs) - 1).findChild(QTableView).model()
                index = model.index(0, model.names.index('tRP'))
                before = window.document.values()
                keys = {field.key for field in model.targets(index)}
                self.assertTrue(model.setData(index, str(model.targets(index)[0].value ^ 1)))
                self.assertEqual({k for k, v in window.document.values().items() if v != before[k]}, keys)
                window.document.undo()  # Closing an edited document asks to save it.

    def test_shared_immediate_fills_every_row_that_uses_it(self) -> None:
        model = self.load_matrix('ATI Radeon X700__x700')
        column = model.names.index('tWL')
        self.assertEqual([model.headerData(row, Qt.Vertical) for row in range(4)],
                         ['strap 0', 'strap 1', 'strap 2', 'strap 3'])
        first, second, third, _ = (model.targets(model.index(row, column)) for row in range(4))
        self.assertEqual(first, third)
        self.assertNotEqual(first, second)

    def test_x1800_profile_edit(self) -> None:
        model = self.load_matrix('X1800XT')
        self.assertEqual(model.headerData(3, Qt.Vertical), 'Samsung/Micron, > 711 MHz')
        self.assertEqual(model.headerData(4, Qt.Vertical), 'Qimonda, ≤ 495 MHz')
        index = model.index(3, model.names.index('tCL'))
        before = self.doc.values()
        self.assertTrue(model.setData(index, str(model.targets(index)[0].value - 1)))
        changed = {k for k, v in self.doc.values().items() if v != before[k]}
        self.assertEqual(changed, {'memory.profiles.3.timings.tcl'})

    def test_gcn_multi_block_mixed_values(self) -> None:
        model = self.load_matrix("HD7970")
        name, clock = next(key for key, fields in model.cells.items()
                           if len({f.value for f in fields}) > 1)
        index = model.index(model.frequencies.index(clock), model.names.index(name))
        fields = sorted(model.targets(index), key=lambda field: field.key.casefold())
        expected = '/'.join(str(field.value) for field in fields)
        self.assertEqual(index.data(), expected)
        self.assertEqual(index.data(Qt.EditRole), '')
        value = model.targets(index)[0].value
        self.assertTrue(model.setData(index, str(value)))
        self.assertEqual(index.data(), str(value))
        self.doc.undo()
        self.assertEqual(index.data(), expected)

    def press(self, key, cells) -> str:
        """Select cells, press Ctrl and a key, and return any warning."""
        view = self.page.findChild(QTableView)
        view.clearSelection()
        for row, column in cells:
            view.selectionModel().select(view.model().index(row, column), QItemSelectionModel.Select)
        with patch('radeation_qt.timing_matrix.QMessageBox.warning') as warning:
            QTest.keyClick(view, key, Qt.ControlModifier)
        return warning.call_args.args[2] if warning.called else ''

    def test_copy_and_paste_cells(self) -> None:
        model = self.load_matrix('RX580')
        width = model.columnCount()

        def text(row, columns=range(width)) -> list[str]:
            return [model.index(row, column).data() for column in columns]

        before = self.doc.values()
        old = [text(row) for row in range(model.rowCount())]
        self.assertNotEqual(old[8], old[10])
        # A whole row pasted from one cell, then onto several rows.
        self.press(Qt.Key_C, [(8, column) for column in range(width)])
        self.assertEqual(self.app.clipboard().text(), '\t'.join(old[8]))
        self.assertEqual(self.press(Qt.Key_V, [(10, 0)]), '')
        self.assertEqual([text(row) for row in range(8, 12)], [old[8], old[9], old[8], old[11]])
        self.assertEqual(len(self.doc.undo_stack), 1)
        self.doc.undo()
        self.assertEqual(self.doc.values(), before)
        self.assertEqual(self.press(Qt.Key_V, [(row, column) for row in (9, 11) for column in range(width)]), '')
        self.assertEqual([text(row) for row in range(8, 12)], [old[8], old[8], old[10], old[8]])
        self.doc.undo()
        # Separate columns keep their positions when the target has the same shape.
        self.press(Qt.Key_C, [(8, 0), (8, 2)])
        self.assertEqual(self.press(Qt.Key_V, [(10, 0), (10, 2)]), '')
        self.assertEqual(text(10), [old[8][0], old[10][1], old[8][2], *old[10][3:]])
        self.doc.undo()
        # One value fills only the selected cells. Spreadsheets end the text with a line break.
        self.app.clipboard().setText('7\r\n')
        self.assertEqual(self.press(Qt.Key_V, [(8, 0), (9, 1)]), '')
        self.assertEqual(text(8, (0, 1)) + text(9, (0, 1)), ['7', old[8][1], old[9][0], '7'])
        self.doc.undo()
        for clipboard, cell, message in (('7\tx', (8, 0), model.names[1]), ('7\t99999', (8, 0), 'Expected 0..'),
                                         ('7\t7', (8, width - 1), 'do not fit'), ('5/6', (8, 0), 'separated by /')):
            with self.subTest(clipboard):
                self.app.clipboard().setText(clipboard)
                self.assertIn(message, self.press(Qt.Key_V, [cell]))
                self.assertEqual(self.doc.values(), before)

    def test_paste_differing_values_by_memory(self) -> None:
        model = self.load_matrix('HD7970')
        columns = range(model.columnCount())
        source, target = model.frequencies.index(20000), model.frequencies.index(80000)
        block = {field.key: self.doc.by_key[field.key.split('/registers/')[0] + '/memory_block'].value
                 for _, _, field in model.records}
        before = self.doc.values()
        copied = [{block[f.key]: f.value for f in model.targets(model.index(source, c))} for c in columns]
        self.assertEqual({memory for cell in copied for memory in cell}, {1, 2})
        self.press(Qt.Key_C, [(source, column) for column in columns])
        self.assertEqual(self.press(Qt.Key_V, [(target, 0)]), '')
        for column in columns:
            fields = model.targets(model.index(target, column))
            self.assertEqual({block[f.key] for f in fields}, {1, 2, 3})
            for field in fields:
                self.assertEqual(field.value, copied[column].get(block[field.key], before[field.key]))
        self.doc.undo()
        self.assertEqual(self.doc.values(), before)

    def test_paste_into_read_only_timings(self) -> None:
        self.load_matrix('RXVega64')
        self.press(Qt.Key_C, [(0, 0)])
        self.assertIn('read-only', self.press(Qt.Key_V, [(1, 0)]))
