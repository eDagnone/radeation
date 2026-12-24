"""Real Qt fan editing uses decoded units and preserves old documents."""
import copy
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for early fan checks') from error
    raise

from radeation_cli import engine
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument
from radeation_qt.widgets import CurveValueModel, CurveWidget, Spreadsheet

ROOT = Path(__file__).resolve().parents[1]


class EarlyFanQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_lm63_graph_units_sidebar_drag_undo_save_and_reopen(self) -> None:
        window = MainWindow()
        try:
            self.assertTrue(window.open_path(str(ROOT / 'bios/X1800XT.PowerColor.256.051123.rom')))
            tab = next(i for i in range(window.curve_tabs.count())
                       if window.curve_tabs.tabText(i) == 'Fan temperature / PWM')
            window.curve_tabs.setCurrentIndex(tab)
            window.show()
            self.app.processEvents()
            graph = window.curve_tabs.widget(tab).findChild(CurveWidget)
            self.assertTrue(graph.isVisible())
            self.assertFalse(graph.grab().isNull())
            self.assertEqual(graph.axis_labels(), {'left': 'Fan duty (%)'})
            points = graph.trace_points(graph.series.plot_traces()[0])
            self.assertEqual(points, [(0, 23), (55, 27), (65, 32), (75, 36),
                                      (80, 45), (91, 59), (95, 68), (98, 100)])
            self.assertEqual((graph.series.x_scale, graph.series.y_scale), (1, 1))
            doc = window.document
            self.assertFalse(doc.by_key['features.fan.0.temperature'].editable)
            model = CurveValueModel(doc, graph.series)
            self.assertEqual(len(model.bindings), 20)
            for key, value in (('features.fan.2.duty', 50), ('features.fan.hysteresis', 5)):
                binding = doc.by_key[key]
                row = model.bindings.index(binding)
                self.assertIn(binding.entry['description'], model.data(model.index(row, 0), Qt.ToolTipRole))
                self.assertTrue(model.setData(model.index(row, 1), str(value)))
                doc.undo()
                self.assertNotEqual(binding.value, value)
                doc.redo()
                self.assertEqual(binding.value, value)
            trace = graph.series.plot_traces()[0]
            start = graph.screen_point(graph.trace_points(trace)[3]).toPoint()
            QTest.mousePress(graph, Qt.LeftButton, pos=start)
            QTest.mouseMove(graph, start + QPoint(12, 0))
            QTest.mouseRelease(graph, Qt.LeftButton, pos=start + QPoint(12, 0))
            temperature = doc.by_key['features.fan.3.temperature'].value
            self.assertGreater(temperature, 75, graph.last_error)
            doc.undo()
            self.assertEqual(doc.by_key['features.fan.3.temperature'].value, 75)
            doc.redo()
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'fan.rom'
                doc.save(path, rom=True)
                reopened = EditorDocument.load(path)
                self.assertEqual(reopened.by_key['features.fan.2.duty'].value, 50)
                self.assertEqual(reopened.by_key['features.fan.hysteresis'].value, 5)
                self.assertEqual(reopened.by_key['features.fan.3.temperature'].value, temperature)
                self.assertEqual(reopened.by_key['features.fan.0.temperature'].value, 0)
        finally:
            window.close()

    def test_internal_fan_fields_are_numeric_and_keep_raw_pwm_units(self) -> None:
        window = MainWindow()
        try:
            self.assertTrue(window.open_path(str(ROOT / 'bios/HD2400.268120.rom')))
            window.show()
            self.app.processEvents()
            page = next(window.register_tabs.widget(i) for i in range(window.register_tabs.count())
                        if window.register_tabs.tabText(i) == 'PowerPlay')
            model = page.findChild(Spreadsheet).model().sourceModel()
            fields = [binding for binding in model.bindings
                      if binding.entry.get('source', {}).get('kind') == 'command'
                      and binding.entry['source']['index'] == 57]
            self.assertEqual(len(fields), 29)
            edits = {}
            for relative, low, value in ((0xc4, 0, 70), (0x47, 8, 7), (0x47, 11, 7)):
                binding = next(binding for binding in fields if
                               (binding.entry['source']['relative'], binding.entry['source']['low']) == (relative, low))
                self.assertEqual(binding.entry['choices'], [])
                row = model.bindings.index(binding)
                self.assertTrue(model.setData(model.index(row, 2), str(value)), model.last_error)
                edits[binding.key] = value
                if relative == 0xc4:
                    self.assertEqual(binding.unit, 'PWM counts')
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'raw-fan.rom'
                window.document.save(path, rom=True)
                reopened = EditorDocument.load(path)
                for key, value in edits.items():
                    self.assertEqual(reopened.by_key[key].value, value)
        finally:
            window.close()

    def test_previous_rabit_export_upgrades_before_further_edits(self) -> None:
        old = engine.export_document((ROOT / 'bios/X1800XT.PowerColor.256.051123.rom').read_bytes())
        old.pop('decompiler')
        added = {'firmware.max_memory_clock', 'features.fan.hysteresis',
                 'features.fan.spinup_time', 'features.fan.spinup_duty',
                 'features.fan.fast_tach_spinup'}
        old['fields'] = json.loads((ROOT / 'tests/fixtures/x1800-previous-fields.json').read_text())
        field = next(field for field in old['fields'] if field['path'] == 'features.fan.2.temperature')
        field['value'] = 67
        document = EditorDocument(old)
        self.assertTrue(added.issubset(document.by_key))
        self.assertEqual(document.by_key['features.fan.2.temperature'].value, 67)
        document.set_values({'features.fan.hysteresis': 5})
        output = engine.import_document(document.data)
        reopened = EditorDocument(engine.export_document(output))
        self.assertEqual(reopened.by_key['features.fan.hysteresis'].value, 5)
        self.assertEqual(reopened.by_key['features.fan.2.temperature'].value, 67)
        for key in ('name', 'description', 'offset'):
            forged = copy.deepcopy(old)
            field = next(field for field in forged['fields'] if field['path'] == 'features.fan.2.duty')
            field[key] = field[key] + 1 if key == 'offset' else field[key] + ' changed'
            with self.subTest(key=key), self.assertRaises(ValueError):
                EditorDocument(forged)


if __name__ == '__main__':
    unittest.main()
