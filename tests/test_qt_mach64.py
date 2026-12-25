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
from radeation_qt.document import EditorDocument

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


if __name__ == '__main__':
    unittest.main()
