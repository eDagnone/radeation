"""Pixel pipes that the BIOS of X800 to X1950 cards turns off."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import sys
import unittest

ROOT = Path(os.environ.get('RADEATION_TEST_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radeation_cli import engine
from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.binary import BiosError, Image
from radeation_cli.pixel_pipes import KEY
from radeation_cli.rabit_integrity import checksums_match, normalize
from tools.gcn_oracle.execute_atom_ir import Machine

# The offset of the number of groups to turn off, the groups of the chip and those that the BIOS disables.
LIMITED = {
    'X800GTO.Sapphire.256.050823.rom': (0x7a, 4, 0b1000),
    'X800GTO2.Sapphire.256.050823.BluePCB.rom': (0x7a, 4, 0b1000),
    'X800GTO.Palit.256.060502.AGP.rom': (0x7a, 4, 0b1000),
    'X800GT.Sapphire.256.050628.rom': (0x7a, 4, 0b1010),
    'X800GT.PowerColor.256.050726.rom': (0x7a, 4, 0b1010),
    'X1800GTO.MSI.256.051028.rom': (0x7c, 4, 0b1000),
    'X1900GT.Sapphire.256.060315.rom': (0x7c, 4, 0b1000),
    'X1650XT.PowerColor.256.060725.rom': (0x7c, 3, 0b010),
}
COMPLETE = ('ATI Radeon X800 GTO__R480_sapphire_gto2limitededition.rom', 'X800XL.HIS.256.050112.rom',
            'X850XT.ATI.256.041117.rom', 'X1800XT.PowerColor.256.051123.rom', 'X1900XT.Sapphire.512.060331.rom')
OTHERS = ('X800Pro.MSI.256.040719.AGP.rom', 'X700Pro.Sapphire.256.050502.rom', 'X1300Pro.Asus.256.060428.rom',
          'X1600XT.Sapphire.256.051202.rom', 'X1650.Asus.512.070111.rom', 'X1950Pro.Asus.256.060831.rom',
          'ATI Radeon X1950 GT__sapphire_X1950GT.VBI', 'Mobility Radeon X1400 (7145)__oprom_0.rom')
PIPE_SELECT = 0x100b
# GB_PIPE_SELECT as owners posted it for these groups, without the bits for fused-off groups.
POSTED = {0b0000: 0x3fe4, 0b1000: 0x2724, 0b0100: 0x2b84, 0b0010: 0x2d46, 0b0001: 0x2e48,
          0b1100: 0x1344, 0b1010: 0x1550, 0b0110: 0x1940, 0b1001: 0x1650}


def read(name: str) -> bytes:
    return (ROOT / 'bios' / name).read_bytes()


def disabled(data: bytes) -> int | None:
    return next((field['value'] for field in engine.export_document(data)['fields'] if field['path'] == KEY), None)


def edit(data: bytes, value: int) -> bytes:
    export = engine.export_document(data)
    return engine.import_document(dict(export, fields=[
        dict(field, value=value) if field['path'] == KEY else field for field in export['fields']]))


class Pipes(Machine):
    """Runs the register setup with a start value of GB_PIPE_SELECT."""
    def __init__(self, data: bytes, program: dict, select: int) -> None:
        super().__init__(data, program)
        self.start = select
        self.registers = {PIPE_SELECT: select}
        self.call(2)

    def call(self, index: int, *args) -> None:
        if index in (2, 9):  # The other tables wait for the hardware.
            super().call(index, *args)

    def physical_read(self, domain: str, address: int) -> int:
        return self.registers.get(address, 0) if domain == 'MMIO' else 0

    def physical_write(self, domain: str, address: int, value: int) -> None:
        if address == PIPE_SELECT:  # The fuses set bits 12 to 17. Bit 18 makes the GPU choose the rest, and reads as 0.
            value = self.start if value & 0x40000 else self.start & 0x3f000 | value & 0xfff
        if domain == 'MMIO':
            self.registers[address] = value


@unittest.skipUnless(all((ROOT / 'bios' / name).exists() for name in (*LIMITED, *COMPLETE, *OTHERS)), 'X800 and X1000 ROMs absent')
class PixelPipeTests(unittest.TestCase):
    def test_source_values(self) -> None:
        for name, (_, _, expected) in LIMITED.items():
            self.assertEqual(disabled(read(name)), expected, name)
        self.assertEqual([disabled(read(name)) for name in COMPLETE], [0] * len(COMPLETE))
        self.assertEqual([disabled(read(name)) for name in OTHERS], [None] * len(OTHERS))

    def test_every_choice(self) -> None:
        for name in ('X800GTO.Sapphire.256.050823.rom', 'X1800GTO.MSI.256.051028.rom', 'X1650XT.PowerColor.256.060725.rom'):
            offset, total, stock = LIMITED[name]
            data = read(name)
            for value in range((1 << total) - 1):
                if value == stock:
                    continue
                with self.subTest(name=name, disabled=value):
                    edited = edit(data, value)
                    self.assertEqual(disabled(edited), value)
                    self.assertTrue(checksums_match(edited))
                    self.assertEqual(sum(edited[:edited[2] * 512]) & 255, 0)
                    groups = (1 << total) - 1 & ~value
                    count = groups.bit_count()
                    self.assertEqual(edited[offset], data[offset] & 0xfc | 4 - count)
                    # The GPU starts with its own choice for this number of groups.
                    start = {4: 0x3fe4, 3: 0x2724, 2: 0x1550, 1: 0x0100}[count]
                    program = decompile_rom(edited).to_dict()
                    after = Pipes(edited, program, start).registers[PIPE_SELECT]
                    self.assertEqual(after >> 8, count - 1 << 4 | groups)
                    if total == 4 and value in POSTED:
                        self.assertEqual(after, POSTED[value])
                    for fused in (0x12b84, 0x6e48, 0x31344, (count + 2) % 4 << 12 | 0x724):
                        self.assertEqual(Pipes(edited, program, fused).registers[PIPE_SELECT], fused)
                    # A later edit can undo it.
                    enabled = edit(edited, 0) if value else edited
                    self.assertEqual(enabled, edit(data, 0))

    def test_full_unlock_changes_only_the_number_and_the_checksums(self) -> None:
        for name, (offset, total, _) in LIMITED.items():
            with self.subTest(name=name):
                data = read(name)
                header = int.from_bytes(data[0x48:0x4a], 'little')
                integrity = int.from_bytes(data[header + 14:header + 16], 'little')
                edited = edit(data, 0)
                changed = {i for i, (a, b) in enumerate(zip(data, edited, strict=True)) if a != b}
                self.assertLessEqual(changed, {offset, 0x21, *range(integrity, integrity + 4)})
                if LIMITED[name][2] == 0b1000:  # The CRC of the Palit BIOS is already wrong in the source.
                    self.assertEqual(edit(edited, 0b1000), normalize(data))

    def test_invalid_edits_are_rejected(self) -> None:
        for name, value in (('X1650XT.PowerColor.256.060725.rom', 7), ('X800GTO.Sapphire.256.050823.rom', 15)):
            with self.assertRaises(BiosError):
                edit(read(name), value)

    def test_a_changed_table_is_refused(self) -> None:
        edited = bytearray(edit(read('X800GTO.Sapphire.256.050823.rom'), 1))
        offset, _ = Image(bytes(edited)).command(9)
        edited[offset + 39] ^= 1
        self.assertIsNone(disabled(bytes(edited)))

    def test_no_room_for_the_table(self) -> None:
        data = read('X800GTO.Sapphire.256.050823.rom')
        image = Image(data)
        directory = image.u16(image.header + 30)
        end = max(table['offset'] + table['size'] for table in image.tables)
        for at, value in ((directory, (4 + 2 * 9).to_bytes(2, 'little')), (end + 20, b'\0')):
            changed = bytearray(data)
            changed[at:at + len(value)] = value
            self.assertIsNone(disabled(bytes(changed)))

    def test_rabit_save_with_a_new_device_id_keeps_the_choice(self) -> None:
        export = engine.export_document(read('X1800XT.PowerColor.256.051123.rom'))
        for value in (1, 8):
            values = {KEY: value, 'pci.device_id': 0x7109}
            edited = engine.import_document(dict(export, fields=[
                dict(field, value=values.get(field['path'], field['value'])) for field in export['fields']]), save_mode='rabit')
            self.assertEqual(disabled(edited), value)

    def test_section(self) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except ModuleNotFoundError as error:
            raise unittest.SkipTest('Install requirements-qt.txt for the page check') from error
        from radeation_qt.document import EditorDocument
        from radeation_qt.unlocking import UnlockingPage, sections
        from radeation_qt.pixel_pipes import PixelPipes
        app = QApplication.instance() or QApplication([])
        for name, (_, total, stock) in LIMITED.items():
            with self.subTest(name=name):
                document = EditorDocument.load(ROOT / 'bios' / name)
                page = UnlockingPage(document)
                self.addCleanup(page.deleteLater)
                section = page.findChild(PixelPipes)
                switches = section.switches[KEY]

                def shown() -> int:
                    return sum(1 << bit for bit, switch in enumerate(switches) if not switch.isChecked())

                self.assertEqual((len(switches), shown()), (total, stock))
                for bit, switch in enumerate(switches):
                    switch.click()
                    self.assertEqual((document.by_key[KEY].value, shown()), (stock ^ 1 << bit,) * 2)
                    self.assertEqual([b.key for b in document.bindings if b.editable and b.value != b.original], [KEY])
                    switch.click()
                    self.assertEqual(document.build(), document.original_rom)
                document.set_values({KEY: (1 << total) - 2}, 'Registers')
                self.assertEqual((section.status.text(), switches[0].isEnabled()), (f'4 of {4 * total} on', False))
        for name in OTHERS:
            self.assertEqual(sections(EditorDocument.load(ROOT / 'bios' / name)), [], name)
        app.processEvents()


if __name__ == '__main__':
    unittest.main()
