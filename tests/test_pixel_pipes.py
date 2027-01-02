"""Pixel pipes that the BIOS of X800 to X1950 cards turns off."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import sys
import unittest

ROOT = Path(os.environ.get('RADEATION_TEST_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radeation_cli import engine
from radeation_cli.binary import BiosError
from radeation_cli.pixel_pipes import KEY, offers, pipes
from radeation_cli.rabit_integrity import checksums_match, normalize

# The offset of the value, and the pipes of the BIOS followed by those that can be set.
LIMITED = {
    'X800GTO.Sapphire.256.050823.rom': (0x7a, [12, 16]),
    'X800GTO2.Sapphire.256.050823.BluePCB.rom': (0x7a, [12, 16]),
    'X800GTO.Palit.256.060502.AGP.rom': (0x7a, [12, 16]),
    'X800GT.Sapphire.256.050628.rom': (0x7a, [8, 12, 16]),
    'X800GT.PowerColor.256.050726.rom': (0x7a, [8, 12, 16]),
    'X1800GTO.MSI.256.051028.rom': (0x7c, [12, 16]),
    'X1900GT.Sapphire.256.060315.rom': (0x7c, [12, 16]),
    'X1650XT.PowerColor.256.060725.rom': (0x7c, [8, 12]),
}
COMPLETE = (
    'ATI Radeon X800 GTO__R480_sapphire_gto2limitededition.rom', 'ATI Radeon X800 GT__powercolor.rom',
    'X800XL.HIS.256.050112.rom', 'X850XT.ATI.256.041117.rom', 'X800Pro.MSI.256.040719.AGP.rom',
    'X700Pro.Sapphire.256.050502.rom', 'X1800XT.PowerColor.256.051123.rom', 'X1900XT.Sapphire.512.060331.rom',
    'X1300Pro.Asus.256.060428.rom', 'X1600XT.Sapphire.256.051202.rom', 'X1650.Asus.512.070111.rom',
    'X1950Pro.Asus.256.060831.rom', 'ATI Radeon X1950 GT__sapphire_X1950GT.VBI',
    'Mobility Radeon X1400 (7145)__oprom_0.rom')


def read(name: str) -> bytes:
    return (ROOT / 'bios' / name).read_bytes()


def counts(data: bytes) -> list[int]:
    return [pipes(value) for field in engine.export_document(data)['fields'] if field['path'] == KEY
            for value in offers(field)]


def edit(data: bytes, value: int) -> bytes:
    export = engine.export_document(data)
    return engine.import_document(dict(export, fields=[
        dict(field, value=value) if field['path'] == KEY else field for field in export['fields']]))


@unittest.skipUnless(all((ROOT / 'bios' / name).exists() for name in (*LIMITED, *COMPLETE)), 'X800 and X1000 ROMs absent')
class PixelPipeTests(unittest.TestCase):
    def test_offers(self) -> None:
        for name, (_, expected) in LIMITED.items():
            self.assertEqual(counts(read(name)), expected, name)
        for name in COMPLETE:
            self.assertLessEqual(len(counts(read(name))), 1, name)

    def test_an_edit_changes_only_the_value_and_the_checksums(self) -> None:
        for name, (offset, expected) in LIMITED.items():
            data = read(name)
            header = int.from_bytes(data[0x48:0x4a], 'little')
            integrity = int.from_bytes(data[header + 14:header + 16], 'little')
            for count in expected[1:]:
                with self.subTest(name=name, count=count):
                    value = (16 - count) // 4
                    edited = edit(data, value)
                    self.assertEqual(edited[offset], data[offset] & 0xfc | value)
                    changed = {i for i, (a, b) in enumerate(zip(data, edited, strict=True)) if a != b}
                    self.assertLessEqual(changed, {offset, 0x21, *range(integrity, integrity + 4)})
                    self.assertTrue(checksums_match(edited))
                    self.assertEqual(sum(edited[:edited[2] * 512]) & 255, 0)
                    self.assertEqual(counts(edited), expected[expected.index(count):])
                    # The CRC of the Palit BIOS is already wrong in the source.
                    self.assertEqual(edit(edited, (16 - expected[0]) // 4), normalize(data))

    def test_more_pipes_than_the_chip_has_are_rejected(self) -> None:
        for name, value in (('X1650XT.PowerColor.256.060725.rom', 0), ('X800GTO.Sapphire.256.050823.rom', 4)):
            with self.assertRaises(BiosError):
                edit(read(name), value)

    def test_section(self) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except ModuleNotFoundError as error:
            raise unittest.SkipTest('Install requirements-qt.txt for the page check') from error
        from radeation_qt.document import EditorDocument
        from radeation_qt.experimental import ExperimentalPage, sections
        from radeation_qt.pixel_pipes import PixelPipes
        app = QApplication.instance() or QApplication([])
        for name in LIMITED:
            with self.subTest(name=name):
                document = EditorDocument.load(ROOT / 'bios' / name)
                page = ExperimentalPage(document)
                self.addCleanup(page.deleteLater)
                buttons = page.findChild(PixelPipes).buttons

                def selected() -> list[int]:
                    return [value for value, button in buttons.items() if button.isChecked()]

                stock, *others = buttons
                self.assertEqual(selected(), [stock])
                for value in others:
                    buttons[value].click()
                    self.assertEqual((document.by_key[KEY].value, selected()), (value, [value]))
                    self.assertEqual([b.key for b in document.bindings if b.editable and b.value != b.original], [KEY])
                    document.undo()
                    self.assertEqual(selected(), [stock])
                    buttons[value].click()
                    buttons[stock].click()
                    buttons[stock].click()
                    self.assertEqual(selected(), [stock])
                    self.assertEqual(document.build(), document.original_rom)
                if stock < 3:
                    document.set_values({KEY: 3}, 'Registers')
                    self.assertEqual(selected(), [])
        for name in COMPLETE:
            self.assertEqual(sections(EditorDocument.load(ROOT / 'bios' / name)), [], name)
        app.processEvents()


if __name__ == '__main__':
    unittest.main()
