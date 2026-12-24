import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for dependency graph checks') from error
    raise

from radeation_cli import engine
from radeation_qt.document import EditorDocument, curves


ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/R7260X.Asus.2048.140611.rom'


def vddc_graphs(document) -> list:
    return [series for series in curves(document)
            if any(point.y and point.y.key.startswith(('pp/vddc_sclk_dependency/', 'pp/vddc_mclk_dependency/'))
                   for trace in series.traces or [] for point in trace.points)]


class AlignedDependencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_r7260x_combines_matching_rail_and_voltage_sequence(self) -> None:
        document = EditorDocument.load(ROM)
        self.assertEqual(engine.import_document(document.data), ROM.read_bytes())
        graphs = vddc_graphs(document)
        self.assertEqual(len(graphs), 1)
        series = graphs[0]
        self.assertIn('Independent', series.x_label)
        self.assertEqual({t.label for t in series.traces}, {
            'Core frequency', 'Memory frequency', 'Core VDDC stored voltage', 'Memory VDDC stored voltage'})
        for trace in series.traces:
            self.assertEqual(len(trace.points), 8)
            if trace.voltage:
                self.assertEqual([p.y.value for p in trace.points], list(range(0xff01, 0xff09)))
        clock_series = curves(document)[0]
        self.assertFalse(any(t.voltage for t in clock_series.traces))
        self.assertIn('stores no voltages', clock_series.note)
        sources = {b.key for b in series.source_bindings(document)}
        for section in ('vddc_sclk_dependency', 'vddc_mclk_dependency'):
            self.assertTrue({f'pp/{section}/{i}/Voltage' for i in range(8)} <= sources)

    def test_mismatched_sequences_do_not_merge(self) -> None:
        for change in ('value', 'order', 'length', 'rail'):
            with self.subTest(change=change):
                document = EditorDocument.load(ROM)
                if change == 'value':
                    document.set_values({'pp/vddc_mclk_dependency/0/Voltage': 0xff09})
                elif change == 'order':
                    document.set_values({'pp/vddc_mclk_dependency/0/Voltage': 0xff02,
                                         'pp/vddc_mclk_dependency/1/Voltage': 0xff01})
                elif change == 'length':
                    # Model a shorter decoded table without changing ROM structure.
                    document.bindings = [b for b in document.bindings
                                         if not b.key.startswith('pp/vddc_mclk_dependency/7/')]
                    document.by_key = {b.key: b for b in document.bindings}
                else:
                    for binding in document.bindings:
                        if binding.key.startswith('pp/vddc_mclk_dependency/'):
                            binding.key = binding.key.replace('vddc_mclk_dependency', 'mvdd_mclk_dependency')
                    document.by_key = {b.key: b for b in document.bindings}
                graphs = curves(document)
                core = next(g for g in graphs if any(t.label == 'Core VDDC stored voltage' for t in g.traces or []))
                self.assertFalse(any(t.label == 'Memory frequency' for t in core.traces))
                if change != 'rail':
                    self.assertEqual(len(vddc_graphs(document)), 2)

    def test_hd7770_combines_matching_vddc_but_keeps_vddci_separate(self) -> None:
        document = EditorDocument.load(ROOT / 'bios/HD7770.Asus.2048.130410.rom')
        self.assertEqual(len(vddc_graphs(document)), 1)
        self.assertTrue(any(g.title == 'Vddci Mclk Dependency' for g in curves(document)))
        self.assertTrue(curves(document)[0].clock_records)

    def test_overlaid_voltage_fields_remain_independent_after_edit(self) -> None:
        document = EditorDocument.load(ROM)
        series = vddc_graphs(document)[0]
        before = document.values()
        core = next(t for t in series.traces if t.label == 'Core VDDC stored voltage')
        memory = next(t for t in series.traces if t.label == 'Memory VDDC stored voltage')
        key = core.points[0].binding(document).key
        document.set_values({key: 1000})
        self.assertEqual(core.points[0].binding(document).value, 1000)
        self.assertEqual(memory.points[0].binding(document).value, 0xff01)
        self.assertEqual({b.key for b in document.bindings if b.editable and not b.automatically_changed and b.value != before[b.key]}, {key})
        self.assertEqual(len(vddc_graphs(document)), 2)
        document.undo()
        self.assertEqual(len(vddc_graphs(document)), 1)


if __name__ == '__main__':
    unittest.main()
