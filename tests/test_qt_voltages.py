"""Voltages in the Overclocking tables."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QComboBox, QStyleOptionViewItem

from radeation_cli.atombios.regulators import labels, levels
from radeation_cli.binary import Image
from radeation_qt.curve_table import CurveTable
from radeation_qt.document import EditorDocument, _leakage_voltages, curves
from radeation_qt.exact_voltages import exact_voltage
from tests.linux_driver import clock_record_voltages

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

    def cell(self, tables: dict[str, CurveTable], key: str) -> tuple[CurveTable, tuple[int, int]]:
        return next((table, cell) for table in tables.values() for cell, (binding, _) in table.targets.items() if binding.key == key)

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
        # Only the video state uses record 3, as a lower level of record 0.
        self.assertEqual(self.values(states, 'VDDC (mV)'),
                         ['ID 0xff01 · ≤ 1219', 'VDDC-1 · 825', 'VDDC-2 · 900', '900 → ID 0xff01 · ≤ 1219', 'VDDC-0 · 800'])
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
        for name, key, number, shown in (
                ('HD5870.Asus.1024.090914.rom', 'pp/clocks/0/VDDC', 1140, 'VDDC-3 · 1137.5'),
                ('HD6970.ATI.2048.101124.rom', 'pp/clocks/0/VDDC', 1100, '1100 → VDDC-2 · 1150'),
                ('HD7870.Sapphire.2048.original.rom', 'pp/clocks/0/VDDC', 900, 'VDDC-2 · 900'),
                ('HD7970.XFX.3072.120715.rom', 'pp/clocks/0/VDDC', 1100, '1100 → 1125'),
                ('R9290X.Asus.4096.140805.rom', 'pp/vddc_sclk_dependency/7/Voltage', 1100, '1100'),
                ('R9380X.Asus.4096.151105.rom', 'pp/vddgfx_lookup/7/Vdd', 1100, '1100'),
                ('RX580.Asus.8192.170328.rom', 'pp/vddc_lookup/7/Vdd', 1100, '1100')):
            with self.subTest(name):
                document, tables = self.open(name)
                table, cell = self.cell(tables, key)
                source, before = document.by_key[key].original, table.item(*cell).text()
                self.assertTrue(before.startswith(f'ID {source:#x}'))
                table.item(*cell).setText(str(number))
                self.assertEqual((document.by_key[key].value, table.item(*cell).text()), (number, shown))
                self.assertEqual(EditorDocument._from_rom(document.build()).by_key[key].value, number)
                table.item(*cell).setText(f'ID {source:#x}')
                self.assertEqual(table.item(*cell).text(), before)
                self.assertFalse([binding.key for binding, *_ in document.changes() if binding.key.endswith(('Voltage', 'VDDC', 'Vdd'))])

    def test_numbers_that_do_not_give_a_fixed_voltage_are_rejected(self) -> None:
        for name, number in (('HD6970.ATI.2048.101124.rom', 1190),
                             ('HD6970.ATI.2048.101124.rom', 950),
                             ('HD7970.XFX.3072.120715.rom', 1176)):
            with self.subTest(name, number=number), patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
                document, tables = self.open(name)
                table, cell = self.cell(tables, 'pp/clocks/0/VDDC')
                table.item(*cell).setText(str(number))
                warning.assert_called_once()
                self.assertFalse(document.changes())

    def outputs(self, document: EditorDocument) -> dict[int, float | str]:
        """Return the regulator output in mV that the Linux driver selects for each clock record, in normal states if it has any.

        This reads the built BIOS and does not use the calculation of the editor.
        """
        rom = document.build()
        image, codes = Image(rom, strict=False), {}
        for level in levels(image):
            if level.rail == 'VDDC':
                codes.setdefault(level.number, set()).add(level.voltages[rom[level.offset]])
        result = {}
        for index, voltages in clock_record_voltages(rom, video=False).items():
            found = set()
            for voltage, _ in voltages:
                row = next((row for row in labels(image)['VDDC'] if voltage <= row.voltage), None)
                self.assertTrue(row or voltage >= 0xff00)
                found.add('ID' if voltage >= 0xff00 or row.leakage_id or len(codes[row.number]) > 1 else min(codes[row.number]))
            result[index] = found.pop() if len(found) == 1 else 'several'
        return result

    def test_a_state_gets_the_voltage_that_it_asks_for(self) -> None:
        for name, steps, expected in (
                ('ATI Radeon HD 4850__RV770_gainward.rom', [(1, 1180)], {1: 1175}),
                ('ATI Radeon HD 5770__Juniper_Powercolor.rom', [(3, 1250)], {3: 1250}),
                ('HD5870.Asus.1024.090914.rom', [(0, 1250)], {0: 1250}),
                # Both clock records had an ID, so the first edit cannot take its level yet. The regulator has steps of 10 mV.
                ('HD6970.ATI.2048.101124.rom', [(0, 1100), (3, 1100), (0, 1100)], {0: 1095, 3: 1095}),
                ('HD7770.Asus.2048.130410.rom', [(0, 1155), (3, 850)], {0: 1155, 3: 850}),
                ('HD7870.Sapphire.2048.original.rom', [(0, 1137), (2, 950), (1, 850)], {0: 1137.5, 1: 850, 2: 950, 3: 1137.5}),
                ('R9280X.Sapphire.3072.140727.rom', [(0, 1200), (6, 1100), (4, 900)], {0: 1200, 4: 900, 6: 1100})):
            with self.subTest(name):
                document, tables = self.open(name)
                wanted = self.outputs(document) | expected
                for index, number in steps:
                    table, cell = self.cell(tables, f'pp/clocks/{index}/VDDC')
                    table.item(*cell).setText(str(number))
                self.assertEqual(self.outputs(document), wanted)
                for index, voltage in expected.items():
                    if index in dict(steps):
                        table, cell = self.cell(tables, f'pp/clocks/{index}/VDDC')
                        self.assertRegex(table.item(*cell).text(), rf'^VDDC-\d · {voltage:g}$')
                while document.undo_stack:
                    document.undo()
                self.assertFalse(document.changes())

    def test_an_exact_voltage_does_not_change_other_states(self) -> None:
        exact = 0
        for name in ('ATI Radeon HD 4890__ATI Radeon HD 4890.rom', 'HD6770.172721.rom', 'HD6970.Powercolor.2048.110110.rom',
                     'HD7870.Sapphire.2048.original.rom', 'R9280X.Sapphire.3072.140727.rom'):
            document, _ = self.open(name)
            stock = self.outputs(document)
            for index, record in enumerate(document._pp_records('clocks')):
                for number in (850, 1000, 1110, 1200, 1260):
                    edits, _ = exact_voltage(document, record['VDDC'], number)
                    if not edits:
                        continue
                    with self.subTest(name, index=index, number=number):
                        document.set_values(edits)
                        found = self.outputs(document)
                        document.undo()
                        self.assertLessEqual(abs(found[index] - number), 6.25)
                        for other, before in stock.items():
                            if other != index and before != 'ID':
                                self.assertEqual(found[other], before)
                        exact += 1
        self.assertGreaterEqual(exact, 20)

    def type(self, tables: dict[str, CurveTable], index: int, text: object) -> str:
        table, cell = self.cell(tables, f'pp/clocks/{index}/VDDC')
        table.item(*cell).setText(str(text))
        return table.item(*cell).text()

    def test_the_bytes_of_an_exact_voltage(self) -> None:
        # The codes are 306.25 + 6.25 * 133 = 1137.5 mV and 600 + 5 * 111 = 1155 mV. The byte after them was part of an ID marker.
        for name, number, expected in (
                ('HD7870.Sapphire.2048.original.rom', 1137, {46: (0, 133), 47: (17, 0), 88: (1219 & 255, 1137 & 255)}),
                ('HD7770.Asus.2048.130410.rom', 1155, {30: (0, 111), 31: (17, 0), 72: (1200 & 255, 1155 & 255)})):
            with self.subTest(name):
                document, tables = self.open(name)
                self.type(tables, 0, number)
                source, output = document.original_rom, document.build()
                table = next(item for item in Image(source, strict=False).tables if (item['kind'], item['index']) == ('data', 32))
                changes = {i: (source[table['offset'] + i], output[table['offset'] + i]) for i in range(table['size'])}
                self.assertEqual({i: change for i, change in changes.items() if change[0] != change[1]}, expected)

    def test_an_equal_number_in_another_state_stays(self) -> None:
        document, tables = self.open('HD6970.ATI.2048.101124.rom')
        self.assertEqual(self.type(tables, 0, 1100), '1100 → VDDC-2 · 1150')
        self.assertEqual(self.type(tables, 3, 1100), 'VDDC-3 · 1095')
        self.assertEqual(self.outputs(document)[0], 1150)
        table, cell = self.cell(tables, 'pp/clocks/0/VDDC')
        self.assertIn('Enter the number again', table.item(*cell).toolTip())

    def test_a_cleared_cell_gets_a_voltage_that_the_card_has(self) -> None:
        document, tables = self.open('ATI Radeon HD 5770__Juniper_Powercolor.rom')
        self.assertEqual(self.type(tables, 3, 1350), 'VDDC-2 · 1350')
        document = EditorDocument._from_rom(document.build())
        tables = {series.title: CurveTable(document, series) for series in curves(document)}
        self.assertEqual(self.type(tables, 3, 1300), 'VDDC-2 · 1300')
        self.assertEqual(self.type(tables, 3, ''), 'VDDC-2 · 1350')
        self.assertFalse(document.changes() and [b.key for b, *_ in document.changes() if b.key.startswith('voltage/')])

    def test_a_cleared_cell_keeps_levels_that_were_changed_by_hand(self) -> None:
        document, tables = self.open('HD6970.ATI.2048.101124.rom')
        level = 'voltage/regulator_levels/vddc_level_2'
        table, cell = self.cell(tables, level)
        table.item(*cell).setText('1050')
        changed = document.by_key[level].value
        self.assertEqual(self.type(tables, 0, 1000), 'VDDC-0 · 1000')
        self.type(tables, 0, '')
        self.assertEqual(document.by_key[level].value, changed)
        # Also a level that an exact voltage set before
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        self.assertEqual(self.type(tables, 1, 850), 'VDDC-1 · 850')
        table, cell = self.cell(tables, 'voltage/levels/vddc_1')
        table.item(*cell).setText('875')
        self.assertEqual(self.type(tables, 1, ''), 'VDDC-1 · 875')
        # Also one step away from the exact voltage, and after Undo of the same voltage
        for exact, undo, manual in ((853, False, '856.25'), (850, True, '850')):
            document, tables = self.open('HD7870.Sapphire.2048.original.rom')
            self.type(tables, 1, exact)
            if undo:
                document.undo()
            table, cell = self.cell(tables, 'voltage/levels/vddc_1')
            table.item(*cell).setText(manual)
            self.type(tables, 1, '')
            self.assertEqual(table.item(*cell).text(), manual)

    def test_a_cleared_cell_restores_both_names_of_a_level(self) -> None:
        document, tables = self.open('HD5870.Asus.1024.090914.rom')
        names = document.voltage_labels()
        self.type(tables, 0, 1100)
        self.assertNotEqual(document.voltage_labels(), names)
        self.type(tables, 0, '')
        self.assertEqual(document.voltage_labels(), names)

    def test_the_voltage_switch_of_a_mobility_radeon_can_go_back(self) -> None:
        document, tables = self.open('ATI Mobility FireGL T2__ThinkPad_1RUJ31US.bin')
        table, cell = self.cell(tables, 'powerplay.0.low_voltage')
        text = table.item(*cell).text()
        document.set_values({'powerplay.0.low_voltage': 1 - document.by_key['powerplay.0.low_voltage'].value})
        self.assertNotEqual(table.item(*cell).text(), text)
        table.item(*cell).setText('')
        self.assertEqual(table.item(*cell).text(), text)

    def test_an_exact_voltage_after_a_change_of_an_id(self) -> None:
        for field, index, voltage in (('voltage/vddc_mv', 0, 1300), ('voltage/vddc_mv', 0, 1150), ('voltage/vddc_boost_mv', 6, 1000)):
            with self.subTest(field, voltage=voltage):
                document, tables = self.open('R9280X.Sapphire.3072.140727.rom')
                document.set_values({field: 1100 if index == 0 else 1250})
                changed = document.build()
                document.set_values(exact_voltage(document, document.by_key[f'pp/clocks/{index}/VDDC'], voltage)[0], 'Voltage')
                self.assertEqual(self.outputs(document)[index], voltage)
                self.type(tables, index, '')
                self.assertEqual(document.build(), changed)

    def test_a_cleared_cell_restores_a_level_after_redo(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        self.type(tables, 1, 850)
        document.undo()
        document.redo()
        self.assertTrue(document.by_key['voltage/levels/vddc_1'].automatically_changed)
        self.assertEqual(self.type(tables, 1, ''), 'VDDC-1 · 825')

    def test_cleared_cells_give_back_all_levels(self) -> None:
        # Some of these use a spare level, and in some, an earlier clear leaves a level that another record still needs.
        for name, edits, order in (
                ('HD7870.Sapphire.2048.original.rom', ((0, 1250), (2, 1200)), (2, 0)),
                ('HD7870.Sapphire.2048.original.rom', ((0, 1250), (2, 1200)), (0, 2)),
                ('HD5870.Asus.1024.090914.rom', ((1, 1061), (6, 1205), (1, 959)), (1, 6)),
                ('HD6770.172721.rom', ((3, 1107), (4, 1009)), (3, 4)),
                ('ATI Radeon HD 5770__Juniper_Powercolor.rom', ((3, 1259),), (3,)),
                ('ATI Radeon HD 4850__RV770_gainward.rom', ((6, 1203), (3, 848), (6, 1021)), (6, 3))):
            with self.subTest(name, order=order):
                document, tables = self.open(name)
                for index, voltage in edits:
                    self.type(tables, index, voltage)
                self.assertTrue([b for b, *_ in document.changes() if b.key.startswith('voltage/')])
                for index in order:
                    self.type(tables, index, '')
                self.assertFalse([b.key for b, *_ in document.changes() if b.key.startswith('voltage/') or b.name in ('VDDC', 'Voltage')])

    def test_an_exact_voltage_of_a_level_with_a_fixed_name(self) -> None:
        for index, text, expected in ((10, 1150, 'VDDC-0 · 1150'), (12, '', 'VDDC-0 · 1100')):
            with self.subTest(text):
                document, tables = self.open('Radeon HD 4870 (9440)__kernel-bug-attachment-27308.rom')
                self.type(tables, 10, 'VDDC-1')
                self.type(tables, 11, 'VDDC-1')
                self.assertEqual(self.type(tables, 12, 1150), 'VDDC-0 · 1150')
                self.assertEqual(self.type(tables, index, text), expected)
                self.assertEqual([self.outputs(document)[i] for i in (11, 12)], [1162.5, 1150 if text else 1100])
        # The last level also gives the voltage of another record now.
        document, tables = self.open('Radeon HD 4870 (9440)__kernel-bug-attachment-27308.rom')
        self.type(tables, 10, 'VDDC-1')
        self.type(tables, 11, 'VDDC-1')
        self.type(tables, 12, 1150)
        self.type(tables, 10, 'VDDC-0')
        with patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
            self.assertEqual(self.type(tables, 12, ''), 'VDDC-0 · 1150')
            self.assertIn('clock record 10', warning.call_args[0][2])

    def test_a_lower_id_keeps_the_level_of_a_number(self) -> None:
        for reopened in (False, True):
            with self.subTest(reopened=reopened):
                document, tables = self.open('R9280X.Sapphire.3072.140727.rom')
                self.assertEqual(self.type(tables, 0, 1256), 'VDDC-2 · 1256.25')
                if reopened:
                    document = EditorDocument._from_rom(document.build())
                document.set_values({'voltage/vddc_mv': 1100})
                self.assertEqual([label.voltage for label in document.voltage_labels()['VDDC']], [850, 950, 1100, 1256])
                # Also if the level gets another voltage after that
                tables = {series.title: CurveTable(document, series) for series in curves(document)}
                table, cell = self.cell(tables, 'voltage/levels/vddc_2' if reopened else 'pp/clocks/0/VDDC')
                table.item(*cell).setText('1200')
                self.type(tables, 0, 1150)
                self.assertEqual([self.outputs(document)[i] for i in (0, 6)], [1200 if reopened else 1150] * 2)

    def test_an_id_without_a_level_is_rejected(self) -> None:
        document, tables = self.open('Radeon R7 240-340 (6613)__vbios.rom')
        for index, text in ((6, 'ID 0xff01'), (0, 985), (3, 1117)):
            self.type(tables, index, text)
        document = EditorDocument._from_rom(document.build())
        tables = {series.title: CurveTable(document, series) for series in curves(document)}
        table, cell = self.cell(tables, 'pp/clocks/4/VDDC')
        before = table.item(*cell).text()
        with patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
            self.assertEqual(self.type(tables, 4, table.names[cell][0][0xff01].text), before)
            self.assertIn('The highest VDDC', warning.call_args[0][2])

    def test_the_source_value_in_the_list_brings_its_level_back(self) -> None:
        document, tables = self.open('Radeon HD 6870 (6738)__kernel-bug-attachment-124081.rom')
        self.assertEqual(self.type(tables, 3, 1150), 'VDDC-3 · 1150')
        table, cell = self.cell(tables, 'pp/clocks/3/VDDC')
        self.assertEqual(self.type(tables, 3, table.names[cell][0][1185].text), 'VDDC-3 · 1185')
        self.assertFalse([b.key for b, *_ in document.changes() if b.key.startswith('voltage/')])

    def test_a_dependency_that_was_changed_by_hand_stays(self) -> None:
        key = 'pp/vddc_sclk_dependency/3/Voltage'
        for manual, after in ((True, 1150), (False, 1185)):
            with self.subTest(manual=manual):
                document, tables = self.open('Radeon HD 6870 (6738)__kernel-bug-attachment-124081.rom')
                table, cell = self.cell(tables, key)
                if manual:
                    table.item(*cell).setText('1150')
                self.type(tables, 3, 1150)
                self.assertEqual(document.by_key[key].value, 1150)
                self.assertEqual(document.by_key[key].automatically_changed, not manual)
                self.type(tables, 3, '')
                self.assertEqual(document.by_key[key].value, after)
        # The highest level stays for it, so the record gets another one.
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        self.type(tables, 0, 1250)
        table, cell = self.cell(tables, 'pp/vddc_sclk_dependency/2/Voltage')
        table.item(*cell).setText('1250')
        self.assertEqual(self.type(tables, 0, 1100), 'VDDC-0 · 1100')
        self.assertEqual(table.item(*cell).text(), 'VDDC-3 · 1250')

    def test_an_exact_voltage_never_takes_a_level_that_was_changed_by_hand(self) -> None:
        for name, level, index in (('HD7870.Sapphire.2048.original.rom', 'voltage/levels/vddc_0', 2),
                                   ('HD7870.Sapphire.2048.original.rom', 'voltage/levels/vddc_2', 2),
                                   ('ATI Radeon HD 4850__RV770_gainward.rom', 'voltage/regulator_levels/vddc_level_0', 9)):
            for saved in (False, True):
                with self.subTest(level, saved=saved):
                    document, tables = self.open(name)
                    table, cell = self.cell(tables, level)
                    table.item(*cell).setText('875')
                    changed = document.by_key[level].value
                    self.assertNotEqual(changed, document.by_key[level].original)
                    if saved:
                        document = EditorDocument.from_project(json.loads(document.project_bytes()))
                        tables = {series.title: CurveTable(document, series) for series in curves(document)}
                    with patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
                        for text in (1100, 1000, ''):
                            self.type(tables, index, text)
                            self.assertEqual(document.by_key[level].value, changed)
                    for call in warning.call_args_list:
                        self.assertIn('Edit it in the lookup table', call[0][2])

    def test_the_lookup_table_of_a_saved_project(self) -> None:
        for name, output in (('HD7870.Sapphire.2048.original.rom', '1137.5'), ('HD7770.Asus.2048.130410.rom', '1135'),
                             ('R9280X.Sapphire.3072.140727.rom', '1137.5')):
            with self.subTest(name):
                document, tables = self.open(name)
                self.type(tables, 0, 1137)
                labels = ('Reference', 'Regulator output (mV)', 'Name in the driver and PowerPlay (mV)')
                expected = [self.values(tables['VDDC voltage lookup'], label) for label in labels]
                self.assertIn(output, expected[1])
                document = EditorDocument.from_project(json.loads(document.project_bytes()))
                table = next(CurveTable(document, series) for series in curves(document) if series.title == 'VDDC voltage lookup')
                self.assertEqual([self.values(table, label) for label in labels], expected)

    def test_the_default_of_a_changed_level(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        table, cell = self.cell(tables, 'voltage/levels/vddc_1')
        table.item(*cell).setText('950')
        table, cell = self.cell(tables, 'pp/clocks/1/VDDC')
        self.assertEqual(table.item(*cell).text(), 'VDDC-1 · 950')
        self.assertIn('Default: 825\n', table.item(*cell).toolTip())
        self.type(tables, 0, 1137)
        table, cell = self.cell(tables, 'pp/clocks/0/VDDC')
        self.assertIn('Default: ID 0xff01\n', table.item(*cell).toolTip())

    def test_dependency_tables_follow_a_lower_highest_voltage(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        self.type(tables, 0, 1137)
        document = EditorDocument._from_rom(document.build())
        tables = {series.title: CurveTable(document, series) for series in curves(document)}
        keys = [f'pp/vddc_{clock}_dependency/3/Voltage' for clock in ('sclk', 'mclk')]
        for text, expected in ((1075, 1075), ('', 1137)):
            self.type(tables, 0, text)
            self.assertEqual([document.by_key[key].value for key in keys], [expected] * 2)

    def test_an_id_brings_its_level_back(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        table, cell = self.cell(tables, 'pp/clocks/0/VDDC')
        lookup = tables['VDDC voltage lookup']
        table.item(*cell).setText('1100')
        self.assertEqual(self.values(lookup, 'Regulator output (mV)')[-1], '1100')
        # No clock record reaches the last memory row, but the driver could not find its ID after a higher memory clock.
        self.assertEqual([document.by_key[f'pp/vddc_{clock}_dependency/3/Voltage'].value for clock in ('sclk', 'mclk')], [1100, 1100])
        table.item(*cell).setText('')
        self.assertEqual(table.item(*cell).text(), 'ID 0xff01 · ≤ 1219')
        self.assertFalse([binding.key for binding, *_ in document.changes() if binding.key.startswith('voltage/') or binding.name == 'Voltage'])
        document, tables = self.open('HD6970.ATI.2048.101124.rom')
        for index in (0, 3, 0):
            table, cell = self.cell(tables, f'pp/clocks/{index}/VDDC')
            table.item(*cell).setText('1100')
        with patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
            table.item(*cell).setText('')
            self.assertIn('Undo', warning.call_args[0][2])

    def test_an_id_brings_its_level_back_in_a_saved_project(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        self.assertEqual(self.type(tables, 0, 1219), 'VDDC-3 · 1218.75')
        document = EditorDocument.from_project(json.loads(document.project_bytes()))
        tables = {series.title: CurveTable(document, series) for series in curves(document)}
        self.assertEqual(self.type(tables, 0, ''), 'ID 0xff01 · ≤ 1219')
        self.assertFalse([binding.key for binding, *_ in document.changes() if binding.key.startswith('voltage/')])

    def test_an_id_without_a_voltage_is_still_in_the_list(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        self.type(tables, 0, 1137)
        table, cell = self.cell(tables, 'pp/clocks/0/VDDC')
        names, _ = table.names[cell]
        self.assertEqual(names[0xff01].text, 'ID 0xff01')  # Without the voltage that the level has now
        self.assertEqual(self.type(tables, 0, names[0xff01].text), 'ID 0xff01 · ≤ 1219')
        self.assertFalse([binding.key for binding, *_ in document.changes() if binding.key.startswith('voltage/')])

    def driver_voltages(self, document: EditorDocument) -> dict[int, set[int]]:
        """Return the VDDC of each clock record on an example chip with the rules of the Linux driver."""
        return {index: {vddc for vddc, _ in voltages} for index, voltages in
                clock_record_voltages(document.build(), {0xff01: 1170, 0xff02: 1175}).items()}

    def test_the_driver_uses_every_number_that_replaces_an_id(self) -> None:
        cells = 0
        for name in ('HD6970.ATI.2048.101124.rom', 'HD6970.Powercolor.2048.110110.rom', 'HD7770.Asus.2048.130410.rom',
                     'HD7870.Sapphire.2048.original.rom', 'HD7970.XFX.3072.120715.rom', 'R9280X.Sapphire.3072.140727.rom'):
            document, tables = self.open(name)
            stock = self.driver_voltages(document)
            for binding, _ in [target for table in tables.values() for target in table.targets.values()]:
                if not 0xff00 <= binding.original <= 0xffff or not binding.key.endswith(('/VDDC', '/Voltage')):
                    continue
                self.assertRegex(binding.key, 'pp/clocks/./VDDC')
                index = int(binding.key.split('/')[2])
                for number in (850, 900, 950, 1000, 1100):
                    if document.voltage_problem(binding, number):
                        continue
                    with self.subTest(name, index=index, number=number):
                        document.set_values({binding.key: number})
                        voltages = self.driver_voltages(document)
                        document.undo()
                        self.assertIn(number, voltages.pop(index))
                        for i, found in voltages.items():
                            # Others can follow this record, but never get more than before.
                            stored = document.by_key[f'pp/clocks/{i}/VDDC'].value
                            self.assertLessEqual(found, stock[i] | {number, stored})
                            self.assertLessEqual(max(found), max(*stock[i], number))
                        cells += 1
        self.assertGreaterEqual(cells, 15)

    def test_a_record_above_the_dependency_table_needs_the_fastest_state_first(self) -> None:
        document, tables = self.open('HD6970.Powercolor.2048.110110.rom')
        fastest, video = (self.cell(tables, f'pp/clocks/{i}/VDDC') for i in (3, 4))
        with patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
            video[0].item(*video[1]).setText('1100')
            self.assertIn('clock record 3', warning.call_args[0][2])
            fastest[0].item(*fastest[1]).setText('1100')
            video[0].item(*video[1]).setText('1100')
            warning.assert_called_once()
        voltages = self.driver_voltages(document)
        self.assertEqual([voltages[3], voltages[4]], [{1100}, {1100}])

    def test_cells_that_follow_another_are_read_only(self) -> None:
        for name, keys in {
                'HD6970.ATI.2048.101124.rom': ['pp/vddc_sclk_dependency/2/Voltage'],
                'HD6970.Powercolor.2048.110110.rom': ['pp/vddc_sclk_dependency/2/Voltage', 'pp/clocks/0/VDDC'],
                'R9290X.Asus.4096.140805.rom': [f'pp/vddc_mclk_dependency/{i}/Voltage' for i in range(1, 8)]}.items():
            document, tables = self.open(name)
            shown = {target[0].key for table in tables.values() for target in table.targets.values()}
            with self.subTest(name):
                self.assertFalse(shown & set(keys))

    def test_other_clocks_follow_the_core_voltage(self) -> None:
        document, tables = self.open('R9290X.Asus.4096.140805.rom')
        table, cell = self.cell(tables, 'pp/vddc_sclk_dependency/7/Voltage')
        keys = [f'pp/{section}/7/Voltage' for section in ('vddc_mclk_dependency', 'vce_limits', 'uvd_limits', 'samu', 'acp')]
        for text, value in (('1100', 1100), ('1150', 1150), ('', 0xff08)):
            table.item(*cell).setText(text)
            self.assertEqual([document.by_key[key].value for key in keys], [value] * 5)

    def test_links_survive_a_saved_project(self) -> None:
        document, tables = self.open('R9290X.Asus.4096.140805.rom')
        table, cell = self.cell(tables, 'pp/vddc_sclk_dependency/7/Voltage')
        keys = [f'pp/{section}/7/Voltage' for section in ('vddc_mclk_dependency', 'vce_limits', 'uvd_limits', 'samu', 'acp')]
        table.item(*cell).setText('1100')
        document.set_values({keys[1]: 1120})  # This one no longer follows.
        document = EditorDocument.from_project(json.loads(document.project_bytes()))
        for value in (1150, 0xff08):
            document.set_values({'pp/vddc_sclk_dependency/7/Voltage': value})
            self.assertEqual([document.by_key[key].value for key in keys], [value, 1120, value, value, value])

    def test_impossible_voltages_are_rejected(self) -> None:
        for name, key in (('R9290X.Asus.4096.140805.rom', 'pp/vddc_sclk_dependency/7/Voltage'),
                          ('HD7870.Sapphire.2048.original.rom', 'pp/clocks/0/VDDC'),
                          ('HD7870.Sapphire.2048.original.rom', 'voltage/vddc_mv'),
                          ('R9380X.Asus.4096.151105.rom', 'pp/vddgfx_lookup/7/Vdd')):
            document, _ = self.open(name)
            for value in (110, 4000, 0xfffe, 0xffff):
                with self.subTest(name, key=key, value=value), self.assertRaises(ValueError):
                    document.set_values({key: value})
            self.assertFalse(document.changes())

    def test_the_raw_regulator_field_updates_the_tables(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        states, lookup = tables['Core / memory clock records'], tables['VDDC voltage lookup']
        self.assertEqual(self.values(states, 'VDDC (mV)')[1], 'VDDC-1 · 825')
        document.set_values({'voltage/objects/0/lut/5/i2c_reg_data': 151})
        self.assertEqual(self.values(states, 'VDDC (mV)')[1], 'VDDC-1 · 1250')
        self.assertEqual(self.values(lookup, 'Regulator output (mV)')[1], '1250')
        document.undo()
        self.assertEqual(self.values(states, 'VDDC (mV)')[1], 'VDDC-1 · 825')
        document.set_values({'voltage/levels/vddc_1': 151})
        self.assertEqual(document.by_key['voltage/objects/0/lut/5/i2c_reg_data'].value, 151)

    def test_the_voltage_of_a_dependency_table(self) -> None:
        document, tables = self.open('HD6970.ATI.2048.101124.rom')
        table, cell = self.cell(tables, 'pp/clocks/2/VDDC')
        with patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
            table.item(*cell).setText('850')
            self.assertIn('1000 mV of a VDDC dependency table', warning.call_args[0][2])
        self.assertFalse(document.changes())
        document.set_values({'pp/clocks/2/VDDC': 850})  # As in Registers
        self.assertEqual(table.item(*cell).text(), '850 → VDDC-0 · 1000')
        self.assertIn('dependency table', table.item(*cell).toolTip())

    def test_records_whose_voltage_the_driver_ignores(self) -> None:
        document, tables = self.open('HD7770.Asus.2048.130410.rom')
        self.assertEqual([document.uses_voltage(index) for index in range(6)], [True, False, False, True, True, True])
        table, cell = self.cell(tables, 'pp/clocks/1/VDDC')
        self.assertIn('does not use the voltage', table.item(*cell).toolTip())

    def test_an_id_counts_as_its_highest_voltage(self) -> None:
        document, tables = self.open('HD6970.Powercolor.2048.110110.rom')
        document.set_values({'pp/clocks/2/VDDC': 0xff01})
        # A lower level of the same state has an ID whose voltage is not in the BIOS.
        self.assertIn('0xff01', document.voltage_problem(document.by_key['pp/clocks/3/VDDC'], 1100))

    def test_the_hd_7000_driver_lowers_the_lower_levels(self) -> None:
        document, tables = self.open('HD7970.XFX.3072.120715.rom')
        states = tables['Core / memory clock records']
        self.assertEqual(document.voltage_problem(document.by_key['pp/clocks/1/VDDC'], 1050),
                         'The driver would use the 950 mV of clock record 2, which is a higher level of the same state. '
                         'Enter at most 950, or change that first.')
        document.set_values({'pp/clocks/1/VDDC': 1050})  # As in Registers
        voltages = self.driver_voltages(document)
        self.assertEqual([voltages[1], voltages[2]], [{950}, {950, 1170}])
        # The video state uses record 2 as a lower level of record 0.
        self.assertEqual(self.values(states, 'VDDC (mV)')[1:3], ['1050 → 950', '950 (video ≤ 1175)'])
        document, tables = self.open('R9280X.Sapphire.3072.140727.rom')
        table, cell = self.cell(tables, 'pp/clocks/6/VDDC')
        # The driver does not replace the ID in the dependency table, so the record gets the voltage of the fastest state.
        for voltage in (1200, 1100):
            document.set_values({'voltage/vddc_mv': voltage})
            self.assertEqual(self.driver_voltages(document)[6], {1175})
            self.assertEqual(table.item(*cell).text(), 'ID 0xff01 → ID 0xff02 · ≤ 1256')
        document.set_values({'pp/clocks/0/VDDC': 950})
        self.assertEqual(self.driver_voltages(document)[6], {950})
        self.assertEqual(table.item(*cell).text(), 'ID 0xff01 → VDDC-3 · 950')
        table.item(*cell).setText('ID 0xff01')  # The list and the cell still accept the ID.
        self.assertEqual(document.by_key['pp/clocks/6/VDDC'].value, 0xff01)

    def test_vddci_follows_the_same_rules(self) -> None:
        document, tables = self.open('HD6970.ATI.2048.101124.rom')
        table, cell = self.cell(tables, 'pp/clocks/2/VDDCI')
        with patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
            table.item(*cell).setText('950')
            self.assertIn('1150 mV of a VDDCI dependency table', warning.call_args[0][2])
        document.set_values({'pp/clocks/2/VDDCI': 950})
        self.assertEqual({vddci for _, vddci in clock_record_voltages(document.build())[2]}, {1150})
        self.assertEqual(table.item(*cell).text(), '950 → VDDCI-3 · 1150')
        # A dependency above the limit of the fastest state gives this limit, even if the record asks for more.
        document.set_values({'pp/clocks/0/VDDCI': 950, 'pp/clocks/2/VDDCI': 1000})
        self.assertEqual({vddci for _, vddci in clock_record_voltages(document.build())[2]}, {950})
        self.assertEqual(table.item(*cell).text(), '1000 → VDDCI-1 · 950')
        # VDDCI also raises VDDC, by its number and not by the highest voltage that the card can give.
        document, _ = self.open('HD7770.Asus.2048.130410.rom')
        document.set_values({'pp/clocks/3/VDDCI': 1150})
        self.assertEqual({voltage.value for voltage in document.record_voltages(3, 'VDDC')}, {950})

    def test_an_id_selects_the_first_level_in_the_order_of_the_bios(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        document.set_values({'voltage/vddc_mv': 875})
        states, lookup = tables['Core / memory clock records'], tables['VDDC voltage lookup']
        self.assertEqual(self.values(states, 'VDDC (mV)')[0], 'ID 0xff01 · 900')
        document.set_values({'voltage/vddc_mv': 1153})
        self.assertEqual(self.values(states, 'VDDC (mV)')[0], 'ID 0xff01 · 1150')
        self.assertEqual(self.values(lookup, 'Regulator output (mV)')[3], '1153 → 1150')
        document.set_values({'voltage/vddc_mv': 875})
        self.assertEqual(self.values(lookup, 'Name in the driver and PowerPlay (mV)')[3], '875 (never used)')

    def test_an_id_selects_a_voltage_of_the_pins(self) -> None:
        document, tables = self.open('HD7970.XFX.3072.120715.rom')
        states, (lookup, cell) = tables['Core / memory clock records'], self.cell(tables, 'voltage/vddc_mv')
        self.assertEqual(self.values(states, 'VDDC (mV)')[0], 'ID 0xff01 · ≤ 1175')
        for voltage, shown in ((1060, 1125), (1200, 'none')):
            document.set_values({'voltage/vddc_mv': voltage})
            self.assertEqual(lookup.item(*cell).text(), f'{voltage} → {shown}')
            self.assertEqual(self.values(states, 'VDDC (mV)')[0], f"ID 0xff01 {'·' if voltage < 1175 else '→'} {shown}")
        with patch('radeation_qt.curve_table.QMessageBox.warning') as warning:
            lookup.item(*cell).setText('1300')
            self.assertIn('The highest VDDC of this card is 1175 mV', warning.call_args[0][2])

    def test_a_record_of_several_states_shows_all_voltages(self) -> None:
        document, tables = self.open('HD7970.XFX.3072.120715.rom')
        document.set_values({'voltage/vddc_mv': 1125})
        self.assertEqual(self.driver_voltages(document)[2], {950, 1170})
        table, cell = self.cell(tables, 'pp/clocks/2/VDDC')
        self.assertEqual(table.item(*cell).text(), '950 (video 1125)')
        self.assertIn('During video playback, the driver uses the voltage of clock record 0', table.item(*cell).toolTip())

    def test_what_an_id_gives_follows_from_the_bytes(self) -> None:
        document, tables = self.open('R9280X.Sapphire.3072.140727.rom')
        document.set_values({'voltage/vddc_boost_mv': 1150})
        # The first level with at least 1150 mV is the one of the other ID, which still depends on the chip.
        self.assertEqual(self.values(tables['Core / memory clock records'], 'VDDC (mV)')[0], 'ID 0xff02 · ≤ 1200')
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        document.set_values({'voltage/vddc_mv': 1154})
        for document in (document, EditorDocument._from_rom(document.build())):
            tables = {series.title: CurveTable(document, series) for series in curves(document)}
            self.assertEqual(self.values(tables['Core / memory clock records'], 'VDDC (mV)')[0], 'ID 0xff01 · 1156.25')
            self.assertEqual(self.values(tables['VDDC voltage lookup'], 'Regulator output (mV)')[3], '1154 → 1156.25')
        # A regulator level with the name of the ID comes first and has its own voltage.
        document.set_values({'voltage/vddc_mv': 900, 'voltage/levels/vddc_2': 127})
        self.assertEqual(self.values(tables['Core / memory clock records'], 'VDDC (mV)')[0], 'ID 0xff01 · 1100')
        # Chips with a low voltage for the ID select another level, which can give more than the highest voltage of the ID.
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        document.set_values({'voltage/objects/1/lut/2/voltage_level_mv': 1125, 'voltage/levels/vddc_2': 159})
        self.assertEqual(self.values(tables['Core / memory clock records'], 'VDDC (mV)')[0], 'ID 0xff01 · ≤ 1300')
        document, tables = self.open('HD7970.XFX.3072.120715.rom')
        table, cell = self.cell(tables, 'pp/clocks/0/VDDC')
        table.item(*cell).setText('1100')
        self.assertEqual(self.values(table, 'VDDC (mV)')[:3], ['1100 → 1125', '850', '950 (video 1125)'])

    def test_any_raw_regulator_code_has_a_voltage(self) -> None:
        for code, voltage in ((78, '793.75'), (255, '1900')):
            document, tables = self.open('HD7870.Sapphire.2048.original.rom')
            document.set_values({'voltage/objects/0/lut/5/i2c_reg_data': code})
            self.assertEqual(self.values(tables['Core / memory clock records'], 'VDDC (mV)')[1], f'VDDC-1 · {voltage}')
            self.assertEqual(self.values(tables['VDDC voltage lookup'], 'Regulator output (mV)')[1], voltage)

    def test_the_editor_and_the_driver_agree(self) -> None:
        values = {'VDDC': (850, 950, 1050, 1150), 'VDDCI': (850, 950, 1100), 'Voltage': (900, 1100),
                  'EngineClock': (30000, 120000), 'MemoryClock': (30000, 160000), 'Clock': (40000, 130000)}
        for name in ('HD6970.ATI.2048.101124.rom', 'HD7770.Asus.2048.130410.rom', 'HD7870.Sapphire.2048.original.rom',
                     'HD7970.XFX.3072.120715.rom', 'R9280X.Sapphire.3072.140727.rom'):
            document, _ = self.open(name)
            known = {label.leakage_id: label.voltage for label in document.voltage_labels()['VDDC']}
            known |= {value: field.value for value, field in _leakage_voltages(document).items()}
            keys = [key for key in document.by_key if key.startswith(('pp/clocks/', 'pp/vddc')) and key.rsplit('/')[-1] in values]
            for i, key in enumerate(keys):
                number = values[key.rsplit('/')[-1]][i % 2]
                if allowed := document.by_key[key].entry.get('allowed_values'):
                    number = allowed[i % len(allowed)]
                document.set_values({key: number}, adjust=False)
                if i % 3 == 2:  # Keep the other edits, so that they can affect each other.
                    for index, voltages in clock_record_voltages(document.build(), known).items():
                        for rail, expected in zip(('VDDC', 'VDDCI'), zip(*voltages)):
                            found = {known.get(value, value) for value, *_ in document.record_voltages(index, rail)}
                            with self.subTest(name, edits=i + 1, index=index, rail=rail):
                                self.assertEqual(found, set(expected))

    def test_the_voltage_of_an_id_can_change(self) -> None:
        document, tables = self.open('HD7870.Sapphire.2048.original.rom')
        table, cell = self.cell(tables, 'voltage/vddc_mv')
        table.item(*cell).setText('1200')
        self.assertEqual((table.item(*cell).text(), document.by_key['voltage/vddc_mv'].value), ('1200', 1200))

    def test_the_pin_of_an_x1600_without_clocks(self) -> None:
        self.assertEqual(list(self.open('X1600Pro.Gigabyte.256.060313.rom')[1]), ['Startup voltage'])

    def test_warning_for_chips_that_adjust_their_voltage(self) -> None:
        for name, warned in (('RX580.Asus.8192.170328.rom', True), ('RX480.MSI.8192.161128_1.rom', True),
                             ('R9380X.Asus.4096.151105.rom', False), ('R9290X.Asus.4096.140805.rom', False)):
            with self.subTest(name):
                self.assertEqual(any(series.warning for series in curves(EditorDocument.load(BIOS / name))), warned)

    def test_voltages_from_pins_without_a_regulator_level(self) -> None:
        document, tables = self.open('HD7970.XFX.3072.120715.rom')
        states = tables['Core / memory clock records']
        cell = self.row(states, 'VDDC (mV)'), 1
        states.item(*cell).setText('1100')
        self.assertEqual(states.item(*cell).text(), '1100 → 1125')
        self.assertIn(1175, states.names[cell][0])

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
