"""Voltages in the Overclocking tables."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QComboBox, QStyleOptionViewItem

from radeation_qt.curve_table import CurveTable
from radeation_qt.document import EditorDocument, curves

BIOS = Path(__file__).resolve().parents[1] / 'bios'


@unittest.skipUnless((BIOS / 'HD5870.Asus.1024.090914.rom').exists(), 'The reference BIOS files are optional')
class OverclockingVoltageTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def open(self, name: str) -> tuple[EditorDocument, dict[str, CurveTable]]:
        document = EditorDocument.load(BIOS / name)
        return document, {series.title: CurveTable(document, series) for series in curves(document)}

    def row(self, table: CurveTable, label: str) -> int:
        return next(row for row in range(table.rowCount()) if table.item(row, 0).text() == label)

    def values(self, table: CurveTable, label: str, first: int = 1) -> list[str]:
        row = self.row(table, label)
        return [table.item(row, col).text() for col in range(first, table.columnCount(), 2)]

    def test_states_refer_to_the_lookup_table(self) -> None:
        document, tables = self.open('ATI Radeon HD 4850__RV770_gainward.rom')
        states, lookup = tables['Core / memory clock records'], tables['VDDC voltage lookup']
        self.assertEqual(list(tables)[:2], ['Core / memory clock records', 'VDDC voltage lookup'])
        self.assertEqual(self.values(states, 'VDDC (mV)')[:3], ['VDDC-3 · 1262.5', 'VDDC-2 · 1200', 'VDDC-2 · 1200'])
        self.assertEqual(self.values(lookup, 'Name in the driver and PowerPlay (mV)'), ['1083', '1143', '1203', '1263'])
        lookup.item(self.row(lookup, 'Regulator output (mV)'), 5).setText('1150')
        self.assertEqual(self.values(states, 'VDDC (mV)')[:3], ['VDDC-3 · 1262.5', 'VDDC-2 · 1150', 'VDDC-2 · 1150'])
        self.assertEqual(self.values(states, 'VDDC (mV)', 2)[:3], ['0%', '-4.17%', '-4.17%'])
        self.assertEqual(document.by_key['pp/clocks/1/VDDC'].value, 1203)
        document.undo()
        self.assertEqual(self.values(states, 'VDDC (mV)')[1], 'VDDC-2 · 1200')

    def test_a_state_can_select_another_reference(self) -> None:
        document, tables = self.open('ATI Radeon HD 4850__RV770_gainward.rom')
        states = tables['Core / memory clock records']
        row = self.row(states, 'VDDC (mV)')
        index = states.model().index(row, 1)
        editor = states.itemDelegate().createEditor(states, QStyleOptionViewItem(), index)
        self.assertIsInstance(editor, QComboBox)
        self.assertEqual([editor.itemText(i) for i in range(editor.count())],
                         ['VDDC-0 · 1100', 'VDDC-1 · 1162.5', 'VDDC-2 · 1200', 'VDDC-3 · 1262.5'])
        editor.setCurrentIndex(1)
        states.itemDelegate().setModelData(editor, states.model(), index)
        self.assertEqual(document.by_key['pp/clocks/0/VDDC'].value, 1143)
        for text, value in (('vddc-0', 1083), ('1200', 1203), ('1203', 1203), ('', 1263)):
            states.item(row, 1).setText(text)
            self.assertEqual(document.by_key['pp/clocks/0/VDDC'].value, value)

    def test_voltages_that_the_chip_cannot_give_are_rejected(self) -> None:
        document, tables = self.open('ATI Radeon HD 4850__RV770_gainward.rom')
        lookup = tables['VDDC voltage lookup']
        with patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
            lookup.item(1, 1).setText('1101')
            warning.assert_called_once()
        self.assertFalse(document.changes())
        self.assertEqual(lookup.item(1, 1).text(), '1100')

    def test_references_follow_edits_of_the_driver_names(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        states = tables['Core / memory clock records']
        self.assertEqual(self.values(states, 'VDDC (mV)'),
                         ['ID 0xff01 · 1219', 'VDDC-1 · 825', 'VDDC-2 · 900', 'VDDC-2 · 900', 'VDDC-0 · 800'])
        key = next(b.key for b in document.bindings if b.name == 'voltage_level_mv' and b.value == 825)
        document.set_values({key: 830})
        self.assertEqual(self.values(states, 'VDDC (mV)')[1], '825 → VDDC-1 · 825')
        self.assertEqual(self.values(tables['VDDC voltage lookup'], 'Name in the driver and PowerPlay (mV)')[1], '830')
        document.undo()
        cell = self.row(states, 'VDDC (mV)'), 3
        for text in ('ID 0xff01', 'VDDC-2'):
            states.item(*cell).setText(text)
            self.assertTrue(states.item(*cell).text().startswith(text))
        document.undo()
        document.undo()
        document.set_values({'voltage/vddc_mv': 1200})
        self.assertEqual(self.values(states, 'VDDC (mV)')[:2], ['ID 0xff01 · 1200', 'VDDC-1 · 825'])

    def test_every_level_is_in_a_lookup_table(self) -> None:
        for name, titles in {'HD5870.Asus.1024.090914.rom': ['VDDC voltage lookup', 'VDDCI voltage lookup'],
                             'ATI Radeon HD 4890__ATI Radeon HD 4890.rom': ['VDDC voltage lookup', 'Regulator 2 levels'],
                             'R9280X.Sapphire.3072.140727.rom': ['VDDC voltage lookup']}.items():
            with self.subTest(name):
                document, tables = self.open(name)
                self.assertEqual(list(tables)[1:len(titles) + 1], titles)
                shown = {target[0].key for title in titles for target in tables[title].targets.values()}
                self.assertLessEqual({binding.key for _, binding in document.voltage_levels()}, shown)

    def test_no_change_is_shown_from_an_unknown_voltage(self) -> None:
        document, tables = self.open('HD5870.Asus.1024.090914.rom')
        document.set_values({'pp/clocks/0/VDDC': 1063})
        states = tables['Core / memory clock records']
        self.assertEqual([self.values(states, 'VDDC (mV)', first)[0] for first in (1, 2)], ['VDDC-2 · 1062.5', '—'])

    def test_one_reference_for_levels_with_the_same_name(self) -> None:
        document, tables = self.open('HD6970.ATI.2048.101124.rom')
        states, lookup = tables['Core / memory clock records'], tables['VDDCI voltage lookup']
        self.assertEqual(self.values(states, 'VDDCI (mV)'), ['VDDCI-3 · 1150', 'VDDCI-1 · 950', 'VDDCI-3 · 1150', 'VDDCI-3 · 1150'])
        self.assertEqual(self.values(lookup, 'Name in the driver and PowerPlay (mV)'), ['1000', '950', '1150 (never used)', '1150'])
        color = states.item(self.row(states, 'VDDCI (mV)'), 1).background().color()
        headers = {table.item(0, col).text(): table.item(0, col).background().color()
                   for table in (lookup, tables['VDDC voltage lookup']) for col in range(1, table.columnCount(), 2)}
        self.assertEqual([title for title, other in headers.items() if other == color], ['VDDCI-3'])

    def test_numbers_can_replace_voltages_that_depend_on_the_chip(self) -> None:
        for name, title, label, key, shown in (
                ('HD5870.Asus.1024.090914.rom', 'Core / memory clock records', 'VDDC (mV)', 'pp/clocks/0/VDDC', '1100 → VDDC-3 · 1162.5 / 1125'),
                ('HD6970.ATI.2048.101124.rom', 'Core / memory clock records', 'VDDC (mV)', 'pp/clocks/0/VDDC', '1100 → VDDC-2 · 1150'),
                ('HD7870.Sapphire.2048.original.rom', 'Core / memory clock records', 'VDDC (mV)', 'pp/clocks/0/VDDC', '1100 → VDDC-3 · 1219'),
                ('HD7970.XFX.3072.120715.rom', 'Core / memory clock records', 'VDDC (mV)', 'pp/clocks/0/VDDC', '1100'),
                ('R9290X.Asus.4096.140805.rom', None, None, 'pp/vddc_sclk_dependency/7/Voltage', '1100'),
                ('RX580.Asus.8192.170328.rom', None, None, 'pp/vddc_lookup/7/Vdd', '1100')):
            with self.subTest(name):
                document, tables = self.open(name)
                table, cell = next((table, cell) for table in tables.values() for cell, (binding, _) in table.targets.items()
                                   if binding.key == key)
                source = document.by_key[key].original
                self.assertGreaterEqual(source, 0xff00)
                before = table.item(*cell).text()
                self.assertTrue(before.startswith(f'ID {source:#x}'))
                table.item(*cell).setText('1100')
                self.assertEqual((document.by_key[key].value, table.item(*cell).text()), (1100, shown))
                self.assertEqual(EditorDocument._from_rom(document.build()).by_key[key].value, 1100)
                table.item(*cell).setText(f'ID {source:#x}')
                self.assertEqual((document.by_key[key].value, table.item(*cell).text()), (source, before))

    def test_voltages_from_pins_without_a_regulator_level(self) -> None:
        document, tables = self.open('HD7970.XFX.3072.120715.rom')
        states = tables['Core / memory clock records']
        cell = self.row(states, 'VDDC (mV)'), 1
        states.item(*cell).setText('1100')
        self.assertIn('1125 mV', states.item(*cell).toolTip())
        self.assertIn(1175, states.names[cell][0])

    def test_a_number_equal_to_the_voltage_of_the_chip_is_stored_as_a_number(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        states = tables['Core / memory clock records']
        states.item(self.row(states, 'VDDC (mV)'), 1).setText('1219')
        self.assertEqual(document.by_key['pp/clocks/0/VDDC'].value, 1219)
        self.assertEqual(self.values(states, 'VDDC (mV)')[0], 'VDDC-3 · 1219')
        states.item(self.row(states, 'VDDC (mV)'), 1).setText('1300')
        self.assertEqual(self.values(states, 'VDDC (mV)')[0], '1300 → none')

    def test_early_cards(self) -> None:
        document, tables = self.open('X1900XT.Sapphire.512.060331.rom')
        states = tables['PowerPlay clock states']
        self.assertEqual(self.values(states, 'Core voltage (mV)'), ['1150', '1400'])
        states.item(self.row(states, 'Core voltage (mV)'), 3).setText('1450')
        self.assertEqual(document.by_key['powerplay.1.voltage_mv'].value, 1450)
        self.assertEqual(self.values(tables['Startup voltage'], 'Core voltage (mV)'), ['1150'])
        memory = tables['Memory voltage at startup']
        memory.item(1, 1).setText('2150')
        self.assertEqual(self.values(memory, 'Memory core voltage (MVDDC) (mV)')[0], '2150')
        document, tables = self.open('ATI Radeon X1600 PRO__X1600PRO.VBI')
        tables['Startup voltage'].item(1, 1).setText('Low')
        self.assertEqual(document.by_key['boot.voltage_pin'].value, 3)
        self.assertNotIn('Startup voltage', self.open('ATI Radeon X1300 LE__X1300asus.VBI')[1])

    def test_signed_cards(self) -> None:
        document, tables = self.open('RXVega64.AMD.8192.170320.rom')
        tables['VDDC voltage lookup'].item(1, 15).setText('1150')
        self.assertEqual(self.values(tables['Core clock'], 'VDDC (mV)')[-2:], ['VDDC-6 · 1150', 'VDDC-7 · 1150'])
        document, tables = self.open('RX5700XT.Dicasver.8192.230213.rom')
        limits = tables['Voltage limits']
        self.assertEqual(self.values(limits, 'Core (GFX) voltage (mV)'), ['750', '1200'])
        limits.item(1, 3).setText('1150')
        self.assertEqual(next(b.value for b in document.bindings if b.name == 'MaxVoltageGfx'), 4600)
        self.assertEqual(self.values(tables['Uclk frequency'], 'MVDD (mV)'), ['1250', '1350', '1350', '1350'])
        self.assertIn('Voltage limits', self.open('RX6700XT.Biostar.12288.210125.rom')[1])


if __name__ == '__main__':
    unittest.main()
