"""Real Qt fan editing uses decoded units and preserves old documents."""
import copy
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for early fan checks') from error
    raise

from radeation_cli import engine
from radeation_qt.curve_table import CurveTable
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument
from radeation_qt.widgets import Spreadsheet

ROOT = Path(__file__).resolve().parents[1]


class EarlyFanQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_lm63_table_units_edit_undo_save_and_reopen(self) -> None:
        window = MainWindow()
        try:
            self.assertTrue(window.open_path(str(ROOT / 'bios/X1800XT.PowerColor.256.051123.rom')))
            window.show()
            self.app.processEvents()
            table = next(t for t in window.findChildren(CurveTable) if t.series.title == 'Fan temperature / PWM')
            self.assertTrue(table.isVisible())
            points = [(int(table.item(1, c).text()), int(table.item(2, c).text()))
                      for c in range(1, table.columnCount(), 2)]
            self.assertEqual(points, [(0, 23), (55, 27), (65, 32), (75, 36),
                                      (80, 45), (91, 59), (95, 68), (98, 100)])
            doc = window.document
            self.assertFalse(doc.by_key['features.fan.0.temperature'].editable)
            for key, value in (('features.fan.2.duty', 50), ('features.fan.hysteresis', 5)):
                binding = doc.by_key[key]
                if key.endswith('duty'):
                    table.item(2, 5).setText(str(value))
                else:
                    doc.set_values({key: value})
                doc.undo()
                self.assertNotEqual(binding.value, value)
                doc.redo()
                self.assertEqual(binding.value, value)
            table.item(1, 7).setText('76')
            temperature = doc.by_key['features.fan.3.temperature'].value
            self.assertGreater(temperature, 75)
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
