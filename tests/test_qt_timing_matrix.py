import os
from pathlib import Path
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication, QLabel, QTableView
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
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

    def test_wheel_axes(self) -> None:
        self.load_matrix('RX580')
        self.page.resize(650, 240)
        self.page.show()
        self.addCleanup(self.page.close)
        self.app.processEvents()
        view = self.page.findChild(QTableView)
        horizontal, vertical = view.horizontalScrollBar(), view.verticalScrollBar()
        for modifier, moving, fixed in ((Qt.NoModifier, vertical, horizontal),
                                        (Qt.ShiftModifier, horizontal, vertical)):
            before = fixed.value()
            event = QWheelEvent(QPointF(20, 20), QPointF(20, 20), QPoint(), QPoint(0, -120),
                                Qt.NoButton, modifier, Qt.ScrollUpdate, False)
            QApplication.sendEvent(view.viewport(), event)
            self.assertGreater(moving.value(), 0)
            self.assertEqual(fixed.value(), before)

    def test_packed_and_decoded(self) -> None:
        model = self.load_matrix('HD6970.ATI')
        self.assertIn('MC_SEQ_RAS_TIMING', model.names)
        self.assertFalse(model.flags(model.index(0, 0)) & Qt.ItemIsEditable)
        model = self.load_matrix('RX580')
        self.assertIn('tRAS', model.names)
        index = model.index(model.frequencies.index(200000), model.names.index('tCL'))
        self.assertTrue(model.flags(index) & Qt.ItemIsEditable)
        self.assertEqual(model.headerData(index.row(), Qt.Vertical), '2000 MHz')
        self.assertEqual(model.headerData(index.column(), Qt.Horizontal), 'tCL')
        view = self.page.findChild(QTableView)
        self.assertTrue(view.horizontalHeader().font().bold())
        self.assertTrue(any(label.text() == 'Memory clock (MHz)' and label.font().bold()
                            for label in view.findChildren(QLabel)))
