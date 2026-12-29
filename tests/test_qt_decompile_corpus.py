"""Exercise decompiled rows through Qt controls and saved BIOS images.

Set RADEATION_CORPUS_REPORT to write the per-image verification evidence.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QComboBox, QStyleOptionViewItem, QWidget
    from radeation_qt.widgets import FieldDelegate, FieldModel
    HAS_QT = True
except ImportError:
    HAS_QT = False

from radeation_cli.atombios import command_fields as atom_command_fields, decompile as atom_decompile
from radeation_cli.combios import decompile as combios_decompile
from radeation_cli import engine, modern
from radeation_qt.document import EditorDocument


ROOT = Path(__file__).resolve().parents[1]
ATOM_IMAGES = (
    'X1800XT.PowerColor.256.051123.rom',
    'HD2400.268120.rom',
    'HD2600XT.RV630_sapphire_agp.rom',
    'HD3450.Asus.512.080905.rom',
    'HD3850.RV670msi_V112.rom',
    'HD3870.RV670_sapphire.rom',
    'HD5870.Asus.1024.090914.rom',
    'HD6970.Powercolor.2048.110110.rom',
    'HD6970.ATI.2048.101124.rom',
    'HD7770.Asus.2048.130410.rom',
    'HD7870.Sapphire.2048.original.rom',
    'HD7970.XFX.3072.120715.rom',
    'R7260X.Asus.2048.140611.rom',
    'R9280X.Sapphire.3072.140727.rom',
    'R9290X.Asus.4096.140805.rom',
    'RX580.Asus.8192.170328.rom',
)


def decompiled(binding):
    path = binding.entry.get('path', binding.key)
    return (isinstance(path, list) and path[0] == 99
            or isinstance(path, str) and path.startswith(('command_constants/', 'firmware/commands/', 'combios.')))


@unittest.skipUnless(HAS_QT, 'Install requirements-qt.txt for Qt integration checks')
class DecompileCorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def commit_control(self, document, binding, value):
        model = FieldModel(document, [binding])
        parent = QWidget()
        delegate = FieldDelegate(parent)
        index = model.index(0, 2)
        self.assertTrue(model.flags(index) & Qt.ItemIsEditable)
        editor = delegate.createEditor(parent, QStyleOptionViewItem(), index)
        self.assertIsNotNone(editor)
        delegate.setEditorData(editor, index)
        if isinstance(editor, QComboBox):
            position = editor.findData(value)
            self.assertGreaterEqual(position, 0)
            editor.setCurrentIndex(position)
        elif hasattr(editor, 'setValue'):
            editor.setValue(value)
        else:
            editor.setText(str(value))
        delegate.setModelData(editor, model, index)
        self.assertEqual(model.last_error, '')
        self.assertEqual(binding.value, value)
        parent.close()
        return model

    def verify_edit(self, document, binding, value) -> dict:
        before = document.values()
        original = binding.value
        self.commit_control(document, binding, value)
        self.assertTrue(document.dirty)
        document.undo()
        self.assertEqual(document.values(), before)
        document.redo()
        self.assertEqual(binding.value, value)
        with tempfile.TemporaryDirectory() as folder:
            for extension in ('json', 'rom'):
                destination = Path(folder) / ('edited.' + extension)
                document.save(destination, rom=extension == 'rom')
                reopened = EditorDocument.load(destination)
                self.assertEqual(reopened.by_key[binding.key].value, value)
        document.undo()
        self.assertEqual(binding.value, original)
        return dict(path=binding.entry.get('path', binding.key), before=original, after=value,
                    control_commit=True, undo_redo=True, json_reopen=True, rom_reopen=True)

    def test_real_bios_corpus(self) -> None:
        results = []
        hashes = set()
        for name in (*ATOM_IMAGES, 'R9700.R300.021024.rom', 'RX7700XT.XFX.12288.230801.rom',
                     'HD6770.172721.rom'):
            with self.subTest(rom=name):
                path = ROOT / 'bios' / name
                original = path.read_bytes()
                digest = hashlib.sha256(original).hexdigest()
                self.assertNotIn(digest, hashes)
                hashes.add(digest)
                module, function = ((combios_decompile, 'recover_operands') if name.startswith('R9700')
                                    else (atom_decompile, 'decompile_rom') if name.startswith('RX7700')
                                    else (atom_decompile, 'survey_rom'))
                # Earlier tests may have opened this ROM. Drop their results to observe a first load.
                atom_command_fields._literals.cache_clear()
                engine._packed_schema.cache_clear()
                atom_decompile.survey_table.cache_clear()
                modern._analyze.cache_clear()
                with patch.object(module, function, wraps=getattr(module, function)) as call:
                    document = EditorDocument.load(path)
                self.assertGreater(call.call_count, 0, 'Loading the BIOS must invoke its decompiler')
                self.assertEqual(engine.import_document(document.data), original)
                discovered = [binding for binding in document.bindings if decompiled(binding)]
                editable = [binding for binding in discovered if binding.editable]
                discovered_model = FieldModel(document, discovered)
                for row, binding in enumerate(discovered):
                    self.assertEqual(bool(discovered_model.flags(discovered_model.index(row, 2))
                                          & Qt.ItemIsEditable), binding.editable)
                record = dict(rom=name, sha256=digest, format=document.data['format'],
                              decompiler_calls_on_load=call.call_count,
                              discovered_editable=len(editable),
                              discovered_readonly=len(discovered) - len(editable),
                              noop_identical=True, edits=[], constrained_fields=[])
                if name in ATOM_IMAGES or name.startswith('R9700'):
                    self.assertTrue(editable, 'Expected an editable decompiled operand')
                    binding = editable[0]
                    maximum = (1 << binding.entry['bits']) - 1
                    value = binding.value + 1 if binding.value < maximum else binding.value - 1
                    record['edits'].append(self.verify_edit(document, binding, value))
                elif name.startswith('HD6770'):
                    self.assertFalse(document.data['decompiler']['available'])
                    self.assertEqual(discovered, [])
                    record['decompiler_unavailable_reason'] = document.data['decompiler']['reason']
                else:
                    self.assertFalse(any(binding.editable for binding in document.bindings))
                    record['modern_readonly_preserved'] = True
                for binding in document.bindings:
                    allowed = binding.entry.get('allowed_values')
                    if not binding.editable or allowed is None:
                        continue
                    model = FieldModel(document, [binding])
                    parent = QWidget()
                    delegate = FieldDelegate(parent)
                    index = model.index(0, 2)
                    editor = delegate.createEditor(parent, QStyleOptionViewItem(), index)
                    self.assertIsInstance(editor, QComboBox)
                    self.assertFalse(editor.isEditable())
                    self.assertEqual([editor.itemData(i) for i in range(editor.count())], allowed)
                    before = document.values()
                    invalid = next(value for value in range(65536)
                                   if value not in allowed and value != binding.original)
                    self.assertFalse(model.setData(index, invalid))
                    self.assertEqual(document.values(), before)
                    alternate = next((value for value in allowed if value != binding.value), None)
                    check = dict(path=binding.entry.get('path', binding.key), allowed_values=allowed,
                                 closed_combobox=True, invalid_rejected=True)
                    if alternate is not None:
                        check['edit'] = self.verify_edit(document, binding, alternate)
                    record['constrained_fields'].append(check)
                    parent.close()
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
                results.append(record)
                if os.environ.get('RADEATION_CORPUS_REPORT'):
                    print(f"\n{name}: {len(editable)} editable, "
                          f"{len(discovered) - len(editable)} read-only decompiled rows verified", flush=True)
        self.assertGreaterEqual(len(hashes), 15)
        self.assertEqual(len(results), len(ATOM_IMAGES) + 3)
        self.assertTrue(any(record['constrained_fields'] for record in results))
        report = os.environ.get('RADEATION_CORPUS_REPORT')
        if report:
            destination = Path(report)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(dict(images_verified=len(results), images=results), indent=2) + '\n')


if __name__ == '__main__':
    unittest.main()
