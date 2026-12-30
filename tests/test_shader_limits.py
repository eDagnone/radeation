"""Shader limits, by running the edited BIOS's own code for each state of the fuses."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import sys
import unittest

ROOT = Path(os.environ.get('RADEATION_TEST_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radeation_cli import gcn
from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.binary import BiosError, Image
from radeation_cli.memory_channels import _command
from radeation_cli.shader_limits import DOUBLE, ENGINES, UNITS, limits, shaders
from tools.gcn_oracle.execute_atom_ir import Machine

TONGA = ROOT / 'bios/R9285.Gigabyte.2048.F4.rom'
HAWAII = ROOT / 'bios/R9290X.Asus.4096.140805.rom'
OTHERS = ('R9380X.Asus.4096.151105.rom', 'RX480.MSI.8192.161128_1.rom', 'HD7970.XFX.3072.120715.rom')
SELECT, FUSES, USER = 0xc200, 0x226f, 0x2270  # GRBM_GFX_INDEX, CC_ and GC_USER_SHADER_ARRAY_CONFIG


class Shaders(Machine):
    """Keeps a user register for each shader engine. Registers 0 and 1 are an index and its data."""
    def __init__(self, data: bytes, fuses: list[int]) -> None:
        super().__init__(data, decompile_rom(data).to_dict())
        self.fuses, self.user, self.registers = fuses, [0] * ENGINES, {}

    def call(self, index: int, *args) -> None:
        if index in (0, 20, 32, 35):  # The others wait for the hardware, and do not use these registers.
            super().call(index, *args)

    def engines(self) -> list[int]:
        select = self.registers.get(SELECT, 0)
        return list(range(ENGINES)) if select >> 31 else [select >> 16 & 0xff]

    def physical_read(self, domain: str, address: int) -> int:
        if domain == 'MMIO' and address == 1:
            address = self.registers[0] >> 2
        if address in (FUSES, USER):
            return (self.fuses if address == FUSES else self.user)[self.engines()[0]]
        return self.registers.get(address, 0)

    def physical_write(self, domain: str, address: int, value: int) -> None:
        if domain == 'MMIO' and address == 1:
            address = self.registers[0] >> 2
        if address == USER:
            for engine in self.engines():
                self.user[engine] = value
        elif domain == 'MMIO':
            self.registers[address] = value


def run_init(data: bytes, fuses: list[int]) -> list[int]:
    machine = Shaders(data, fuses)
    machine.call(0)
    return machine.user


def edit(data: bytes, key: str, value: int) -> bytes:
    export = gcn.export_document(data)
    return gcn.import_document(dict(export, fields=[
        dict(field, value=value) if field['path'] == key else field for field in export['fields']]))


def entries(data: bytes) -> dict:
    return {field['path']: field for field in gcn.export_document(data)['fields']}


@unittest.skipUnless(all(path.exists() for path in (TONGA, HAWAII)), 'GCN ROM fixtures absent')
class ShaderLimitTests(unittest.TestCase):
    def test_removing_the_unit_limit_keeps_every_working_unit(self) -> None:
        data = TONGA.read_bytes()
        limit, = limits(entries(data))
        self.assertEqual((limit.key, limit.stock, limit.unlocked), (UNITS, 7, 8))
        edited = edit(data, UNITS, 8)
        self.assertEqual(sum(a != b for a, b in zip(data, edited)), 2, 'Only the limit and the checksum change')
        for fused in ([0, 0, 0, 0], [1, 0x80, 0, 8], [1, 1, 1, 1]):
            counts = []
            for rom in (data, edited):
                off = [user >> 16 | fuse for user, fuse in zip(run_init(rom, [fuse << 16 for fuse in fused]), fused)]
                counts.append([8 - mask.bit_count() for mask in off])
            self.assertEqual(counts, [[7] * 4, [8 - mask.bit_count() for mask in fused]])
        self.assertEqual([shaders(7, 8, 0), shaders(8, 8, 0), shaders(8, 8, 1)], [1792, 2048, 1792])

    def test_removing_the_double_precision_limit(self) -> None:
        data = HAWAII.read_bytes()
        limit, = limits(entries(data))
        self.assertEqual((limit.key, limit.stock, limit.unlocked), (DOUBLE, 2, 0))
        edited = edit(data, DOUBLE, 0)
        self.assertEqual(sum(a != b for a, b in zip(data, edited)), 2)
        self.assertEqual(run_init(data, [0] * 4), [4] * 4)
        self.assertEqual(run_init(edited, [0] * 4), [0] * 4)
        for rom in (data, edited):
            self.assertEqual(run_init(rom, [2] * 4), [0] * 4, 'The BIOS leaves a rate set by fuses alone')

    def test_other_values_are_rejected(self) -> None:
        for path, key, value in ((TONGA, UNITS, 9), (TONGA, UNITS, 6), (HAWAII, DOUBLE, 1)):
            with self.subTest(key=key, value=value), self.assertRaises(BiosError):
                edit(path.read_bytes(), key, value)

    def test_other_cards_have_no_limits(self) -> None:
        for name in OTHERS:
            if (ROOT / 'bios' / name).exists():
                self.assertEqual(limits(entries((ROOT / 'bios' / name).read_bytes())), [], name)

    def test_other_startup_code_has_no_limits(self) -> None:
        start = bytes.fromhex('451700' '5102')  # JUMP, DELAY_US, then the limit.
        for path, offset, value in ((TONGA, 0, b'\x55'), (TONGA, 11, b'\xff'), (TONGA, 10, b'\x05'),
                                    (HAWAII, 0, bytes.fromhex('550100'))):  # SET_REG_BLOCK 1
            with self.subTest(path=path.name, offset=offset):
                data = bytearray(path.read_bytes())
                at = data.index(start) + offset
                data[at:at + len(value)] = value
                self.assertEqual(limits(entries(bytes(data))), [])
        for path in (TONGA, HAWAII):
            for old, new in (('3a00005b', '3a01005b'), ('433a00', '433d00')):  # Select block 1, or jump past the reset.
                data = bytearray(path.read_bytes())
                offset, _ = _command(Image(bytes(data)), 35)
                at = data.index(bytes.fromhex(old), offset, offset + 62)
                data[at:at + len(new) // 2] = bytes.fromhex(new)
                self.assertEqual(limits(entries(bytes(data))), [])
        for path in (TONGA, HAWAII):  # The delay is editable, and must not hide the limit.
            data = bytearray(path.read_bytes())
            data[data.index(start) + 4] += 1
            self.assertEqual(limits(entries(bytes(data))), limits(entries(path.read_bytes())))

    def test_page(self) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except ModuleNotFoundError as error:
            raise unittest.SkipTest('Install requirements-qt.txt for the page check') from error
        from radeation_qt.app import MainWindow
        from radeation_qt.shader_limits import ShaderLimitsPage
        app = QApplication.instance() or QApplication([])
        for path, key, unlocked in ((TONGA, UNITS, 8), (HAWAII, DOUBLE, 0), (ROOT / 'bios' / OTHERS[0], '', 0)):
            window = MainWindow()
            self.assertTrue(window.open_path(path))
            index = next((i for i in range(window.tabs.count())
                          if window.tabs.tabText(i).startswith('Shader Limits')), None)
            if not key:
                self.assertIsNone(index)
                continue
            window.tabs.setCurrentIndex(index)
            window.show()
            app.processEvents()
            self.addCleanup(window.hide)
            document, (box,) = window.document, window.findChild(ShaderLimitsPage).boxes.values()
            self.assertFalse(box.isChecked())
            box.click()
            self.assertEqual(document.by_key[key].value, unlocked)
            self.assertEqual([b.key for b in document.bindings if b.editable and b.value != b.original], [key])
            document.undo()
            self.assertFalse(box.isChecked())
            box.click()
            box.click()
            self.assertEqual(document.build(), document.original_rom)


if __name__ == '__main__':
    unittest.main()
