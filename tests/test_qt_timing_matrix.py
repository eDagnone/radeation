import os
from pathlib import Path
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication, QTableView
    from PySide6.QtCore import Qt
except ModuleNotFoundError:
    raise unittest.SkipTest('Qt required')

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
        for prefix, rows in (('X1800XT', 4), ('R9700', 1), ('RXVega64', None),
                             ('RX5700XT', None), ('RX6700XT', None)):
            with self.subTest(prefix):
                model = self.load_matrix(prefix)
                self.assertIn('tRCDRD', model.names)
                if rows:
                    self.assertEqual(model.rowCount(), rows)

    def test_x1800_profile_edit(self) -> None:
        model = self.load_matrix('X1800XT')
        self.assertEqual(model.headerData(3, Qt.Vertical), '≥ 158')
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
