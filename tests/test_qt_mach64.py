import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication, QTableView
except ModuleNotFoundError:
    raise unittest.SkipTest('Qt required')

from radeation_qt.app import MainWindow
from radeation_qt.display import DisplayPage
from radeation_qt.document import EditorDocument
from radeation_qt.vesa_editor import ModeEditor

BIOS = Path(__file__).resolve().parents[1] / 'bios'


class Mach64WindowTests(unittest.TestCase):
    def test_rage_pro_clocks_and_timings(self) -> None:
        app = QApplication.instance() or QApplication([])
        window = MainWindow()
        self.addCleanup(window.close)
        self.assertTrue(window.open_path(BIOS / 'video__mach64__ragepro_agp_113-49801-101_1998.bin'))
        self.assertEqual([window.curve_tabs.tabText(i) for i in range(window.curve_tabs.count())],
                         ['Values', 'Memory timings'])
        window.curve_tabs.setCurrentIndex(1)
        for index in range(window.tabs.count()):
            window.tabs.setCurrentIndex(index)
            app.processEvents()
        model = window.curve_tabs.widget(1).findChild(QTableView).model()
        self.assertEqual(model.names, ['tRAS', 'tCL', 'tRP', 'tR2W', 'tRCD', 'tREFI', 'tWR'])
        document = window.document
        self.assertTrue(model.setData(model.index(0, 1), '2'))
        with self.assertRaisesRegex(ValueError, 'extended memory clock range'):
            document.set_values({'boot.mclk': 12500})
        document.set_values({'boot.mclk_divider': 'Extended, up to 235 MHz'})
        document.set_values({'boot.mclk': 12500})
        with tempfile.TemporaryDirectory() as folder:
            rom, project = Path(folder) / 'edited.rom', Path(folder) / 'edited.json'
            document.save(rom, rom=True)
            document.save(project)
            for path in (rom, project):
                loaded = EditorDocument.load(path)
                self.assertEqual({key: loaded.by_key[key].value for key in
                                  ('boot.mclk', 'boot.mclk_divider', 'memory.timings.tcl')},
                                 {'boot.mclk': 12500, 'boot.mclk_divider': 0, 'memory.timings.tcl': 2})

    def test_refresh_defaults_and_crt_modes(self) -> None:
        QApplication.instance() or QApplication([])
        for name, limit, count in (('video__mach64__ragepro_agp_113-49801-101_1998.bin', 235, 25),
                                   ('video__ati_rage128__FuryMAXX_zerostate.VBI', 250, 25),
                                   ('ATI Radeon 9700 PRO__9700PRO.VBI', 400, 30)):
            with self.subTest(name):
                document = EditorDocument.load(BIOS / name)
                page = DisplayPage(document)
                self.assertEqual((page.limit, len(page.records)), (limit, count))
                combo = page.default_table.cellWidget(2, 1)
                combo.activated.emit(combo.findText('75 Hz'))
                self.assertEqual(page.default_table.item(2, 5).text(), '78.75 MHz')
                row = next(i for i, record in enumerate(page.records.values())
                           if (record['h_active'].value, record['refresh_rate'].value if 'refresh_rate' in record else 0) == (1024, 75))
                page.table.setCurrentCell(row, 0)
                editor = ModeEditor(document, page.selected_record(), page.limit)
                self.assertFalse(editor.inputs['h_active'].isEnabled())
                editor.inputs['h_total'].setValue(1301)
                editor.accept()
                self.assertIn('divisible by 8', editor.error.text())
                editor.inputs['h_total'].setValue(1344)
                editor.calculate.click()
                editor.accept()
                self.assertTrue(editor.result(), editor.error.text())
                # The default selects this record, so its row shows the new timing.
                self.assertEqual(page.default_table.item(2, 5).text(), '80.64 MHz')
                self.assertEqual(page.table.item(row, 4).text(), '1344 × 800')
                document.undo()
                document.undo()
                self.assertFalse(document.dirty)

    def test_crt_modes_without_refresh_defaults(self) -> None:
        QApplication.instance() or QApplication([])
        page = DisplayPage(EditorDocument.load(BIOS / 'ATI Radeon X550__ATI Radeon X550.rom'))
        self.assertEqual((page.limit, len(page.records)), (400, 30))
        page.table.setCurrentCell(0, 0)
        self.assertTrue(page.edit.isEnabled())
        # The BIOS does not use the 400x600 record.
        page.table.setCurrentCell(25, 0)
        self.assertFalse(page.edit.isEnabled())


if __name__ == '__main__':
    unittest.main()
