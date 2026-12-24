import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for modern graph checks') from error
    raise

from radeation_qt.curve_table import CurveTable
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument, curves


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ('RXVega64.AMD.8192.170320', 'RX5700XT.Dicasver.8192.230213',
           'RX6700XT.Biostar.12288.210125', 'RX7700XT.XFX.12288.230801',
           'RX9070XT.PowerColor.16384.250813')


class ModernCurveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.docs = [EditorDocument.load(ROOT / 'bios' / (name + '.rom')) for name in SAMPLES]

    def test_sample_tables_have_expected_units_counts_and_policy_scope(self) -> None:
        for doc, count in zip(self.docs, (10, 9, 13, 0, 22)):
            graphs = curves(doc)
            self.assertEqual(len(graphs), count)
            self.assertEqual(len({g.title for g in graphs}), count)
            for graph in graphs:
                sources = graph.source_bindings(doc)
                self.assertEqual(len({b.key.split('/')[1] for b in sources}), 1)
                self.assertTrue(all(not b.editable for b in sources))
        vega = {g.title: g for g in curves(self.docs[0])}
        for title, expected in (('Core clock', 700), ('Memory clock', 167), ('VDDC lookup', 890)):
            widget = CurveTable(self.docs[0], vega[title])
            self.assertEqual(float(widget.item(1, 1).text()), expected)
        for doc, count, endpoints in zip((self.docs[1], self.docs[2], self.docs[4]),
                                         (4, 4, 6), ((300, 2100), (500, 2854), (500, 3450))):
            graphs = curves(doc)
            memory = next(g for g in graphs if g.title.startswith('Uclk frequency'))
            self.assertEqual(len(memory.traces[0].points), count)
            core = graphs[0]
            self.assertIn('Fmin and Fmax', core.note)
            table = CurveTable(doc, core)
            self.assertEqual(tuple(float(table.item(1, c).text()) for c in (1, 3)), endpoints)
            sources = core.source_bindings(doc)
            self.assertTrue(any(b.name == 'NumDiscreteLevels' for b in sources))
            self.assertGreater(sum('.FreqTableGfx/' in b.key for b in sources), 2)
        navi22 = {g.title: g for g in curves(self.docs[2])}
        for domain in (0, 1):
            for clock, expected in (('Dclk', 317), ('Vclk', 363)):
                graph = navi22[f'{clock} {domain} frequency']
                self.assertEqual(float(CurveTable(self.docs[2], graph).item(1, 1).text()), expected)
                descriptor_index = 4 + domain * 2 + (clock == 'Vclk')
                self.assertTrue(any(f'.DpmDescriptor/{descriptor_index}/' in b.key for b in graph.sources))
        dpref = next(g for g in curves(self.docs[4]) if g.title.startswith('Dprefclk'))
        self.assertEqual(len(dpref.traces[0].points), 1)

    def test_invalid_or_missing_descriptors_do_not_invent_graphs(self) -> None:
        doc = self.docs[1]
        graph = curves(doc)[0]
        count = next(b for b in graph.sources if b.name == 'NumDiscreteLevels')
        original = count.value
        try:
            for value in (0, 3, 999):
                count.entry['value'] = value
                self.assertFalse(any(g.title == graph.title for g in curves(doc)))
        finally:
            count.entry['value'] = original
        policy = doc.data['powerplay'][0]
        descriptors = policy['sections'].pop('smc_pptable.DpmDescriptor')
        try:
            self.assertEqual(curves(doc), [])
        finally:
            policy['sections']['smc_pptable.DpmDescriptor'] = descriptors

    def test_virtual_voltage_ids_are_gaps_and_raw_values_remain_available(self) -> None:
        doc = self.docs[0]
        graph = next(g for g in curves(doc) if g.title == 'VDDC lookup')
        binding = graph.traces[0].points[0].y
        original = binding.value
        try:
            binding.entry['value'] = 0xff01
            self.assertEqual(CurveTable(doc, graph).item(1, 1).text(), 'ID 0xff01')
            self.assertIn(binding, graph.source_bindings(doc))
        finally:
            binding.entry['value'] = original

    def test_qt_pages_render_all_tables_and_cannot_edit_or_edit(self) -> None:
        window = MainWindow()
        for doc in self.docs:
            before = doc.values()
            page = window.curves_page(doc)
            page.resize(1300, 800)
            page.show()
            self.app.processEvents()
            self.assertEqual(len(page.findChildren(CurveTable)), len(curves(doc)))
            for index in range(window.curve_tabs.count()):
                window.curve_tabs.setCurrentIndex(index)
                self.app.processEvents()
                self.assertFalse(page.grab().isNull())
            for table in page.findChildren(CurveTable):
                self.assertFalse(table.targets)
                self.assertEqual(table.rowCount(), 1 + len(table.series.table_rows()))
            self.assertEqual(doc.values(), before)
            self.assertFalse(doc.dirty)
            page.close()
            page.deleteLater()
        window.close()
