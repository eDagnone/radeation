"""Voltage levels in the regulator chips of HD 4800 to R9 200 cards."""
from pathlib import Path
import unittest
from unittest.mock import patch

from radeation_cli import engine
from radeation_cli.atombios.regulators import _CHIPS, formula_matches, labels, levels
from radeation_cli.binary import BiosError, Image
from radeation_qt.document import EditorDocument
from radeation_qt.exact_voltages import exact_voltage

BIOS = Path(__file__).resolve().parents[1] / 'bios'
# The voltages that the chips give at levels 0 to 3
CARDS = {
    'ATI Radeon HD 4870__RV770_sapphire.rom': {'VDDC': [1100, 1162.5, 1200, 1262.5]},
    'ATI Radeon HD 4890__ATI Radeon HD 4890.rom': {'VDDC': [925, 1050, 1187.5, 1312.5], 'Regulator 2': [1200] * 4},
    'HD5870.Asus.1024.090914.rom': {'VDDC': [1150, 950, 1062.5, 1162.5, 1125], 'VDDCI': [1150, 1100, 1000, 950]},
}


def find(pattern: str) -> list[Path]:
    return sorted(path for path in BIOS.glob(pattern) if path.suffix.lower() in ('.rom', '.bin', '.vbi'))


@unittest.skipUnless((BIOS / 'HD5870.Asus.1024.090914.rom').exists(), 'The reference BIOS files are optional')
class RegulatorTests(unittest.TestCase):

    def test_stock_voltages(self) -> None:
        for name, expected in CARDS.items():
            data = (BIOS / name).read_bytes()
            rails = {}
            for level in levels(Image(data)):
                rails.setdefault(level.rail, []).append(level.voltages[data[level.offset]])
            with self.subTest(name):
                self.assertEqual(rails, expected)

    def test_voltages_match_the_labels_of_the_bios(self) -> None:
        cards = 0
        for path in find('*'):
            data = path.read_bytes()
            try:
                found, names = levels(Image(data, strict=False)), labels(Image(data, strict=False))
            except BiosError:
                continue
            cards += bool(found)
            near = [any(abs(level.voltages[data[level.offset]] - label.voltage) <= 20
                        for label in names[level.rail] if label.number == level.number)
                    for level in found if level.rail in names]
            with self.subTest(path.name):
                self.assertLessEqual(near.count(False), 2)  # Two cards have levels with another label.
        self.assertGreaterEqual(cards, 13)

    def test_only_the_formula_of_the_right_chip_matches(self) -> None:
        cards = 0
        for path in find('*'):
            try:
                image = Image(path.read_bytes(), strict=False)
                if not levels(image):
                    continue
            except BiosError:
                continue
            cards += 1
            with self.subTest(path.name):
                self.assertTrue(formula_matches(image))
                matches = set()
                for formula in _CHIPS.values():
                    with patch.dict(_CHIPS, {key: formula._replace(registers=chip.registers) for key, chip in _CHIPS.items()}):
                        if formula_matches(image):
                            matches.add((formula.base, formula.step))
                self.assertEqual(len(matches), 1)
        self.assertGreaterEqual(cards, 13)

    def test_no_exact_voltage_for_another_chip(self) -> None:
        document = EditorDocument.load(BIOS / 'HD7870.Sapphire.2048.original.rom')
        state = document.by_key['pp/clocks/0/VDDC']
        self.assertTrue(exact_voltage(document, state, 1100)[0])
        with patch.dict(_CHIPS, {(8, 0x60): _CHIPS[8, 0x60]._replace(base=450)}):
            document = EditorDocument.load(BIOS / 'HD7870.Sapphire.2048.original.rom')
            edits, reason = exact_voltage(document, document.by_key['pp/clocks/0/VDDC'], 1100)
        self.assertIsNone(edits)
        self.assertIn('another chip', reason)

    def test_edits_change_only_the_levels(self) -> None:
        for name in ('ATI Radeon HD 4870__RV770_sapphire.rom', 'HD5870.Asus.1024.090914.rom',
                     'HD6970.ATI.2048.101124.rom', 'HD7870.Sapphire.2048.original.rom', 'R9280X.Sapphire.3072.140727.rom'):
            data = (BIOS / name).read_bytes()
            document = EditorDocument(engine.export_document(data))
            fields = [binding for binding in document.bindings
                      if 'voltage/levels/' in binding.key or 'voltage/regulator_levels/' in binding.key]
            found = levels(Image(data))
            with self.subTest(name):
                self.assertEqual([binding.value for binding in fields], [data[level.offset] for level in found])
                edits = {binding.key: next(code for code in binding.entry['allowed_values'] if code != data[level.offset])
                         for binding, level in zip(fields, found)}
                document.set_values(edits, adjust=False)
                output = document.build()
                expected = bytearray(data)
                for level, code in zip(found, edits.values()):
                    expected[level.offset] = code
                expected[0x21] = output[0x21]
                self.assertEqual(output, bytes(expected))
                self.assertEqual(sum(output[:output[2] * 512]) % 256, 0)
                reopened = EditorDocument(engine.export_document(output))
                self.assertEqual({key: reopened.by_key[key].value for key in edits}, edits)
                with self.assertRaises(ValueError):
                    document.set_values({next(iter(edits)): 255})

    def test_the_raw_fields_of_the_levels_stay_editable(self) -> None:
        data = (BIOS / 'HD7870.Sapphire.2048.original.rom').read_bytes()
        export = engine.export_document(data)
        for name in ('voltage_level_mv', 'i2c_reg_index', 'i2c_slave_addr', 'gpio_mask_val'):
            document = EditorDocument(export, rom=data)
            field = [binding for binding in document.bindings if binding.name == name][-1]
            with self.subTest(name):
                document.set_values({field.key: field.value + 1}, adjust=False)
                self.assertNotEqual(document.build(), data)

    def test_cards_without_levels(self) -> None:
        for name in ('RX480.MSI.8192.161128_1.rom', 'ATI Radeon X1600 PRO__X1600PRO.VBI'):
            with self.subTest(name):
                self.assertEqual(levels(Image((BIOS / name).read_bytes())), [])


if __name__ == '__main__':
    unittest.main()
