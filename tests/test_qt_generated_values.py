"""Backend-generated fields refresh in the editor without changing import requests."""
import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for generated value checks') from error
    raise

from radeation_cli import engine
from radeation_qt.document import EditorDocument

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
        with patch('radeation_qt.document.engine.export_document', side_effect=ValueError('Preview failed')):
            with self.assertRaisesRegex(ValueError, 'Preview failed'):
                doc.set_values({source: value + 1})
            self.assertEqual(state(), before)
            # Undo and redo return to states that were already previewed.
            doc.redo()
            doc.undo()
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
                # Projects keep the original firmware as their baseline.
                self.assertEqual(reopened.by_key[checksum.key].automatically_changed, suffix == 'json')
                self.assertFalse(reopened.dirty)
        doc.undo()
        self.assertEqual(checksum.value, original)
        self.assertFalse(checksum.automatically_changed)


if __name__ == '__main__':
    unittest.main()
