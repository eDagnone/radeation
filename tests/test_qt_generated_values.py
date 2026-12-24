"""Backend-generated fields refresh in the editor without changing import requests."""
import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for generated value checks') from error
    raise

from radeation_cli import engine
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument, curves
from radeation_qt.widgets import (AUTOMATIC_HIGHLIGHT, AUTOMATIC_NOTE, CurveValueModel,
                                FieldModel, HIGHLIGHT, HIGHLIGHT_TEXT, Spreadsheet)

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ('R9700.R300.021024.rom', 'boot.sclk', 43200,
     'combios.operands.pll_init.0029.write_literal.8', 16424),
    ('X550.RV370.256.050809.rom', 'boot.sclk', 43200,
     'combios.operands.pll_init.0029.write_literal.8', 16421),
    ('X1800XT.PowerColor.256.051123.rom', 'powerplay.0.voltage_index', 17,
     'powerplay.0.voltage_mv', 1275),
)


class GeneratedValueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_generated_values_refresh_with_undo_redo_reset_and_save(self) -> None:
        for filename, source, value, dependent, expected in CASES:
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as folder:
                doc = EditorDocument.load(ROOT / 'bios' / filename)
                binding = doc.by_key[dependent]
                original = binding.value
                doc.set_values({source: value})
                self.assertEqual(binding.value, expected)
                self.assertEqual(binding.entry['value'], original)
                self.assertIn((binding, original, expected), doc.changes())
                doc.undo()
                self.assertEqual(binding.value, original)
                doc.redo()
                self.assertEqual(binding.value, expected)
                for suffix in ('json', 'rom'):
                    output = Path(folder) / ('edited.' + suffix)
                    doc.save(output, rom=suffix == 'rom')
                    self.assertFalse(doc.dirty)
                    reopened = EditorDocument.load(output)
                    self.assertEqual(reopened.by_key[dependent].value, expected)
                doc.set_values({source: ''})
                self.assertEqual(binding.value, original)
                self.assertTrue(doc.dirty)

    def test_typing_in_main_window_updates_dependent_rows_and_colors(self) -> None:
        for filename, source, value, dependent, expected in CASES:
            with self.subTest(filename=filename):
                window = MainWindow()
                self.addCleanup(window.close)
                self.assertTrue(window.open_path(str(ROOT / 'bios' / filename)))
                window.show()
                doc = window.document
                category = doc.by_key[source].category
                tab = next(i for i in range(window.register_tabs.count()) if window.register_tabs.tabText(i) == category)
                window.tabs.setCurrentWidget(window.register_tabs)
                window.register_tabs.setCurrentIndex(tab)
                table = window.register_tabs.widget(tab).findChild(Spreadsheet)
                proxy, model = table.model(), table.model().sourceModel()
                row = next(i for i, b in enumerate(model.bindings) if b.key == source)
                target = proxy.mapFromSource(model.index(row, 2))
                table.scrollTo(target)
                table.setCurrentIndex(target)
                table.edit(target)
                self.app.processEvents()
                editor = table.findChild(QLineEdit)
                self.assertIsNotNone(editor)
                editor.selectAll()
                QTest.keyClicks(editor, str(value))
                QTest.keyClick(editor, Qt.Key_Return)
                self.app.processEvents()
                dependent_binding = doc.by_key[dependent]
                dependent_page = next(window.register_tabs.widget(i) for i in range(window.register_tabs.count())
                                      if window.register_tabs.tabText(i) == dependent_binding.category)
                dependent_model = dependent_page.findChild(Spreadsheet).model().sourceModel()
                dependent_row = dependent_model.bindings.index(dependent_binding)
                cell = dependent_model.index(dependent_row, 2)
                self.assertEqual(dependent_model.data(cell), str(expected))
                self.assertEqual(dependent_model.data(cell, Qt.BackgroundRole).name(), AUTOMATIC_HIGHLIGHT)
                self.assertEqual(dependent_model.data(cell, Qt.ForegroundRole).name(), HIGHLIGHT_TEXT)
                self.assertIn(AUTOMATIC_NOTE, dependent_model.data(cell, Qt.ToolTipRole))
                self.assertIn(AUTOMATIC_NOTE, dependent_model.data(dependent_model.index(dependent_row, 5)))
                self.assertFalse(dependent_model.flags(cell) & Qt.ItemIsEditable)
                self.assertEqual(model.data(model.index(row, 2), Qt.BackgroundRole).name(), HIGHLIGHT)
                if filename.startswith('X1800'):
                    sidebar = CurveValueModel(doc, curves(doc)[0])
                    sidebar_cell = sidebar.index(sidebar.bindings.index(dependent_binding), 1)
                    self.assertEqual(sidebar.data(sidebar_cell), str(expected))
                    self.assertEqual(sidebar.data(sidebar_cell, Qt.BackgroundRole).name(), AUTOMATIC_HIGHLIGHT)
                    self.assertEqual(sidebar.data(sidebar_cell, Qt.ForegroundRole).name(), HIGHLIGHT_TEXT)
                    self.assertIn(AUTOMATIC_NOTE, sidebar.data(sidebar_cell, Qt.ToolTipRole))
                    self.assertFalse(sidebar.flags(sidebar_cell) & Qt.ItemIsEditable)
                doc.undo()
                self.assertIsNone(dependent_model.data(cell, Qt.BackgroundRole))
                self.assertNotIn(AUTOMATIC_NOTE, dependent_model.data(cell, Qt.ToolTipRole))
                doc.redo()
                self.assertEqual(dependent_model.data(cell), str(expected))
                history = len(doc.undo_stack)
                self.assertFalse(doc.set_values({source: value}))
                self.assertEqual(len(doc.undo_stack), history)
                self.assertEqual(dependent_model.data(cell, Qt.BackgroundRole).name(), AUTOMATIC_HIGHLIGHT)
                doc.set_values({source: ''})
                self.assertIsNone(dependent_model.data(cell, Qt.BackgroundRole))
                window.close()

    def test_rejected_edits_preserve_requests_preview_and_history(self) -> None:
        filename, source, value, dependent, _ = CASES[2]
        doc = EditorDocument.load(ROOT / 'bios' / filename)
        doc.set_values({source: value})
        doc.set_values({source: value + 1})
        doc.undo()

        def state() -> tuple:
            return (copy.deepcopy(doc.data), doc.values(),
                    [b.automatically_changed for b in doc.bindings],
                    len(doc.undo_stack), len(doc.redo_stack), doc.dirty)

        before = state()
        with self.assertRaises(ValueError):
            doc.set_values({source: 255})
        self.assertEqual(state(), before)
        with self.assertRaisesRegex(ValueError, 'read-only'):
            doc.set_values({source: value + 1, dependent: 1300})
        self.assertEqual(state(), before)
        for operation in (lambda: doc.set_values({source: value + 1}), doc.undo, doc.redo):
            with patch('radeation_qt.document.engine.export_document', side_effect=ValueError('Preview failed')):
                with self.assertRaisesRegex(ValueError, 'Preview failed'):
                    operation()
            self.assertEqual(state(), before)

    def test_generated_checksum_refreshes_without_becoming_an_import_request(self) -> None:
        doc = EditorDocument.load(ROOT / 'bios/R7260X.Asus.2048.140611.rom')
        checksum = doc.by_key['board/checksum']
        original = checksum.value
        doc.set_values({'pp/vddc_sclk_dependency/0/Voltage': 1000})
        exported = engine.export_document(engine.import_document(doc.data))
        expected = next(field['value'] for field in exported['fields'] if field['path'] == checksum.key)
        self.assertNotEqual(expected, original)
        self.assertEqual(checksum.value, expected)
        self.assertEqual(checksum.entry['value'], original)
        self.assertTrue(checksum.automatically_changed)
        with tempfile.TemporaryDirectory() as folder:
            for suffix in ('json', 'rom'):
                output = Path(folder) / ('checksum.' + suffix)
                doc.save(output, rom=suffix == 'rom')
                reopened = EditorDocument.load(output)
                self.assertEqual(reopened.by_key[checksum.key].value, expected)
                self.assertFalse(reopened.by_key[checksum.key].automatically_changed)
                self.assertFalse(reopened.dirty)
        doc.undo()
        self.assertEqual(checksum.value, original)
        self.assertFalse(checksum.automatically_changed)

    def test_normalized_clock_and_direct_raw_edits_keep_their_origin(self) -> None:
        for filename, source, _, dependent, expected in CASES[:2]:
            with self.subTest(filename=filename):
                doc = EditorDocument.load(ROOT / 'bios' / filename)
                doc.set_values({source: 43201})
                self.assertEqual(doc.by_key[source].value, 43201)
                self.assertFalse(doc.by_key[source].automatically_changed)
                self.assertEqual(doc.by_key[dependent].value, expected)
                raw = next(b for b in doc.bindings if b.editable and b.key.startswith('combios.operands.pll_init.'))
                doc.set_values({raw.key: raw.original + 1})
                self.assertFalse(raw.automatically_changed)
                model = FieldModel(doc, [raw])
                self.assertEqual(model.data(model.index(0, 2), Qt.BackgroundRole).name(), HIGHLIGHT)
                exported = engine.export_document(engine.import_document(doc.data))
                generated = {str(field['path']): field['value'] for field in exported['fields']}
                for binding in doc.bindings:
                    if binding.editable:
                        self.assertFalse(binding.automatically_changed)
                    else:
                        self.assertEqual(binding.value, generated[binding.key])
                        self.assertEqual(binding.automatically_changed, generated[binding.key] != binding.original)
                with tempfile.TemporaryDirectory() as folder:
                    for index in range(2):
                        for suffix in ('json', 'rom'):
                            output = Path(folder) / f'edited-{index}.{suffix}'
                            doc.save(output, rom=suffix == 'rom')
                            reopened = EditorDocument.load(output)
                            self.assertEqual(reopened.by_key[dependent].value, expected)
                            self.assertEqual(reopened.by_key[source].value, 43200)
                            self.assertFalse(doc.dirty)
                            self.assertTrue(doc.by_key[dependent].automatically_changed)
                doc.set_values({source: ''})
                self.assertFalse(doc.by_key[dependent].automatically_changed)
                self.assertEqual(raw.value, raw.original + 1)


if __name__ == '__main__':
    unittest.main()
