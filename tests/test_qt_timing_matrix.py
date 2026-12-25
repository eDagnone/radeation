import os
from pathlib import Path
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication, QTableView
    from PySide6.QtCore import Qt
except ModuleNotFoundError:
    raise unittest.SkipTest('Qt required')

from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument
from radeation_qt.timing_matrix import timing_page


class TimingMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def load_matrix(self, prefix):
        path = next((Path(__file__).resolve().parents[1] / 'bios').glob(prefix + '*'))
        self.doc = EditorDocument.load(path)
        self.page = timing_page(self.doc)
        return self.page.findChild(QTableView).model()

    def test_shared_threshold_transaction(self) -> None:
        model = self.load_matrix('HD5870.Asus.1024')
        index = model.index(model.frequencies.index(90000), model.names.index('tRAS'))
        fields = model.targets(index)
        self.assertGreater(len(fields), 1)
        before = self.doc.values()
        value = fields[0].value + 1
        self.assertTrue(model.setData(index, str(value)))
        self.assertEqual({f.value for f in fields}, {value})
        for (name, clock), others in model.cells.items():
            if name == 'tRAS' and clock != 90000:
                for field in others:
                    self.assertEqual(field.value, before[field.key])
        self.doc.undo()
        self.assertEqual(self.doc.values(), before)

    def test_every_timing_layout_has_a_matrix(self) -> None:
        for prefix, rows in (('ati-radeon-7200', 1), ('ATI.8500.', 1), ('R9700', 1), ('ATI Radeon 9800', 1),
                             ('ATI Radeon X550__ATI', 1), ('ATI Radeon X700', 4), ('ATI Radeon X800 GTO', 6),
                             ('6288', 17), ('ATI Radeon X1300 LE', 20), ('ATI Radeon X1600', 18), ('X1800XT', 16),
                             ('ATI Radeon X1800 GTO', 16), ('ATI Radeon X1950 Pro', 12), ('ATI Radeon X1950 XT', 16),
                             ('HD2400', 6), ('ATI Radeon HD 4870', 4), ('ATI Radeon HD 5770', 12),
                             ('RXVega64', None), ('RX5700XT', None), ('RX6700XT', None), ('RX7700XT', 19),
                             ('RX9070XT', 19)):
            with self.subTest(prefix):
                model = self.load_matrix(prefix)
                self.assertIn('tRP' if prefix != 'RXVega64' and prefix != 'RX5700XT' else 'tRCDRD', model.names)
                if rows:
                    self.assertEqual(model.rowCount(), rows)

    def test_window_opens_and_edits_timings_without_other_overclocking_data(self) -> None:
        for prefix in ('6288', 'ATI Radeon X550__ATI', 'ATI Radeon X700', 'ATI Radeon X800 GTO',
                       'ATI Radeon X1300 LE', 'ATI Radeon X1800 GTO', 'ATI Radeon X1950 XT'):
            with self.subTest(prefix):
                window = MainWindow()
                self.addCleanup(window.close)
                path = next((Path(__file__).resolve().parents[1] / 'bios').glob(prefix + '*'))
                self.assertTrue(window.open_path(path))
                self.assertTrue(window.tabs.isTabEnabled(0))
                self.assertEqual(window.tabs.currentIndex(), 0)
                self.assertEqual(window.curve_tabs.tabText(0), 'Memory timings')
                model = window.curve_tabs.widget(0).findChild(QTableView).model()
                index = model.index(0, model.names.index('tRP'))
                before = window.document.values()
                keys = {field.key for field in model.targets(index)}
                self.assertTrue(model.setData(index, str(model.targets(index)[0].value ^ 1)))
                self.assertEqual({k for k, v in window.document.values().items() if v != before[k]}, keys)
                window.document.undo()  # Closing an edited document asks to save it.

    def test_shared_immediate_fills_every_row_that_uses_it(self) -> None:
        model = self.load_matrix('ATI Radeon X700__x700')
        column = model.names.index('tWL')
        self.assertEqual([model.headerData(row, Qt.Vertical) for row in range(4)],
                         ['strap 0', 'strap 1', 'strap 2', 'strap 3'])
        first, second, third, _ = (model.targets(model.index(row, column)) for row in range(4))
        self.assertEqual(first, third)
        self.assertNotEqual(first, second)

    def test_x1800_profile_edit(self) -> None:
        model = self.load_matrix('X1800XT')
        self.assertEqual(model.headerData(3, Qt.Vertical), 'Samsung/Micron, > 711 MHz')
        self.assertEqual(model.headerData(4, Qt.Vertical), 'Qimonda, ≤ 495 MHz')
        index = model.index(3, model.names.index('tCL'))
        before = self.doc.values()
        self.assertTrue(model.setData(index, str(model.targets(index)[0].value - 1)))
        changed = {k for k, v in self.doc.values().items() if v != before[k]}
        self.assertEqual(changed, {'memory.profiles.3.timings.tcl'})

    def test_gcn_multi_block_mixed_values(self) -> None:
        model = self.load_matrix("HD7970")
        name, clock = next(key for key, fields in model.cells.items()
                           if len({f.value for f in fields}) > 1)
        index = model.index(model.frequencies.index(clock), model.names.index(name))
        fields = sorted(model.targets(index), key=lambda field: field.key.casefold())
        expected = '/'.join(str(field.value) for field in fields)
        self.assertEqual(index.data(), expected)
        self.assertEqual(index.data(Qt.EditRole), '')
        value = model.targets(index)[0].value
        self.assertTrue(model.setData(index, str(value)))
        self.assertEqual(index.data(), str(value))
        self.doc.undo()
        self.assertEqual(index.data(), expected)
