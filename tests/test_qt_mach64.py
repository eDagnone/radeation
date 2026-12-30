import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox, QTableView
except ModuleNotFoundError:
    raise unittest.SkipTest('Qt required')

from radeation_cli import engine
from radeation_cli.precombios.mach64 import inspect_layout
from radeation_qt.app import MainWindow
from radeation_qt.curve_table import CurveTable
from radeation_qt.display import DisplayPage
from radeation_qt.document import EditorDocument
from radeation_qt.memory_pll import MemoryPllPage
from radeation_qt.vesa_editor import ModeEditor

BIOS = Path(__file__).resolve().parents[1] / 'bios'


class Mach64WindowTests(unittest.TestCase):
    def test_rage_pro_clocks_and_timings(self) -> None:
        app = QApplication.instance() or QApplication([])
        window = MainWindow()
        self.addCleanup(window.close)
        self.assertTrue(window.open_path(BIOS / 'video__mach64__ragepro_agp_113-49801-101_1998.bin'))
        self.assertEqual([window.curve_tabs.tabText(i) for i in range(window.curve_tabs.count())],
                         ['Values', 'Memory timings', 'Memory PLL'])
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

    def test_timings_of_each_memory_type(self) -> None:
        QApplication.instance() or QApplication([])
        window = MainWindow()
        self.addCleanup(window.close)
        self.assertTrue(window.open_path(BIOS / 'video__mach64__ragemobility_4.225t.bin'))
        self.assertEqual([window.curve_tabs.tabText(i) for i in range(window.curve_tabs.count())], ['Values', 'Memory timings'])
        model = window.curve_tabs.widget(1).findChild(QTableView).model()
        self.assertEqual([model.headerData(row, Qt.Orientation.Vertical) for row in range(model.rowCount())],
                         ['64-bit SDRAM or SGRAM', '32-bit SDRAM'])
        self.assertTrue(model.setData(model.index(1, model.names.index('tRP')), '1'))
        self.assertEqual([window.document.by_key[f'memory.sets.{kind}.timings.trp'].value for kind in (4, 6)], [2, 1])
        window.document.undo()  # Unsaved edits open a dialog on close.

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


