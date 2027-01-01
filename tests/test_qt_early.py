import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QLabel, QTableView
except ModuleNotFoundError:
    raise unittest.SkipTest('Qt required')

from radeation_cli.precombios import early
from radeation_qt.app import MainWindow
from radeation_qt.curve_table import CurveTable
from radeation_qt.display import DisplayPage
from radeation_qt.document import EditorDocument
from radeation_qt.vesa_editor import ModeEditor
from tests.test_early import BIOS, EGA, GX, HALVES, MACH32, WINDOW, WONDER


class EarlyWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = QApplication.instance() or QApplication([])

    def open(self, name: str) -> MainWindow:
        window = MainWindow()
        self.addCleanup(window.close)
        self.assertTrue(window.open_path(BIOS / name))
        for index in range(window.tabs.count()):
            window.tabs.setCurrentIndex(index)
            self.app.processEvents()
        return window

    def test_gx_clocks(self) -> None:
        window = self.open(GX)
        tables = window.curve_tabs.widget(0).findChildren(CurveTable)
        self.assertEqual([table.item(row, 0).text() for table in tables for row in range(1, table.rowCount())],
                         ['Memory frequency with VRAM (MHz)', 'Memory frequency with DRAM (MHz)', 'Pixel clock (MHz)'])
        tables[0].item(1, 1).setText('50')
        tables[1].item(1, 1).setText('51')
        document = window.document
        self.assertEqual((document.by_key['boot.mclk_vram'].value, document.by_key['pll.source.0'].value), (5000, 5100))
        # The clocks of the modes follow the source.
        changed = {binding.key.rsplit('.', 1)[1] for binding, _, _ in document.changes()}
        self.assertEqual(changed, {'mclk_vram', '0', 'pixclk'})
        document.undo()
        document.undo()
        self.assertFalse(document.dirty)

    def test_264ct_clocks(self) -> None:
        window = self.open('ATI Mach64 (PCI) (113-32103-102) (1995-08-03) (MX27C512).bin')
        window.document.set_values({'boot.mclk': 6000})
        self.assertEqual(window.document.by_key['boot.sclk'].value, 6000)
        window.document.undo()

    def test_mach32_timings(self) -> None:
        window = self.open(MACH32)
        self.assertEqual([window.curve_tabs.tabText(i) for i in range(window.curve_tabs.count())], ['Memory timings'])
        model = window.curve_tabs.widget(0).findChild(QTableView).model()
        self.assertEqual([model.headerData(row, Qt.Orientation.Vertical) for row in range(model.rowCount())],
                         ['256Kx4 DRAM', '256Kx4 VRAM', '256Kx16 VRAM', '256Kx16 DRAM'])

    def test_display_only_cards(self) -> None:
        for name, note in ((WONDER, 'does not set the memory clock'), (WINDOW[0], 'lacks some pages'),
                           (EGA[0], 'does not set the memory clock'),
                           ('ATI 8514 Ultra (113-01113-140) (1991-11-11).bin', 'in an EEPROM')):
            window = self.open(name)
            self.assertFalse(window.tabs.isTabEnabled(0))
            page = DisplayPage(window.document)
            self.assertTrue(any(note in label.text() for label in page.findChildren(QLabel)))

    def test_mode_editor(self) -> None:
        document = EditorDocument.load(BIOS / WONDER)
        page = DisplayPage(document)
        row = next(row for row in range(page.table.rowCount()) if page.table.item(row, 0).text() == '0x12')
        self.assertEqual([page.table.item(row, column).text() for column in range(1, 4)], ['640 × 480', '60 Hz', '25.18 MHz'])
        self.assertIn('—', {page.table.item(at, 0).text() for at in range(page.table.rowCount())})
        page.table.setCurrentCell(row, 0)
        editor = ModeEditor(document, page.selected_record(), page.limit)
        clocks = editor.inputs['clock_select']
        clocks.setCurrentIndex(clocks.findText('32.00 MHz (32.00 MHz source 9)'))
        self.assertEqual(editor.inputs['pixclk'].value(), 32)
        for key, value in (('h_total', 832), ('v_total', 520)):
            editor.inputs[key].setValue(value)
        self.assertIn('73.96 Hz', editor.preview.text())
        editor.accept()
        self.assertEqual(editor.error.text(), '')
        self.assertEqual([page.table.item(row, column).text() for column in range(2, 5)], ['74 Hz', '32.00 MHz', '832 × 520'])
        document.undo()
        self.assertFalse(document.dirty)

    def test_ega_mode_editor(self) -> None:
        """The horizontal sync pulse of EGA modes can end in the next line."""
        document = EditorDocument.load(BIOS / EGA[0])
        page = DisplayPage(document)
        self.assertEqual([page.table.item(2, column).text() for column in range(5)],
                         ['0x02', '640 × 200', '60 Hz', '14.32 MHz', '912 × 262'])
        page.table.setCurrentCell(2, 0)
        for start, message in ((824, ''), (888, 'Sync must'), (912, 'Sync must')):
            editor = ModeEditor(document, page.selected_record(), page.limit)
            editor.inputs['h_sync_start'].setValue(start)
            editor.inputs['h_sync_width'].setValue(136)
            editor.accept()
            self.assertTrue(editor.error.text().startswith(message) and bool(editor.error.text()) == bool(message),
                            (start, editor.error.text()))

    def test_halves(self) -> None:
        document = EditorDocument.load(BIOS / HALVES[1])
        document.set_values({'memory.sets.1.timings.trc': 1})
        with tempfile.TemporaryDirectory() as folder:
            files = document.save(Path(folder) / 'edited.rom', rom=True)
            self.assertEqual([path.name for path in files], ['edited-even.rom', 'edited-odd.rom'])
            data = early.join(*(path.read_bytes() for path in files))
            loaded = EditorDocument.load(files[0])
            self.assertEqual((loaded.build(), loaded.by_key['memory.sets.1.timings.trc'].value), (data, 1))
            # A failed export must not leave one half behind.
            files[0].unlink()
            with self.assertRaises(FileExistsError):
                document.save(Path(folder) / 'edited.rom', rom=True)
            self.assertEqual([path.name for path in Path(folder).iterdir()], ['edited-odd.rom'])
            project = document.save(Path(folder) / 'edited.json')
            self.assertEqual(EditorDocument.load(project[0]).build(), data)


if __name__ == '__main__':
    unittest.main()
