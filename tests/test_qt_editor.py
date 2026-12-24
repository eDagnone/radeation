"""Run: python -m unittest discover -s tests -p test_qt_editor.py -v."""
from concurrent.futures import ProcessPoolExecutor
import copy
from functools import cached_property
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
    'video__mach32__intelopt_00000.rom': 'Invalid early ATI ROM header pointer',
}


def noop_roundtrip(path: Path) -> tuple[bool, bool]:
    """Open a ROM and save it unedited. Return whether the bytes match and the document is dirty."""
    doc = EditorDocument.load(path)
    return engine.import_document(doc.data) == path.read_bytes(), doc.dirty


class DocumentTests(unittest.TestCase):
    @cached_property
    def doc(self) -> EditorDocument:
        return EditorDocument.load(ROM)

    def test_noop_roundtrip_supplied_roms(self) -> None:
        paths = [path for path in (ROOT / 'bios').glob('*.rom') if path.name not in UNSUPPORTED_ROMS]
        self.assertTrue(paths, 'No supplied ROMs')
        # Large ROMs tend to be slowest. Starting them first keeps the workers evenly busy.
        paths.sort(key=lambda path: path.stat().st_size, reverse=True)
        with ProcessPoolExecutor() as pool:
            results = [(path, pool.submit(noop_roundtrip, path)) for path in paths]
            for path, result in results:
                with self.subTest(path=path.name):
                    identical, dirty = result.result()
                    self.assertTrue(identical, 'Saving without edits changed the ROM')
                    self.assertFalse(dirty)

    def test_edits_leave_the_shared_source_export_unchanged(self) -> None:
        for name in ('RX580.Asus.8192.170328.rom', 'HD5870.Asus.1024.090914.rom',
                     'X1800XT.PowerColor.256.051123.rom', 'RX5700XT.Dicasver.8192.230213.rom'):
            with self.subTest(path=name):
                doc = EditorDocument.load(ROOT / 'bios' / name)
                binding = next(b for b in doc.bindings if b.editable
                               and (b.unit in ('ms', 'us') or b.name == 'FanPwmMin'))
                doc.set_values({binding.key: binding.value ^ 1})
                self.assertEqual(doc._source_export, engine.export_document(doc.original_rom))
                output = engine.import_document(doc.data, baseline=doc._source_export)
                self.assertEqual(output, engine.import_document(doc.data))
                self.assertNotEqual(output, doc.original_rom)
                doc.undo()
                self.assertEqual(doc._source_export, engine.export_document(doc.original_rom))
                self.assertEqual(engine.import_document(doc.data), doc.original_rom)

    def test_undo_and_redo_match_a_fresh_engine_preview(self) -> None:
        def state(doc: EditorDocument) -> tuple:
            return (copy.deepcopy(doc.data), doc.values(), dict(doc.preview_values), doc.changes(),
                    [b.automatic for b in doc.bindings], doc.dirty)

        # Disabling a command table also changes the choices that field offers.
        for name, key, value in (
                ('HD3870.RV670_sapphire.rom', 'firmware/tables/commands/setvoltage', 'Disabled'),
                ('HD7970.XFX.3072.120715.rom', 'pp/vddc_sclk_dependency/0/Clock', 30100),
                ('RX580.Asus.8192.170328.rom', 'pp/fan/0/PWMMin', 2200),
                ('RX5700XT.Dicasver.8192.230213.rom', None, None)):
            with self.subTest(path=name):
                doc = EditorDocument.load(ROOT / 'bios' / name)
                states = [state(doc)]
                binding = doc.by_key[key] if key else next(b for b in doc.bindings if b.editable)
                self.assertTrue(doc.set_values({binding.key: binding.value ^ 1 if key is None else value}))
                states.append(state(doc))
                if type(binding.value) is int:
                    self.assertTrue(doc.set_values({binding.key: ''}))
                    states.append(state(doc))
                for step, expected in [(doc.undo, s) for s in states[-2::-1]] + [(doc.redo, s) for s in states[1:]]:
                    step()
                    self.assertEqual(state(doc), expected)
                    effective = engine.export_document(engine.import_document(doc.data))
                    fields = doc._effective_fields(effective)
                    self.assertEqual(doc.preview_values, doc._generated_values(fields))
                    for b in (b for b in doc.bindings if b.key in fields):
                        for constraint in ('allowed_values', 'choices'):
                            self.assertEqual(b.entry.get(constraint), fields[b.key].get(constraint), b.key)

    def test_returned_values_are_independent_of_the_document(self) -> None:
        original = self.doc.values()
        self.doc.values().clear()
        self.doc.changes().append(None)
        self.assertEqual(self.doc.values(), original)
        self.assertFalse(self.doc.dirty)

    def test_unsupported_research_roms_are_rejected(self) -> None:
        for name, message in UNSUPPORTED_ROMS.items():
            with self.subTest(path=name), self.assertRaisesRegex(BiosError, message):
                EditorDocument.load(ROOT / 'bios' / name)

    def test_project_preserves_original_across_encodings_and_resaves(self):
        project = json.loads(self.doc.project_bytes())
        self.assertEqual(project['diffs'], {})
        key = 'pp/fan/0/PWMMin'
        project['diffs'][key] = self.doc.by_key[key].value + 1
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'edited.json'
            path.write_bytes(json.dumps(project, indent=2).replace('\n', '\r\n').encode('utf-16'))
            reopened = EditorDocument.load(path)
            self.assertEqual(reopened.original_rom, ROM.read_bytes())
            self.assertFalse(reopened.dirty)
            self.assertEqual(json.loads(reopened.project_bytes()), project)
            self.assertNotEqual(engine.import_document(reopened.data), ROM.read_bytes())
        project['sha256'] = '0' * 64
        with self.assertRaises(ValueError):
            EditorDocument.from_project(project)

    def test_edit_save_reopen_undo_redo(self) -> None:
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

    def test_transaction_rolls_back_invalid_bounds_and_references(self) -> None:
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

    def test_memory_bitfield_export_preserves_other_bits(self) -> None:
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

    def test_overclock_headroom_uses_proposed_memory_frequency(self) -> None:
        memory = next(b for b in reversed(self.doc.bindings)
                      if b.key.startswith('pp/mclk_dependency/') and b.name == 'Mclk')
        self.doc.set_values({memory.key: 220000})
        self.assertEqual(self.doc.by_key['pp/header/0/MaxODMemoryClock'].value, 264000)
        self.assertEqual(self.doc._automatic_values({}), {})

    def test_automatic_edits_are_atomic_idempotent_and_display_preserved(self) -> None:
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

    def test_modern_json_remains_readonly_outside_navi10(self) -> None:
        for path in sorted((ROOT / 'bios/json').glob('*.json')):
            data = json.loads(path.read_text())
            if data.get('format') != 'atombios-bios-v3':
                continue
            with self.subTest(path=path.name):
                doc = EditorDocument(data, path)
                writable = path.name.startswith('RX5700XT')
                self.assertEqual(any(b.editable for b in doc.bindings), writable)
                self.assertEqual(doc._automatic_values({}), {})
                self.assertEqual(any(b.editable for graph in curves(doc)
                                     for b in graph.source_bindings(doc)), writable)

    def test_permissions_cannot_be_promoted_by_json(self) -> None:
        document = copy.deepcopy(self.doc.data)
        document['fields'][0]['editable'] = True
        with self.assertRaises(Exception):
            EditorDocument(document)


try:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from radeation_qt.widgets import FieldModel
    from radeation_qt.curve_table import CurveTable
    from radeation_qt.app import MainWindow
    HAS_QT = True
except ImportError:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, 'Install requirements-qt.txt for Qt integration checks')
class QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def test_shared_model_and_table_edit(self) -> None:
        doc = EditorDocument.load(ROM)
        fan = next(s for s in curves(doc) if s.fan)
        b = fan.points[0][1]
        model = FieldModel(doc, [b])
        self.assertTrue(model.setData(model.index(0, 2), '2200'))
        widget = CurveTable(doc, fan)
        widget.resize(700, 400)
        widget.show()
        self.application.processEvents()
        before = b.value
        widget.item(2, 1).setText('23')
        self.assertGreater(b.value, before)
        self.assertEqual(model.data(model.index(0, 2)), str(b.value))
        doc.undo()
        self.assertEqual(b.value, before)
        widget.close()

    def test_tv_hardware_and_live_warnings(self) -> None:
        from PySide6.QtWidgets import QCheckBox
        from radeation_qt.display import DisplayPage
        from radeation_qt.tv_hardware import hardware_report
        doc = EditorDocument.load(ROOT / 'bios/HD3450.Dell.256.081105.rom')
        page = DisplayPage(doc)
        flags = [b for b in doc.bindings if b.key.startswith('displays/tv/support_')]
        details, groups, warnings = hardware_report(doc.by_key, flags)
        self.assertIn(('Connector', '7PIN DIN'), details)
        self.assertIn('PAL-60', groups['Potentially supported'])
        self.assertFalse(warnings)
        next(c for c in page.tv_table.findChildren(QCheckBox) if c.text() == 'PAL-60').click()
        self.assertIn('PAL-60', page.tv_warning.text())
        self.assertEqual(hardware_report(doc.by_key, flags)[:2], (details, groups))
        doc.undo()
        self.assertFalse(page.tv_warning.text())
        disabled = DisplayPage(EditorDocument.load(ROOT / 'bios/HD5870.Asus.1024.090914.rom'))
        self.assertIn('disabled', disabled.tv_warning.text())

    def test_tv_support_is_independent_of_default(self) -> None:
        from PySide6.QtWidgets import QCheckBox
        from radeation_qt.display import DisplayPage
        for filename, label, bit in [('6288.rom', 'PAL-M', 3),
                                     ('HD3450.Dell.256.081105.rom', 'PAL-M', 3),
                                     ('ATI Radeon X550__ATI Radeon X550.rom', 'PAL-M', 2),
                                     ('video__ati_rage128__Rage128progl_zerostate.VBI', 'PAL-M', 2)]:
            with self.subTest(filename=filename):
                path = ROOT / 'bios' / filename
                raw = path.read_bytes()
                doc = EditorDocument.load(path)
                page = DisplayPage(doc)
                box = next(c for c in page.tv_table.findChildren(QCheckBox) if c.text() == label)
                before = box.isChecked()
                box.click()
                self.assertEqual(box.isChecked(), not before)
                def word(offset):
                    return int.from_bytes(raw[offset:offset + 2], 'little')
                header = word(0x48)
                if raw[header + 4:header + 8] == b'ATOM':
                    table = word(word(header + 32) + 20)
                    support, default = table + 4, table + 5
                else:
                    table = word(header + 0x32)
                    support, default = table + 10, table + 7
                out = engine.import_document(doc.data)
                self.assertEqual(out[support], raw[support] ^ (1 << bit))
                self.assertEqual(out[default], raw[default])
                self.assertEqual(sum(out[:out[2] * 512]) % 256, 0)
                doc.undo()
                self.assertEqual(box.isChecked(), before)
                self.assertEqual(engine.import_document(doc.data), raw)

    def test_tv_standard_roundtrip_and_undo(self) -> None:
        from radeation_qt.display import DisplayPage
        for filename, code in [('13832.rom', 2), ('HD3450.Dell.256.081105.rom', 3),
                               ('ATI Radeon X1300 PRO__X1300PRO_DELL.VBI', 3)]:
            with self.subTest(filename=filename):
                path = ROOT / 'bios' / filename
                doc = EditorDocument.load(path)
                page = DisplayPage(doc)
                combo = page.tv_table.cellWidget(0, 1)
                original = combo.currentText()
                combo.activated.emit(combo.findText('PAL'))
                self.assertEqual(combo.currentData(), code)
                self.assertEqual(len(doc.undo_stack[-1].changes), 1)
                output = engine.import_document(doc.data)
                reopened = DisplayPage(EditorDocument(engine.export_document(output)))
                self.assertEqual(reopened.tv_table.cellWidget(0, 1).currentText(), 'PAL')
                doc.undo()
                self.assertEqual(combo.currentText(), original)
                self.assertEqual(engine.import_document(doc.data), path.read_bytes())

    def test_crt_defaults_and_vesa_records(self) -> None:
        from radeation_qt.display import DisplayPage
        doc = EditorDocument.load(ROOT / 'bios/ati-radeon-7200-32mb-sdr.BIN')
        page = DisplayPage(doc)
        combo = page.table.cellWidget(3, 1)
        self.assertEqual(combo.currentText(), '43 Hz')
        self.assertEqual(page.limit, 350)
        self.assertEqual(page.table.item(3, 5).text(), '—')
        combo.activated.emit(combo.findText('85 Hz'))
        self.assertEqual([page.table.item(3, i).text() for i in range(5, 9)],
                         ['157.5 MHz', 'Progressive', '91.15 kHz', '55.0%'])
        doc.undo()
        combo.activated.emit(combo.findText('60 Hz'))
        self.assertEqual(doc.by_key['display.refresh.1280x1024'].value, 4)
        self.assertEqual(page.table.item(3, 4).text(), '0x04')
        doc.undo()
        self.assertEqual(combo.currentText(), '43 Hz')
        self.assertFalse(doc.dirty)

        page = DisplayPage(EditorDocument.load(ROOT / 'bios/HD7970.XFX.3072.120715.rom'))
        self.assertEqual(page.table.item(0, 1).text(), '320 × 200')
        self.assertEqual(page.table.item(0, 3).text(), '12.59 MHz')
        self.assertEqual(page.limit, 400)
        self.assertEqual(page.table.item(0, 8).text(), '31.48 kHz')

    def test_vesa_11_edit_and_checksum(self) -> None:
        from radeation_cli.binary import Image
        from radeation_qt.display import DisplayPage
        from radeation_qt.vesa_editor import ModeEditor
        for name in ('HD2400.268120.rom', 'ATI Radeon HD 2400 XT__RV610_asus.rom',
                     'HD2600XT.RV630_sapphire_agp.rom'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                path = ROOT / 'bios' / name
                raw = path.read_bytes()
                doc = EditorDocument.load(path)
                page = DisplayPage(doc)
                self.assertEqual(page.limit, 400)
                self.assertEqual(len(page.records), 38)
                self.assertEqual(engine.import_document(doc.data), raw)
                record = page.records['30']
                self.assertEqual(page.table.item(30, 2).text(), '70 / 75.0 Hz')
                editor = ModeEditor(doc, record, page.limit)
                editor.inputs['h_total'].setValue(100)
                editor.accept()
                self.assertFalse(doc.dirty)
                editor.inputs['h_total'].setValue(record['h_total'].value)
                editor.inputs['refresh_rate'].setValue(75)
                editor.calculate.click()
                self.assertEqual(editor.inputs['pixclk'].value(), 202.5)
                editor.inputs['overscan_left'].setValue(2)
                editor.inputs['miscinfo/HSYNC_POLARITY'].click()
                editor.accept()
                self.assertTrue(editor.result(), editor.error.text())
                doc.undo()
                self.assertFalse(doc.dirty)
                doc.redo()
                output = Path(folder) / name
                doc.save(output, rom=True)
                edited = output.read_bytes()
                image = Image(raw, strict=False)
                start = image.table('data', 3)['offset'] + 4 + 30 * 32
                self.assertEqual(len(raw), len(edited))
                self.assertEqual(sum(edited[:image.image_size]) % 256, 0)
                self.assertEqual({i for i, (a, b) in enumerate(zip(raw, edited)) if a != b},
                                 {0x21, start + 18, start + 22, start + 31})
                reopened = EditorDocument.load(output)
                self.assertEqual(reopened.by_key[record['refresh_rate'].key].value, 75)

    def test_readonly_output_defaults(self) -> None:
        from radeation_qt.display import DisplayPage
        doc = EditorDocument.load(ROOT / 'bios/RX5700XT.Dicasver.8192.230213.rom')
        page = DisplayPage(doc)
        self.assertIn(('roms/0', 'Digital', 85, 0), page.output_defaults)
        self.assertIn(('roms/0', 'VGA / CRT', 0, 0), page.output_defaults)

    def test_vesa_in_place_across_cards(self) -> None:
        from radeation_qt.display import DisplayPage
        from radeation_qt.vesa_editor import ModeEditor

        for name in ('HD7970.XFX.3072.120715.rom', 'R9290X.Asus.4096.140805.rom',
                     'RX480.MSI.8192.161128_1.rom', 'RX580.Asus.8192.170328.rom'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                path = ROOT / 'bios' / name
                raw = path.read_bytes()
                doc = EditorDocument.load(path)
                page = DisplayPage(doc)
                row = next(i for i, r in enumerate(page.records.values()) if r['h_active'].value == 800)
                page.table.setCurrentCell(row, 0)
                record = page.selected_record()
                self.assertFalse(record['mode_num'].editable)
                dialog = ModeEditor(doc, record, page.limit)
                dialog.inputs['h_sync_width'].setValue(999)
                dialog.accept()
                self.assertIn('blanking', dialog.error.text())
                self.assertFalse(doc.dirty)
                # VESA DMT 800 x 600 at 75 Hz
                values = dict(h_blanking_time=256, v_blanking_time=25, h_sync_offset=16,
                              v_sync_offset=1, h_sync_width=80, v_syncwidth=3, refresh_rate=75)
                for key, value in values.items():
                    dialog.inputs[key].setValue(value)
                dialog.calculate.click()
                self.assertEqual(dialog.inputs['pixclk'].value(), 49.5)
                dialog.accept()
                self.assertTrue(dialog.result(), dialog.error.text())
                self.assertEqual(page.table.item(row, 2).text(), '75 Hz')
                doc.undo()
                self.assertFalse(doc.dirty)
                doc.redo()
                output = Path(folder) / name
                doc.save(output, rom=True)
                edited = output.read_bytes()
                self.assertEqual(len(raw), len(edited))
                allowed = {0x21}
                for key, value in dict(values, pixclk=4950).items():
                    field = record[key].entry
                    start = field['offset']
                    end = start + field['size']
                    allowed.update(range(start, end))
                    self.assertEqual(int.from_bytes(edited[start:end], 'little'), value)
                self.assertFalse({i for i, (a, b) in enumerate(zip(raw, edited)) if a != b} - allowed)
                self.assertEqual(sum(edited[:doc.data['pci_images'][0]['size']]) % 256, 0)
                reopened = EditorDocument.load(output)
                self.assertEqual(reopened.by_key[record['refresh_rate'].key].value, 75)
                self.assertEqual(reopened.by_key[record['pixclk'].key].value, 4950)

    def test_window_tabs_legacy_and_modern(self) -> None:
        window = MainWindow()
        window.show()
        self.assertTrue(window.open_path(str(ROM)))
        self.application.processEvents()
        self.assertEqual(
            [window.tabs.tabText(i) for i in range(window.tabs.count())],
            ['Overclocking', 'Registers', 'Display Timings', 'BIOS details / help'],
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
