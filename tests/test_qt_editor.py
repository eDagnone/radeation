"""Run: python -m unittest discover -s tests -p test_qt_editor.py -v."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest

from radeation_cli import engine
from radeation_cli.binary import BiosError
from radeation_qt.document import EditorDocument, curves

ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/RX580.Asus.8192.170328.rom'
UNSUPPORTED_ROMS = {
    '6288.rom': 'Unsupported FirmwareInfo revision',
    'ATI Radeon X700__x700_sapphire_398-500mhz_128mb.rom': 'Unsupported FirmwareInfo revision',
    'ATI Radeon X800 GTO__R480_sapphire_gto2limitededition.rom': 'Unsupported FirmwareInfo revision',
    'ATI Radeon X800 GT__powercolor.rom': 'Unsupported FirmwareInfo revision',
    'ATI Radeon X550__ATI Radeon X550.rom': 'Expected an ATI legacy ROM with consistent image sizes',
    'video__mach32__intelopt_00000.rom': 'Invalid early ATI ROM header pointer',
}


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.doc = EditorDocument.load(ROM)

    def test_noop_roundtrip_supplied_roms(self):
        for path in sorted((ROOT / 'bios').glob('*.rom')):
            if path.name in UNSUPPORTED_ROMS:
                continue
            with self.subTest(path=path.name):
                doc = EditorDocument.load(path)
                self.assertEqual(engine.import_document(doc.data), path.read_bytes())
                self.assertFalse(doc.dirty)

    def test_unsupported_research_roms_are_rejected(self):
        for name, message in UNSUPPORTED_ROMS.items():
            with self.subTest(path=name), self.assertRaisesRegex(BiosError, message):
                EditorDocument.load(ROOT / 'bios' / name)

    def test_edit_save_reopen_undo_redo(self):
        b = self.doc.by_key['pp/fan/0/PWMMin']
        original = b.value
        self.doc.set_values({b.key: original + 1})
        self.assertTrue(self.doc.dirty)
        self.doc.undo()
        self.assertEqual(b.value, original)
        self.doc.redo()
        with tempfile.TemporaryDirectory() as folder:
            json_path = Path(folder) / 'edited.json'
            rom_path = Path(folder) / 'edited.rom'
            self.doc.save(json_path)
            self.doc.save(rom_path, True)
            self.assertEqual(EditorDocument.load(json_path).by_key[b.key].value, original + 1)
            self.assertEqual(EditorDocument.load(rom_path).by_key[b.key].value, original + 1)
            with self.assertRaises(FileExistsError):
                self.doc.save(json_path)
        with self.assertRaises(ValueError):
            self.doc.save(ROM, True)

    def test_transaction_rolls_back_invalid_bounds_and_references(self):
        original = self.doc.values()
        with self.assertRaises(ValueError):
            self.doc.set_values({'pp/fan/0/PWMMin': 65536})
        reference = next(b for b in self.doc.bindings if b.key.startswith('pp/mclk_dependency/') and b.name == 'VddcInd')
        with self.assertRaises(Exception):
            self.doc.set_values({'pp/fan/0/PWMMin': 2500, reference.key: 255})
        self.assertEqual(self.doc.values(), original)
        readonly = next(b for b in self.doc.bindings if not b.editable)
        with self.assertRaises(ValueError):
            self.doc.set_values({readonly.key: 1})
        self.assertEqual(self.doc.values(), original)

    def test_memory_bitfield_export_preserves_other_bits(self):
        binding = self.doc.by_key['vram/mem_clk_patch/rows/0/registers/3/trcdw']
        original = binding.value
        self.doc.set_values({binding.key: original + 1})
        output = engine.import_document(self.doc.data)
        reopened = EditorDocument(engine.export_document(output))
        self.assertEqual(reopened.by_key[binding.key].value, original + 1)
        offset, size = binding.entry['offset'], binding.entry['size']
        source = ROM.read_bytes()
        before = int.from_bytes(source[offset:offset + size], 'little')
        after = int.from_bytes(output[offset:offset + size], 'little')
        mask = ((1 << binding.entry['bits']) - 1) << binding.entry['low']
        self.assertEqual(before & ~mask, after & ~mask)

    def test_overclock_headroom_uses_proposed_memory_frequency(self):
        memory = next(b for b in reversed(self.doc.bindings)
                      if b.key.startswith('pp/mclk_dependency/') and b.name == 'Mclk')
        self.doc.set_values({memory.key: 220000})
        self.assertEqual(self.doc.by_key['pp/header/0/MaxODMemoryClock'].value, 264000)
        self.assertEqual(self.doc._automatic_values({}), {})

    def test_automatic_edits_are_atomic_idempotent_and_display_preserved(self):
        original = self.doc.values()
        self.assertFalse(self.doc.set_values({}))
        self.assertEqual(self.doc.values(), original)
        self.doc.set_values({'pp/fan/0/PWMMin': 2200})
        self.assertEqual(self.doc.by_key['board/tables/26/assignment/0/percentage'].value, 0)
        self.assertEqual(self.doc.by_key['board/tables/26/assignment/1/percentage'].value, 0)
        display = 'board/tables/26/assignment/2/percentage'
        self.assertEqual(self.doc.by_key[display].value, original[display])
        self.assertEqual(self.doc.by_key['pp/powertune/0/TDP'].value, 65534)
        self.assertEqual(self.doc._automatic_values({}), {})
        self.doc.undo()
        self.assertEqual(self.doc.values(), original)
        self.assertFalse(any(b.automatically_changed for b in self.doc.bindings))

    def test_modern_json_remains_readonly(self):
        for path in sorted((ROOT / 'bios/json').glob('*.json')):
            data = json.loads(path.read_text())
            if data.get('format') != 'atombios-bios-v3':
                continue
            with self.subTest(path=path.name):
                doc = EditorDocument(data, path)
                self.assertFalse(any(b.editable for b in doc.bindings))
                self.assertEqual(doc._automatic_values({}), {})
                for graph in curves(doc):
                    self.assertFalse(any(b.editable for b in graph.sidebar_bindings(doc)))

    def test_permissions_cannot_be_promoted_by_json(self):
        document = copy.deepcopy(self.doc.data)
        document['fields'][0]['editable'] = True
        with self.assertRaises(Exception):
            EditorDocument(document)


try:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from radeation_qt.widgets import FieldModel, CurveWidget
    from radeation_qt.app import MainWindow
    HAS_QT = True
except ImportError:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, 'Install requirements-qt.txt for Qt integration checks')
class QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_shared_model_and_real_drag(self):
        doc = EditorDocument.load(ROM)
        fan = next(s for s in curves(doc) if s.fan)
        b = fan.points[0][1]
        model = FieldModel(doc, [b])
        self.assertTrue(model.setData(model.index(0, 2), '2200'))
        widget = CurveWidget(doc, fan)
        widget.resize(700, 400)
        widget.show()
        self.application.processEvents()
        before = b.value
        start = widget.screen_point(widget.points()[0]).toPoint()
        end = start + QPoint(0, -20)
        QTest.mousePress(widget, Qt.LeftButton, pos=start)
        QTest.mouseMove(widget, end)
        self.assertEqual(b.value, before)
        QTest.mouseRelease(widget, Qt.LeftButton, pos=end)
        self.assertGreater(b.value, before)
        self.assertEqual(model.data(model.index(0, 2)), str(b.value))
        doc.undo()
        self.assertEqual(b.value, before)
        widget.close()

    def test_window_tabs_legacy_and_modern(self):
        window = MainWindow()
        window.show()
        self.assertTrue(window.open_path(str(ROM)))
        self.application.processEvents()
        self.assertEqual(
            [window.tabs.tabText(i) for i in range(window.tabs.count())],
            ['Curves', 'Registers', 'BIOS details / help'],
        )
        self.assertIs(window.tabs.widget(1), window.register_tabs)
        self.assertEqual(
            [window.register_tabs.tabText(i) for i in range(window.register_tabs.count())],
            ['PowerPlay', 'Memory timings', 'Other fields'],
        )
        self.assertGreaterEqual(window.curve_tabs.count(), 2)
        self.assertTrue(window.open_path(str(ROOT / 'bios/HD5870.Asus.1024.090914.rom')))
        self.application.processEvents()
        self.assertTrue(any(b.category == 'Memory timings' for b in window.document.bindings))
        self.assertTrue(any(b.category == 'PowerPlay' for b in window.document.bindings))
        window.close()


if __name__ == '__main__':
    unittest.main()
