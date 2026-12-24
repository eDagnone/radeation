"""Discrete firmware values use constrained editors in sheets and curve sidebars."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from pathlib import Path
import tempfile

try:
    from PySide6.QtCore import QSortFilterProxyModel, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for choice editor checks') from error
    raise

from radeation_qt.document import EditorDocument, FieldBinding, CurveSeries, PlotPoint, PlotTrace
from radeation_qt.widgets import CurveWidget, FieldModel, Spreadsheet


class ChoiceDocument:
    def __init__(self, entry) -> None:
        self.binding = FieldBinding('voltage', entry, 'Voltage', 'Memory', 'Fields', True, entry['value'])
        self.listeners = []

    def set_values(self, proposals) -> None:
        self.binding.entry['value'] = self.binding.parse(proposals['voltage'])


class FieldChoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def open_editor(self, entry) -> tuple:
        doc = ChoiceDocument(entry)
        model = FieldModel(doc, [doc.binding])
        proxy = QSortFilterProxyModel()
        proxy.setSourceModel(model)
        view = Spreadsheet()
        view.setModel(proxy)
        view.show()
        self.addCleanup(view.close)
        index = proxy.index(0, 2)
        view.setCurrentIndex(index)
        view.edit(index)
        self.app.processEvents()
        return doc, view, model, proxy, view.findChild(QComboBox)

    def test_discrete_editor_lists_only_valid_values_and_commits_keyboard_selection(self) -> None:
        doc, view, model, proxy, editor = self.open_editor(dict(
            value=850, bits=16, allowed_values=[800, 850, 950],
            choices=[dict(value=800, label='800 mV'), dict(value=850, label='850 mV'),
                     dict(value=950, label='950 mV'), dict(value=900, label='Invalid')]))
        self.assertIsNotNone(editor)
        self.assertFalse(editor.isEditable())
        self.assertEqual([editor.itemData(i) for i in range(editor.count())], [800, 850, 950])
        QTest.keyClick(editor, Qt.Key_Down)
        QTest.keyClick(editor, Qt.Key_Return)
        self.app.processEvents()
        self.assertEqual(doc.binding.value, 950)
        self.assertFalse(model.setData(model.index(0, 2), '900'))
        self.assertEqual(doc.binding.value, 950)
        self.assertIn('Expected one of', model.last_error)

    def test_choice_hints_still_allow_unlisted_numeric_values(self) -> None:
        doc, view, model, proxy, editor = self.open_editor(dict(
            value=850, bits=16, choices=[dict(value=800, label='800 mV')]))
        self.assertIsNotNone(editor)
        self.assertTrue(editor.isEditable())
        editor.lineEdit().selectAll()
        QTest.keyClicks(editor.lineEdit(), '925')
        QTest.keyClick(editor.lineEdit(), Qt.Key_Return)
        self.app.processEvents()
        self.assertEqual(doc.binding.value, 925)

    def test_discrete_parser_accepts_labels_and_reset_but_rejects_outside_subset(self) -> None:
        doc = ChoiceDocument(dict(value=850, bits=16, allowed_values=[800, 850, 950],
                                  choices=[dict(value=950, label='950 mV')]))
        self.assertEqual(doc.binding.parse('950 mV'), 950)
        self.assertEqual(doc.binding.parse(''), 850)
        with self.assertRaises(ValueError):
            doc.binding.parse(900)

    def test_original_outside_table_is_visible_and_resettable(self) -> None:
        doc, view, model, proxy, editor = self.open_editor(dict(
            value=860, bits=16, allowed_values=[875]))
        self.assertEqual(editor.currentIndex(), -1)
        self.assertIn('860', editor.placeholderText())
        self.assertEqual(doc.binding.parse(''), 860)
        self.assertTrue(model.setData(model.index(0, 2), 875))
        self.assertTrue(model.setData(model.index(0, 2), ''))
        self.assertEqual(doc.binding.value, 860)
        self.assertFalse(model.setData(model.index(0, 2), 861))

    def test_table_edit_refreshes_choices_and_survives_save_and_undo(self) -> None:
        document = EditorDocument.load(Path(__file__).resolve().parents[1]
                                       / 'bios/HD7970.XFX.3072.120715.rom')
        table = 'voltage/objects/0/lut/3/voltage_level_mv'
        consumer = 'firmware/BootUpVDDCVoltage'
        original_choices = list(document.by_key[consumer].entry['allowed_values'])
        document.set_values({table: 1030})
        self.assertIn(1030, document.by_key[consumer].entry['allowed_values'])
        self.assertNotIn(1025, document.by_key[consumer].entry['allowed_values'])
        document.set_values({consumer: 1030})
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'edited.rom'
            document.save(output, rom=True)
            self.assertEqual(EditorDocument.load(output).by_key[consumer].value, 1030)
        document.undo()
        document.undo()
        self.assertEqual(document.by_key[consumer].entry['allowed_values'], original_choices)

    def test_voltage_drag_snaps_to_supported_table_value(self) -> None:
        document = EditorDocument.load(Path(__file__).resolve().parents[1]
                                       / 'bios/RX580.Asus.8192.170328.rom')
        binding = document.by_key['firmware/BootUpVDDCIVoltage']
        series = CurveSeries('Voltage', [], 'Index', 'Voltage (mV)', index_x=True,
                             traces=[PlotTrace('VDDCI', 'right', [PlotPoint(None, binding, 0)], voltage=True)])
        widget = CurveWidget(document, series)
        widget.resize(700, 400)
        widget.show()
        self.addCleanup(widget.close)
        self.app.processEvents()
        start = widget.screen_point((0, binding.value), 'right').toPoint()
        end = widget.screen_point((0, 913), 'right').toPoint()
        QTest.mousePress(widget, Qt.LeftButton, pos=start)
        QTest.mouseMove(widget, end)
        self.app.processEvents()
        self.assertEqual(widget.preview[1], 900)
        QTest.mouseRelease(widget, Qt.LeftButton, pos=end)
        self.assertEqual(widget.last_error, '')
        self.assertEqual(binding.value, 900)


if __name__ == '__main__':
    unittest.main()
