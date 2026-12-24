import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for shared clock checks') from error
    raise

from radeation_cli import engine
from tests.qt_edit_assertions import automatic_edit_offsets
from radeation_cli.binary import BiosError, Image
from radeation_qt.clock_editor import ClockEditDialog
from radeation_qt.document import EditorDocument, curves
from radeation_qt.widgets import CurveValueModel, CurveWidget, FieldModel

ROOT = Path(__file__).resolve().parents[1]


def consumer_values(document, field):
    sections = document.data['powerplay']['sections']
    clocks = sections['clocks']['records']
    values = {}
    for section in ('states', 'vce_states'):
        for number, row in enumerate(sections.get(section, {}).get('records', [])):
            for name, entry in row['fields'].items():
                if name.startswith('ClockInfoIndex'):
                    index = entry['value'] & 0x3f if section == 'vce_states' else entry['value']
                    values[(section, number, name)] = (index, clocks[index]['fields'][field]['value'])
    return values


class SharedClockRecordsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def assert_byte_scope(self, original, output, document, keys) -> None:
        table = Image(original).table('data', 15)
        allowed = {0x21} | automatic_edit_offsets(document, original)
        for key in keys:
            entry = document.by_key[key].entry
            offset = table['offset'] + entry['offset']
            allowed.update(range(offset, offset + (entry['bits'] + 7) // 8))
        self.assertEqual(len(original), len(output))
        diff = {i for i, (before, after) in enumerate(zip(original, output)) if before != after}
        self.assertTrue(diff)
        self.assertFalse(diff - allowed)

    def test_generated_dependency_keeps_request_history_and_direct_edit_origin(self) -> None:
        document = EditorDocument.load(ROOT / 'bios/HD7770.Asus.2048.130410.rom')
        source = 'pp/clocks/0/EngineClock'
        dependency = document.by_key['pp/vddc_sclk_dependency/2/Clock']
        original = dependency.entry['value']
        document.set_values({source: 110000})
        self.assertEqual(dependency.value, 110000)
        self.assertEqual(dependency.entry['value'], original)
        self.assertTrue(dependency.automatically_changed)
        before = (copy.deepcopy(document.data), document.values(), len(document.undo_stack))
        with self.assertRaises(BiosError):
            document.set_values({dependency.key: original - 1})
        self.assertEqual((document.data, document.values(), len(document.undo_stack)), before)
        with patch('radeation_qt.document.engine.export_document', side_effect=ValueError('Preview failed')):
            with self.assertRaisesRegex(ValueError, 'Preview failed'):
                document.set_values({dependency.key: 120000})
        self.assertEqual((document.data, document.values(), len(document.undo_stack)), before)

        with patch.object(document, '_automatic_values', wraps=document._automatic_values) as automatic:
            self.assertTrue(document.set_values({dependency.key: dependency.value}))
            automatic.assert_not_called()
        self.assertEqual(dependency.entry['value'], 110000)
        self.assertFalse(dependency.automatically_changed)
        document.undo()
        self.assertEqual(dependency.entry['value'], original)
        self.assertEqual(dependency.value, 110000)
        self.assertTrue(dependency.automatically_changed)
        document.redo()
        self.assertFalse(dependency.automatically_changed)
        document.undo()
        document.set_values({source: ''})
        self.assertEqual(dependency.value, original)
        self.assertFalse(dependency.automatically_changed)
        document.undo()
        document.set_values({dependency.key: 120000})
        self.assertEqual(dependency.value, 120000)
        self.assertFalse(dependency.automatically_changed)
        document.set_values({source: ''})
        self.assertEqual(dependency.value, 120000)
        document.set_values({dependency.key: ''})
        self.assertEqual(dependency.value, original)

    def test_drag_updates_every_reference_without_editing_equal_records(self) -> None:
        cases = (
            ('HD7770.Asus.2048.130410.rom', 'Core frequency', 'EngineClock', 0),
            ('HD7770.Asus.2048.130410.rom', 'Core frequency', 'EngineClock', 2),
            ('HD7770.Asus.2048.130410.rom', 'Memory frequency', 'MemoryClock', 5),
            ('HD7770.Asus.2048.130410.rom', 'VDDC', 'VDDC', 2),
            ('HD7770.Asus.2048.130410.rom', 'VDDCI', 'VDDCI', 0),
            ('HD3450.Asus.512.080905.rom', 'Memory frequency', 'MemoryClock', 0),
        )
        for filename, label, field, index in cases:
            with self.subTest(rom=filename, trace=label, record=index), tempfile.TemporaryDirectory() as folder:
                path = ROOT / 'bios' / filename
                document = EditorDocument.load(path)
                original = path.read_bytes()
                before = document.values()
                uses = consumer_values(document, field)
                self.assertGreater(sum(record == index for record, _ in uses.values()), 1)
                key = f'pp/clocks/{index}/{field}'
                binding = document.by_key[key]
                graph = CurveWidget(document, curves(document)[0])
                self.addCleanup(graph.close)
                graph.resize(1200, 800)
                graph.show()
                self.app.processEvents()
                raw = FieldModel(document, [binding])
                sidebar = CurveValueModel(document, graph.series)
                trace = next(t for t in graph.series.traces if t.label == label)
                start = graph.screen_point(graph.trace_points(trace)[index], trace.axis).toPoint()
                QTest.mousePress(graph, Qt.LeftButton, pos=start)
                QTest.mouseMove(graph, start - QPoint(0, 25))
                self.assertEqual(document.values(), before)
                QTest.mouseRelease(graph, Qt.LeftButton, pos=start - QPoint(0, 25))
                changed = binding.value
                self.assertGreater(changed, before[key], graph.last_error)
                self.assertEqual({b.key for b in document.bindings if b.editable and not b.automatically_changed and b.value != before[b.key]}, {key})
                self.assertEqual(raw.data(raw.index(0, 2)), str(changed))
                self.assertEqual(sidebar.data(sidebar.index(sidebar.bindings.index(binding), 1)), str(changed))
                expected = {use: (record, changed if record == index else value)
                            for use, (record, value) in uses.items()}
                self.assertEqual(consumer_values(document, field), expected)
                if filename == 'HD7770.Asus.2048.130410.rom' and field == 'EngineClock' and index == 0:
                    dependency = document.by_key['pp/vddc_sclk_dependency/2/Clock']
                    self.assertEqual(dependency.value, changed)
                    self.assertTrue(dependency.automatically_changed)
                output = engine.import_document(document.data)
                self.assert_byte_scope(original, output, document, [key])
                document.undo()
                self.assertEqual(consumer_values(document, field), uses)
                self.assertEqual(engine.import_document(document.data), original)
                document.redo()
                self.assertEqual(engine.import_document(document.data), output)
                for suffix, rom in (('json', False), ('rom', True)):
                    saved = Path(folder) / f'edited.{suffix}'
                    document.save(saved, rom=rom)
                    reopened = EditorDocument.load(saved)
                    self.assertEqual(consumer_values(reopened, field), expected)
                    self.assertEqual(engine.import_document(reopened.data), output)
                    for generated in document.bindings:
                        if generated.key.startswith('pp/vddc_sclk_dependency/'):
                            self.assertEqual(reopened.by_key[generated.key].value, generated.value)
                graph.close()

    def test_dialog_applies_only_checked_shared_thresholds(self) -> None:
        path = ROOT / 'bios/HD7770.Asus.2048.130410.rom'
        document = EditorDocument.load(path)
        before = document.values()
        dialog = ClockEditDialog(document, 0)
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.inputs['EngineClock'].setValue(1100)
        dialog.inputs['MemoryClock'].setValue(1200)
        dialog.preview_changes()
        chosen = {'pp/vddc_sclk_dependency/2/Clock', 'pp/vddc_mclk_dependency/2/Clock'}
        for i in range(dialog.table.topLevelItemCount()):
            item = dialog.table.topLevelItem(i)
            if item.text(0) in chosen:
                item.setCheckState(0, Qt.Checked)
        QTest.mouseClick(dialog.apply_button, Qt.LeftButton)
        changed = chosen | {'pp/clocks/0/EngineClock', 'pp/clocks/0/MemoryClock'}
        self.assertEqual({b.key for b in document.bindings if b.editable and not b.automatically_changed and b.value != before[b.key]}, changed)
        self.assertEqual(document.by_key['pp/vddc_mclk_dependency/1/Clock'].value, 115000)
        self.assertEqual(document.by_key['pp/vddc_mclk_dependency/2/Clock'].value, 120000)
        output = engine.import_document(document.data)
        self.assert_byte_scope(path.read_bytes(), output, document, changed)
        reopened = EditorDocument(engine.export_document(output))
        for key in changed:
            self.assertEqual(reopened.by_key[key].value, document.by_key[key].value)
        document.undo()
        self.assertEqual(engine.import_document(document.data), path.read_bytes())
        document.redo()
        self.assertEqual(engine.import_document(document.data), output)


if __name__ == '__main__':
    unittest.main()
