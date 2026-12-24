"""Early ATI clocks in the real Qt editor."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for early ATI graph checks') from error
    raise

from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument
from radeation_qt.widgets import CurveWidget, FieldModel, Spreadsheet

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ('X1800XT.PowerColor.256.051123.rom', 'PowerPlay clock states',
     [[600, 625], [700, 750]], 'powerplay.0.sclk'),
    ('X550.RV370.256.050809.rom', 'Boot clocks', [[400], [250]], 'boot.sclk'),
    ('R9700.R300.021024.rom', 'Boot clocks', [[276.75], [270]], 'boot.sclk'),
)


class EarlyAtiGraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_numeric_timing_and_tv_cells_accept_integer_edits(self) -> None:
        for filename, *_ in CASES:
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as folder:
                window = MainWindow()
                self.assertTrue(window.open_path(str(ROOT / 'bios' / filename)))
                window.show()
                self.app.processEvents()
                timing_keys = [binding.key for binding in window.document.bindings
                               if binding.key.startswith(('memory.timings.', 'memory.profiles.'))]
                for key in timing_keys:
                    self.assertNotIn('choices', window.document.by_key[key].entry)
                timing = ('memory.profiles.2.timings.tcl' if filename.startswith('X1800')
                          else 'memory.timings.twl')
                checks = [('Memory timings', timing, (0, 1, 2, (1 << window.document.by_key[timing].entry['bits']) - 1))]
                if not filename.startswith('X1800'):
                    checks.append(('Other fields', 'tv.standard', (0, 1, 2, 8)))
                for title, key, values in checks:
                    tab = next(i for i in range(window.register_tabs.count()) if window.register_tabs.tabText(i) == title)
                    window.tabs.setCurrentWidget(window.register_tabs)
                    window.register_tabs.setCurrentIndex(tab)
                    table = window.register_tabs.widget(tab).findChild(Spreadsheet)
                    proxy, model = table.model(), table.model().sourceModel()
                    row = next(i for i, binding in enumerate(model.bindings) if binding.key == key)
                    index = model.index(row, 2)
                    for value in values:
                        displayed = model.data(index, Qt.DisplayRole)
                        self.assertEqual(displayed, str(window.document.by_key[key].value))
                        target = proxy.mapFromSource(index)
                        table.scrollTo(target)
                        table.setCurrentIndex(target)
                        table.edit(target)
                        self.app.processEvents()
                        editor = table.findChild(QLineEdit)
                        self.assertIsNotNone(editor)
                        editor.selectAll()
                        QTest.keyClicks(editor, str(value))
                        QTest.keyClick(editor, Qt.Key_Return)
                        self.app.processEvents()
                        self.assertEqual(window.document.by_key[key].value, value)
                        self.assertEqual(model.data(index, Qt.DisplayRole), str(value))
                    for invalid in ('0.5', '-1', str(values[-1] + 1)):
                        self.assertFalse(FieldModel.setData(model, index, invalid), invalid)
                        self.assertEqual(window.document.by_key[key].value, values[-1])
                    description = model.data(model.index(row, 5), Qt.DisplayRole)
                    self.assertIn('encoding', window.document.by_key[key].unit)
                    if key == 'tv.standard':
                        self.assertIn('1=', description)
                    else:
                        cycles = '(value + 2)' if filename.startswith('X1800') else '(value / 2)'
                        self.assertIn(f'time_seconds = {cycles} / MCLK_Hz. Conversion unverified.',
                                      description)
                output = Path(folder) / 'numeric.rom'
                window.document.save(output, rom=True)
                reopened = EditorDocument.load(output)
                for _, key, values in checks:
                    self.assertEqual(reopened.by_key[key].value, values[-1])
                window.close()

    def test_device_fields_edit_through_table_save_and_reopen(self) -> None:
        for (filename, *_), device_id in zip(CASES, (0x7101, 0x5b62, 0x4e44)):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as folder:
                window = MainWindow()
                self.assertTrue(window.open_path(str(ROOT / 'bios' / filename)))
                page = next(window.register_tabs.widget(i) for i in range(window.register_tabs.count())
                            if window.register_tabs.tabText(i) == 'Other fields')
                model = page.findChild(Spreadsheet).model().sourceModel()
                edits = {'pci.device_id': device_id, 'pci.subsystem_id': 0x1234,
                         'pci.subsystem_vendor_id': 0x4321}
                for key, value in edits.items():
                    row = next(i for i, binding in enumerate(model.bindings) if binding.key == key)
                    before = window.document.by_key[key].value
                    self.assertTrue(model.setData(model.index(row, 2), hex(value)), model.last_error)
                    window.document.undo()
                    self.assertEqual(window.document.by_key[key].value, before)
                    window.document.redo()
                output = Path(folder) / 'identity.rom'
                window.document.save(output, rom=True)
                reopened = EditorDocument.load(output)
                for key, value in edits.items():
                    self.assertEqual(reopened.by_key[key].value, value)
                self.assertTrue(reopened.by_key['boot.sclk'].editable)
                window.close()

    def test_memory_and_features_edit_undo_save_and_reopen(self) -> None:
        for filename, *_ in CASES:
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as folder:
                window = MainWindow()
                self.assertTrue(window.open_path(str(ROOT / 'bios' / filename)))
                bindings = window.document.bindings
                for binding in bindings:
                    if binding.key.startswith('memory.'):
                        self.assertEqual(binding.category, 'Memory timings')
                    elif binding.key.startswith(('features.', 'tv.')):
                        self.assertEqual(binding.category, 'Other fields')
                memory = ('memory.profiles.2.timings.tcl'
                          if filename.startswith('X1800') else 'memory.timings.tcl')
                edits = {memory: window.document.by_key[memory].value + 1,
                         'features.tv_enabled': 0}
                for title in ('Memory timings', 'Other fields'):
                    page = next(window.register_tabs.widget(i) for i in range(window.register_tabs.count())
                                if window.register_tabs.tabText(i) == title)
                    model = page.findChild(Spreadsheet).model().sourceModel()
                    for key, value in edits.items():
                        if window.document.by_key[key].category != title:
                            continue
                        row = next(i for i, binding in enumerate(model.bindings) if binding.key == key)
                        index = model.index(row, 2)
                        before = window.document.by_key[key].value
                        displayed = model.data(index, Qt.EditRole)
                        self.assertTrue(model.setData(index, displayed), model.last_error)
                        self.assertEqual(window.document.by_key[key].value, before)
                        entry = window.document.by_key[key].entry
                        text = next((choice['label'] for choice in entry.get('choices', []) if choice['value'] == value), str(value))
                        self.assertTrue(model.setData(index, text), model.last_error)
                        self.assertEqual(window.document.by_key[key].value, value)
                        self.assertEqual(model.data(index, Qt.DisplayRole), text)
                        window.document.undo()
                        self.assertEqual(window.document.by_key[key].value, before)
                        window.document.redo()
                output = Path(folder) / 'memory-features.rom'
                window.document.save(output, rom=True)
                reopened = EditorDocument.load(output)
                for key, value in edits.items():
                    self.assertEqual(reopened.by_key[key].value, value)
                window.close()

    def test_graphs_draw_edit_undo_and_save(self) -> None:
        for filename, title, expected, key in CASES:
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as folder:
                window = MainWindow()
                self.assertTrue(window.open_path(str(ROOT / 'bios' / filename)))
                index = next(i for i in range(window.curve_tabs.count())
                             if window.curve_tabs.tabText(i) == title)
                window.curve_tabs.setCurrentIndex(index)
                window.show()
                self.app.processEvents()
                graph = window.curve_tabs.widget(index).findChild(CurveWidget)
                self.assertTrue(graph.isVisible())
                self.assertFalse(graph.grab().isNull())
                traces = graph.series.plot_traces()
                self.assertEqual([[p[1] for p in graph.trace_points(trace)] for trace in traces], expected)
                binding = window.document.by_key[key]
                before = binding.value
                start = graph.screen_point(graph.trace_points(traces[0])[0]).toPoint()
                QTest.mousePress(graph, Qt.LeftButton, pos=start)
                QTest.mouseMove(graph, start + QPoint(0, -12))
                QTest.mouseRelease(graph, Qt.LeftButton, pos=start + QPoint(0, -12))
                self.assertGreater(binding.value, before, graph.last_error)
                changed = binding.value
                window.document.undo()
                self.assertEqual(binding.value, before)
                window.document.redo()
                output = Path(folder) / 'edited.rom'
                window.document.save(output, rom=True)
                reopened = EditorDocument.load(output)
                if key == 'boot.sclk':
                    expected_rom = window.document.data['bios']['clock_control']
                    reference = reopened.data['bios']['clock']
                    data = output.read_bytes()
                    feedback = data[expected_rom['ref_fb'] + 2]
                    refclock = int.from_bytes(data[reference + 14:reference + 16], 'little')
                    expected_clock = ((feedback * refclock // 4 + 25) // 50) * 50
                    self.assertEqual(reopened.by_key[key].value, expected_clock)
                    self.assertGreater(expected_clock, before)
                else:
                    self.assertEqual(reopened.by_key[key].value, changed)
                window.close()
                self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