class MemoryPllPageTests(unittest.TestCase):
    def setUp(self) -> None:
        QApplication.instance() or QApplication([])
        self.window = MainWindow()
        self.addCleanup(self.window.close)
        self.open('video__mach64__ragepro_agp_113-49801-101_1998.bin')
        self.page = self.window.curve_tabs.widget(2)

    def open(self, name: str) -> None:
        self.assertTrue(self.window.open_path(BIOS / name))
        self.document = self.window.document
        self.addCleanup(lambda document=self.document: setattr(document, 'saved_values', document.values()))

    def stored(self) -> tuple[int, int]:
        return tuple(self.document.by_key[key].value for key in ('boot.mclk', 'boot.mclk_divider'))

    def inputs(self) -> tuple[float, float, int, int]:
        page = self.page
        return (page.clock_input.value(), page.percent_input.value(), page.divider, page.feedback_input.value())

    def test_page_is_hidden_without_a_supported_pll_change(self) -> None:
        for name in ('video__mach64__ragelt_agp_113-55702-100.bin', 'video__mach64__rage2c_agp_113-48301-100.bin',
                     'ATI.8500.64.Hynix_011114.rom'):
            with self.subTest(name):
                self.open(name)
                tabs = self.window.curve_tabs
                self.assertNotIn('Memory PLL', [tabs.tabText(i) for i in range(tabs.count())])

    def test_inputs_follow_each_other(self) -> None:
        page = self.page
        self.assertEqual(self.inputs(), (100, 0, 2, 216))
        self.assertFalse(page.apply_button.isEnabled())
        page.clock_input.setValue(125)
        self.assertEqual(self.inputs(), (125, 25, 1, 135))
        page.percent_input.setValue(10)
        self.assertEqual(self.inputs(), (110, 10, 2, 238))
        page.percent_input.setValue(33)
        page.feedback_input.setValue(128)
        self.assertEqual(self.inputs(), (118.26, 18.3, 1, 128))
        page.divider_input.setCurrentIndex(page.divider_input.findData(2))
        page.divider_input.activated.emit(page.divider_input.currentIndex())
        page.clock_input.setValue(150)
        self.assertEqual(self.inputs(), (150, 50, 2, 324))
        self.assertFalse(page.apply_button.isEnabled())
        self.assertEqual(self.stored(), (10000, 1))

    def test_apply_matches_the_table_while_typing(self) -> None:
        page = self.page
        self.window.curve_tabs.setCurrentWidget(page)
        self.window.show()
        for field, text, clock, valid in (
                (page.clock_input, '235', 23500, True), (page.clock_input, '236', 23600, False),
                (page.clock_input, '5', 500, False), (page.clock_input, '132.5', 13250, True),
                (page.percent_input, '200', 30000, False), (page.percent_input, '-125', -2500, False),
                (page.percent_input, '-12', 8800, True), (page.feedback_input, '300', 13858, False),
                (page.feedback_input, '-220', -10163, False), (page.feedback_input, '220', 10163, True)):
            with self.subTest(text):
                self.document.set_values({'boot.mclk': 12500, 'boot.mclk_divider': 0})
                page.use_source()
                field.setFocus()
                field.selectAll()
                QTest.keyClicks(field, text)
                self.assertEqual((page.clock, page.apply_button.isEnabled()), (clock, valid))
                self.assertEqual(page.table.item(0, 1).text(), f'{clock / 100:.2f} MHz')
                QTest.mouseClick(page.apply_button, Qt.LeftButton)
                self.assertEqual(self.stored()[0], clock if valid else 12500)
                self.document.undo()
                self.assertEqual(page.clock_input.value(), page.clock / 100)

    def test_source_clock_of_zero(self) -> None:
        data = bytearray((BIOS / 'video__mach64__ragepro_agp_113-49801-101_1998.bin').read_bytes())
        for offset in inspect_layout(data)['clocks']['mclk']:
            data[offset:offset + 2] = bytes(2)
        data[-1] = (data[-1] - sum(data)) & 255
        page = MemoryPllPage(EditorDocument(engine.export_document(bytes(data))))
        self.assertFalse(page.apply_button.isEnabled())
        page.clock_input.setValue(125)
        self.assertTrue(page.apply_button.isEnabled())

    def test_apply_is_one_undo_step(self) -> None:
        self.page.clock_input.setValue(133)
        self.page.apply_button.click()
        self.assertEqual(self.stored(), (13300, 0))
        self.document.undo()
        self.assertEqual(self.stored(), (10000, 1))
        self.assertEqual(self.inputs(), (100, 0, 2, 216))
        self.document.redo()
        self.assertEqual(self.inputs(), (133, 33, 1, 144))
        self.page.source_button.click()
        self.page.apply_button.click()
        self.assertEqual(self.stored(), (10000, 1))

    def test_clock_above_the_limit_opens_the_page(self) -> None:
        table = self.window.curve_tabs.widget(0).findChild(CurveTable)
        with mock.patch.object(QMessageBox, 'warning') as warning:
            table.item(2, 1).setText('110')
            self.assertEqual((self.stored(), self.window.curve_tabs.currentIndex()), ((11000, 1), 0))
            table.item(2, 1).setText('300')
            self.assertEqual(warning.call_count, 1)
            table.item(2, 1).setText('125')
            self.assertEqual(warning.call_count, 1)
        self.assertIs(self.window.curve_tabs.currentWidget(), self.page)
        self.assertEqual(self.inputs(), (125, 25, 1, 135))
        self.assertEqual((self.stored(), table.item(2, 1).text()), ((11000, 1), '110'))
        self.page.apply_button.click()
        self.window.curve_tabs.setCurrentIndex(0)
        table.item(2, 1).setText('140')
        self.assertEqual((self.stored(), self.window.curve_tabs.currentIndex()), ((14000, 0), 0))


if __name__ == '__main__':
    unittest.main()
