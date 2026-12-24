"""Blank cell edits restore the opened value through every edit path."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
try:
    from PySide6.QtCore import Qt, QItemSelectionModel, QSortFilterProxyModel
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit, QTableView
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for blank cell checks') from error
    raise
from radeation_qt.document import EditorDocument, FieldBinding, curves
from radeation_qt.widgets import CurveValueModel, EditableTable, FieldModel, Spreadsheet

ROOT = Path(__file__).resolve().parents[1]


class BlankResetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.doc = EditorDocument.load(ROOT / 'bios/RX580.Asus.8192.170328.rom')
        self.graph = next(g for g in curves(self.doc) if g.fan)
        self.binding = self.graph.points[0][1]

    def test_blank_parser_preserves_numeric_string_and_enum_types(self) -> None:
        for original, metadata in [(123, {}), ('board name', {}),
                                   (2, {'choices': [{'label': 'Enabled', 'value': 2}]})]:
            binding = FieldBinding('test', {'value': original, **metadata}, 'Test', '', '', True, original)
            for blank in ('', ' \t\n'):
                with self.subTest(original=original, blank=blank):
                    parsed = binding.parse(blank)
                    self.assertEqual(parsed, original)
                    self.assertIs(type(parsed), type(original))

    def test_reset_history_noop_permissions_and_save_baseline(self) -> None:
        b = self.binding
        self.assertFalse(self.doc.set_values({b.key: ''}))
        self.assertEqual(self.doc.undo_stack, [])
        changed = b.original + 1
        self.doc.set_values({b.key: changed})
        with tempfile.TemporaryDirectory() as directory:
            self.doc.save(Path(directory) / 'edited.json')
            self.assertFalse(self.doc.dirty)
            self.doc.set_values({b.key: '  '})
            self.assertTrue(self.doc.dirty)
        self.assertEqual(b.value, b.original)
        self.doc.undo()
        self.assertEqual(b.value, changed)
        self.doc.redo()
        self.assertEqual(b.value, b.original)
        count = len(self.doc.undo_stack)
        self.assertFalse(self.doc.set_values({b.key: ''}))
        self.assertEqual(len(self.doc.undo_stack), count)
        readonly = next(b for b in self.doc.bindings if not b.editable)
        with self.assertRaisesRegex(ValueError, 'read-only'):
            self.doc.set_values({readonly.key: ''})

    def test_clear_and_commit_full_sheet_and_sidebar(self) -> None:
        b = self.binding
        full = FieldModel(self.doc, [b])
        sidebar = CurveValueModel(self.doc, self.graph)
        for model, column in ((full, 2), (sidebar, 1)):
            with self.subTest(model=type(model).__name__):
                self.doc.set_values({b.key: b.original + 1})
                view = QTableView()
                view.setModel(model)
                view.show()
                index = model.index(model.bindings.index(b), column)
                self.assertIsNotNone(model.data(index, Qt.BackgroundRole))
                view.setCurrentIndex(index)
                view.edit(index)
                self.app.processEvents()
                editor = view.findChild(QLineEdit)
                self.assertIsNotNone(editor)
                QTest.keyClick(editor, Qt.Key_A, Qt.ControlModifier)
                QTest.keyClick(editor, Qt.Key_Backspace)
                QTest.keyClick(editor, Qt.Key_Return)
                self.app.processEvents()
                self.assertEqual(b.value, b.original)
                for synced, value_column in ((full, 2), (sidebar, 1)):
                    cell = synced.index(synced.bindings.index(b), value_column)
                    self.assertEqual(synced.data(cell), str(b.original))
                    self.assertIsNone(synced.data(cell, Qt.BackgroundRole))
                view.close()

    def test_blank_paste_trailing_rows_and_atomic_rejection(self) -> None:
        bindings = [b for b in self.doc.bindings if b.editable and b.name == 'Mclk'][:2]
        self.assertEqual(len(bindings), 2)
        model = FieldModel(self.doc, bindings)
        proxy = QSortFilterProxyModel()
        proxy.setSourceModel(model)
        view = Spreadsheet()
        view.setModel(proxy)
        view.setCurrentIndex(proxy.index(0, 2))
        def paste(text) -> None:
            self.app.clipboard().setText(text)
            QTest.keyClick(view, Qt.Key_V, Qt.ControlModifier)
        for clipboard, reset_count in [('', 1), ('\n', 1), ('\n\n', 2), (' \t', 0), (' \n \n', 2)]:
            with self.subTest(clipboard=clipboard):
                self.doc.set_values({b.key: b.original + 1 for b in bindings})
                before = self.doc.values()
                history = len(self.doc.undo_stack)
                with patch('radeation_qt.widgets.QMessageBox.warning') as warning:
                    paste(clipboard)
                if reset_count:
                    warning.assert_not_called()
                    self.assertEqual(len(self.doc.undo_stack), history + 1)
                    for b in bindings[:reset_count]:
                        self.assertEqual(b.value, b.original)
                    self.doc.undo()
                    self.assertEqual(self.doc.values(), before)
                else:
                    warning.assert_called_once()
                    self.assertEqual(self.doc.values(), before)
        before = self.doc.values()
        history = len(self.doc.undo_stack)
        with patch('radeation_qt.widgets.QMessageBox.warning') as warning:
            paste('\nnot a number')
        warning.assert_called_once()
        self.assertEqual(self.doc.values(), before)
        self.assertEqual(len(self.doc.undo_stack), history)
        view.close()

    def test_selected_cell_reset_keys_and_typing(self) -> None:
        b = self.binding
        for sidebar in (False, True):
            for proxied in (False, True):
                for key in (Qt.Key_Backspace, Qt.Key_Delete):
                    with self.subTest(sidebar=sidebar, proxied=proxied, key=key):
                        source = CurveValueModel(self.doc, self.graph) if sidebar else FieldModel(self.doc, [b])
                        model = source
                        if proxied:
                            model = QSortFilterProxyModel()
                            model.setSourceModel(source)
                        view = EditableTable() if sidebar else Spreadsheet()
                        view.setModel(model)
                        view.show()
                        view.activateWindow()
                        QTest.qWaitForWindowActive(view)
                        index = source.index(source.bindings.index(b), 1 if sidebar else 2)
                        if proxied:
                            index = model.mapFromSource(index)
                        view.setCurrentIndex(index)
                        view.setFocus()
                        self.app.processEvents()
                        self.doc.set_values({b.key: b.original + 1})
                        history = len(self.doc.undo_stack)
                        QTest.keyClick(view, key)
                        self.assertEqual(b.value, b.original)
                        self.assertEqual(len(self.doc.undo_stack), history + 1)
                        self.assertIsNone(source.data(source.index(source.bindings.index(b), 1 if sidebar else 2), Qt.BackgroundRole))
                        self.doc.undo()
                        self.assertEqual(b.value, b.original + 1)
                        self.doc.redo()
                        self.assertEqual(b.value, b.original)
                        typed = str(b.original + 2)
                        QTest.keyClicks(view, typed[0])
                        self.app.processEvents()
                        editor = self.app.focusWidget()
                        self.assertIsInstance(editor, QLineEdit)
                        QTest.keyClicks(editor, typed[1:])
                        QTest.keyClick(editor, Qt.Key_Return)
                        self.app.processEvents()
                        self.assertEqual(b.value, b.original + 2)
                        view.edit(index)
                        self.app.processEvents()
                        editor = self.app.focusWidget()
                        self.assertIsInstance(editor, QLineEdit)
                        editor.setText(str(b.original + 3) + '0')
                        editor.setCursorPosition(len(editor.text()) if key == Qt.Key_Backspace else len(editor.text()) - 1)
                        QTest.keyClick(editor, key)
                        self.assertEqual(editor.text(), str(b.original + 3))
                        self.assertEqual(b.value, b.original + 2)
                        QTest.keyClick(editor, Qt.Key_Return)
                        self.app.processEvents()
                        self.assertEqual(b.value, b.original + 3)
                        view.close()

    def test_reset_selection_is_one_transaction_and_ignores_nonvalues(self) -> None:
        bindings = [b for b in self.doc.bindings if b.editable and b.name == 'Mclk'][:2]
        readonly = next(b for b in self.doc.bindings if not b.editable)
        model = FieldModel(self.doc, [*bindings, readonly])
        proxy = QSortFilterProxyModel()
        proxy.setSourceModel(model)
        proxy.sort(0, Qt.DescendingOrder)
        view = Spreadsheet()
        view.setModel(proxy)
        view.show()
        for key in (Qt.Key_Backspace, Qt.Key_Delete):
            self.doc.set_values({b.key: b.original + 1 for b in bindings})
            before = self.doc.values()
            history = len(self.doc.undo_stack)
            view.selectAll()
            QTest.keyClick(view, key)
            self.assertEqual([b.value for b in bindings], [b.original for b in bindings])
            self.assertEqual(readonly.value, readonly.original)
            self.assertEqual(len(self.doc.undo_stack), history + 1)
            self.doc.undo()
            self.assertEqual(self.doc.values(), before)
            view.clearSelection()
            view.selectionModel().select(proxy.index(0, 0), QItemSelectionModel.Select)
            QTest.keyClick(view, key)
            self.assertEqual(self.doc.values(), before)
        view.close()


if __name__ == '__main__':
    unittest.main()
