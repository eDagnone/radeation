import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest

try:
    from PySide6.QtCore import Qt, QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for combined editor checks') from error
    raise

from radeation_cli import engine
from tests.qt_edit_assertions import automatic_edit_offsets
from radeation_cli.binary import Image
from radeation_qt.app import MainWindow
from radeation_qt.clock_context import clock_context, clock_record_labels, plan_clock_edit
from radeation_qt.clock_editor import ClockContextPanel, ClockEditDialog
from radeation_qt.document import EditorDocument, curves
from radeation_qt.widgets import CurveWidget

ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/HD7770.Asus.2048.130410.rom'


class CombinedClocksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.document = EditorDocument.load(ROM)

    def test_real_roles_duplicates_virtual_ids_and_vce(self) -> None:
        series = curves(self.document)[0]
        self.assertTrue(series.clock_record_axis)
        core = next(t for t in series.traces if t.label == 'Core frequency')
        self.assertEqual([p.index for p in core.points if p.y.value == 40000], [2, 4])
        labels = clock_record_labels(self.document)
        self.assertIn('Boot', labels[0])
        self.assertIn('Perf · Hi', labels[0])
        self.assertIn('VCE Vid encoding', labels[1])
        self.assertIn('VCE Vid encoding', labels[2])
        context = clock_context(self.document, 0)
        self.assertIn('Virtual ID 0xFF01', context.stored[0])
        memory = [row for row in context.dependencies if 'vddc_mclk' in row.key]
        self.assertEqual([row.value for row in memory], [115000, 115000])
        self.assertIn('950 mV', memory[0].voltage)
        self.assertIn('0xFF01', memory[1].voltage)
        self.assertIn('first bounding', memory[0].relation)
        self.assertNotIn('first bounding', memory[1].relation)
        self.assertIn('Record 4', memory[0].sharing)
        self.assertTrue(clock_context(self.document, 1).video_limits)
        flagged = bytearray(ROM.read_bytes())
        offset = Image(flagged).table('data', 15)['offset'] + self.document.by_key['pp/vce_states/0/ClockInfoIndex'].entry['offset']
        flagged[offset] = 0xc1
        flagged_document = EditorDocument(engine.export_document(bytes(flagged)))
        self.assertTrue(any('0xC0' in use for use in clock_context(flagged_document, 1).consumers))
        self.assertIn('VCE Vid encoding', clock_record_labels(flagged_document)[1])
        plan_clock_edit(flagged_document, 1, 51000, 112500).apply(flagged_document)
        self.assertEqual(engine.import_document(flagged_document.data)[offset], 0xc1)
        self.document.set_values({'pp/nonclock/0/Classification': 6})
        self.assertTrue(any('unknown classification' in use for use in clock_context(self.document, 0).consumers))
        self.document.data['powerplay']['table']['format_revision'] = 99
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            clock_context(self.document, 0)

    def test_plan_selects_independent_thresholds_and_atomic_roundtrip(self) -> None:
        before = self.document.values()
        original = ROM.read_bytes()
        plan = plan_clock_edit(self.document, 0, 110000, 120000)
        self.assertEqual(self.document.values(), before)
        optional = [change.key for change in plan.changes if change.optional]
        self.assertEqual(optional, ['pp/vddc_sclk_dependency/2/Clock',
            'pp/vddc_mclk_dependency/1/Clock', 'pp/vddc_mclk_dependency/2/Clock',
            'pp/vddci_mclk_dependency/1/Clock'])
        chosen = [optional[0], optional[2]]
        self.assertTrue(plan.apply(self.document, chosen))
        self.assertEqual(len(self.document.undo_stack), 1)
        changed = {b.key for b in self.document.bindings if b.editable and not b.automatically_changed and b.value != before[b.key]}
        self.assertEqual(changed, {'pp/clocks/0/EngineClock', 'pp/clocks/0/MemoryClock', *chosen})
        self.assertEqual(self.document.by_key['pp/vddc_mclk_dependency/1/Clock'].value, 115000)
        self.assertEqual(self.document.by_key['pp/clocks/0/VDDC'].value, 0xff01)
        output = engine.import_document(self.document.data)
        table = Image(original).table('data', 15)
        allowed = {0x21} | automatic_edit_offsets(self.document, original)
        for key in changed:
            entry = self.document.by_key[key].entry
            allowed.update(range(table['offset'] + entry['offset'], table['offset'] + entry['offset'] + (entry['bits'] + 7) // 8))
        diff = {i for i, (a, b) in enumerate(zip(original, output)) if a != b}
        self.assertEqual(len(original), len(output))
        self.assertTrue(diff <= allowed, diff - allowed)
        self.document.undo()
        self.assertEqual(engine.import_document(self.document.data), original)
        self.document.redo()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'edited.rom'
            self.document.save(path, rom=True)
            reopened = EditorDocument.load(path)
            for key in changed:
                self.assertEqual(reopened.by_key[key].value, self.document.by_key[key].value)

    def test_lowering_noop_record_only_and_stale_preview(self) -> None:
        self.assertFalse(plan_clock_edit(self.document, 0, 102000, 115000).changes)
        lowering = plan_clock_edit(self.document, 0, 100000, 110000)
        self.assertFalse(any(change.optional for change in lowering.changes))
        raise_plan = plan_clock_edit(self.document, 0, 110000, 115000)
        raise_plan.apply(self.document)
        dependency = self.document.by_key['pp/vddc_sclk_dependency/2/Clock']
        self.assertEqual(dependency.entry['value'], 102000)
        self.assertEqual(dependency.value, 110000)
        self.assertTrue(dependency.automatically_changed)
        reopened = EditorDocument(engine.export_document(engine.import_document(self.document.data)))
        self.assertEqual(reopened.by_key[dependency.key].value, dependency.value)
        with self.assertRaisesRegex(ValueError, 'changed after'):
            lowering.apply(self.document)

    def test_drag_changes_only_one_stored_record(self) -> None:
        before = self.document.values()
        graph = CurveWidget(self.document, curves(self.document)[0])
        graph.resize(1000, 700)
        graph.show()
        self.app.processEvents()
        trace = next(t for t in graph.series.traces if t.label == 'Core frequency')
        point = graph.screen_point(graph.trace_points(trace)[0], trace.axis).toPoint()
        QTest.mousePress(graph, Qt.LeftButton, pos=point)
        QTest.mouseMove(graph, point - QPoint(0, 25))
        QTest.mouseRelease(graph, Qt.LeftButton, pos=point - QPoint(0, 25))
        self.assertEqual({b.key for b in self.document.bindings if b.editable and not b.automatically_changed and b.value != before[b.key]},
                         {'pp/clocks/0/EngineClock'})
        self.assertEqual(graph.selected_record, 0)
        graph.close()

    def test_all_duplicate_thresholds_remain_separate(self) -> None:
        plan = plan_clock_edit(self.document, 0, 110000, 120000)
        plan.apply(self.document, [change.key for change in plan.changes if change.optional])
        rows = self.document.data['powerplay']['sections']['vddc_mclk_dependency']['records']
        self.assertEqual(len(rows), 3)
        self.assertEqual([row['fields']['Clock']['value'] for row in rows], [15000, 120000, 120000])
        self.assertEqual([row['fields']['Voltage']['value'] for row in rows], [825, 950, 0xff01])

    def test_threshold_crossing_rejected_atomically(self) -> None:
        before = self.document.values()
        plan = plan_clock_edit(self.document, 3, 110000, 15000)
        with self.assertRaisesRegex(ValueError, 'out of stored order'):
            plan.apply(self.document, ['pp/vddc_sclk_dependency/0/Clock'])
        self.assertEqual(self.document.values(), before)
        self.assertFalse(self.document.undo_stack)
        plan.apply(self.document, ['pp/vddc_sclk_dependency/2/Clock'])
        self.assertEqual(self.document.by_key['pp/clocks/3/EngineClock'].value, 110000)

    def test_selection_preview_cancel_apply_and_refresh(self) -> None:
        window = MainWindow()
        window.open_path(str(ROM))
        window.resize(1450, 900)
        window.show()
        self.app.processEvents()
        page = window.curve_tabs.widget(0)
        graph = page.findChild(CurveWidget)
        panel = page.findChild(ClockContextPanel)
        document = window.document
        core = next(t for t in graph.series.traces if t.label == 'Core frequency')
        point = graph.screen_point(graph.trace_points(core)[2], core.axis).toPoint()
        QTest.mouseClick(graph, Qt.LeftButton, pos=point)
        self.assertEqual(panel.selector.currentIndex(), 2)
        self.assertEqual(graph.selected_record, 2)
        self.assertFalse(document.dirty)
        self.assertIn('VCE state', panel.details.toPlainText())
        panel.selector.setCurrentIndex(0)
        dialog = ClockEditDialog(document, 0, window)
        dialog.show()
        dialog.inputs['EngineClock'].setValue(1100)
        dialog.inputs['MemoryClock'].setValue(1200)
        dialog.preview_changes()
        self.assertEqual(dialog.table.topLevelItemCount(), 6)
        self.assertTrue(all(dialog.table.topLevelItem(i).checkState(0) == Qt.Unchecked for i in range(6)))
        self.assertFalse(document.dirty)
        dialog.reject()
        self.assertFalse(document.dirty)
        dialog = ClockEditDialog(document, 0, window)
        dialog.inputs['EngineClock'].setValue(1100)
        dialog.preview_changes()
        dialog.table.topLevelItem(1).setCheckState(0, Qt.Checked)
        dialog.apply_changes()
        self.assertEqual(document.by_key['pp/clocks/0/EngineClock'].value, 110000)
        self.assertEqual(document.by_key['pp/vddc_sclk_dependency/2/Clock'].value, 110000)
        self.assertIn('1100 MHz', panel.details.toPlainText())
        document.undo()
        self.assertIn('1020 MHz', panel.details.toPlainText())
        document.redo()
        self.assertIn('1100 MHz', panel.details.toPlainText())
        stale = ClockEditDialog(document, 0, window)
        stale.inputs['EngineClock'].setValue(1150)
        stale.preview_changes()
        document.undo()
        self.assertFalse(stale.apply_button.isEnabled())
        self.assertIn('Document changed', stale.status.text())
        stale.reject()
        document.set_values({'pp/nonclock/1/Classification': 1})
        self.assertIn('Battery', panel.details.toPlainText())
        document.undo()
        window.close()


if __name__ == '__main__':
    unittest.main()
