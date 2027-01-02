"""Shader limits, by running the edited BIOS's own code for each state of the fuses."""
import json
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
from radeation_cli.memory_channels import _command
from radeation_cli.shader_limits import DOUBLE, ENGINE, UNIT, UNITS, Units
from tools.gcn_oracle.execute_atom_ir import Machine

BIOSES = ROOT / 'bios'
TONGA = BIOSES / 'R9285.Gigabyte.2048.F4.rom'
HAWAII = BIOSES / 'R9290X.Asus.4096.140805.rom'
CYPRESS = BIOSES / 'Radeon HD 5850 (6899)__kernel-bug-attachment-131971.rom'
CAYMAN = BIOSES / 'Radeon HD 6950 (6719)__2GBHD6950Bios_MOD.rom'
LIMITED = {  # Units of the GPU in each engine, the unit that the BIOS turns off in each engine, and the shaders before and after
    'RX 460': ('Radeon RX 460-560D (67ef)__113-C99401-M01_Micron.rom', 8, [7] * 2, 896, 1024),
    'RX 470': ('Radeon RX 470-480-570-570X-580-580X-590 (67df)__h570M14G_M01_mining_1950_sign.rom', 9, [8] * 4, 2048, 2304),
    'RX 580 2048SP': ('Radeon RX 580 2048SP (6fdf)__VBIOS4.ROM.rom', 9, [8] * 4, 2048, 2304),
    'RX 550': ('Radeon 540-540X-550-550X (699f)__Lexa.rom', 5, [4] * 2, 512, 640),
    'R9 290': ('Radeon R9 290-390 (67b1)__kernel-bug-attachment-288235.rom', 11, [0] * 4, 2560, 2816),
    'R9 285': (TONGA.name, 8, [7] * 4, 1792, 2048),
    'Topaz': ('Topaz.HP.2048.BR45407.001.rom', 6, [5], 320, 384),
    'Meso': ('Meso.HP.2048.BR46456.001.rom', 6, [5], 320, 384),
    'FirePro Emerald': ('FireProEmerald.HP.2048.BR45328.002.rom', 7, [0] * 2, 768, 896),
    'FirePro M4000': ('FirePro M4000 (682d)__M4000-EG2_adj.rom', 5, [0] * 2, 512, 640),
    'FirePro Chelsea': ('FireProChelsea.HP.SSID176b.BR44321.001.rom', 5, [0] * 2, 512, 640),
    'HD 5750': ('ATI Radeon HD 5750__Juniper_powercolor.rom', 10, [9], 720, 800),
    'HD 5850': (CYPRESS.name, 10, [0] * 2, 1440, 1600),
    'HD 6850': ('Radeon HD 6850 (6739)__kernel-bug-attachment-121691.rom', 7, [0] * 2, 960, 1120)}
OTHERS = ('R9380X.Asus.4096.151105.rom', 'RX480.MSI.8192.161128_1.rom', 'HD7970.XFX.3072.120715.rom',
          'HD5870.Asus.1024.090914.rom', 'HD6970.ATI.2048.101124.rom', 'Radeon VII (66af)__113-D3600200-106.rom', CAYMAN.name)
SELECT = (0xc200, 0x200b)  # GRBM_GFX_INDEX
FUSES, USER = (0x226f, 0x2254), (0x2270, 0x2255)  # CC_ and GC_USER_SHADER_ARRAY_CONFIG or SHADER_PIPE_CONFIG
FUSE_INDEX, FUSE_DATA = 0x40, 0x41  # Another way to read the fuses. Indexes from 0x39 are the shader arrays.


class Shaders(Machine):
    """Keeps a user register for each shader engine or array. Registers 0 and 1 are an index and its data."""
    def __init__(self, data: bytes, program: dict, fuses: list[int]) -> None:
        super().__init__(data, program)
        self.fuses, self.user, self.registers = fuses, [0] * len(fuses), {}
        # The other tables wait for the hardware, and do not use these registers.
        for tables in ((0, 20, 32, 35), (2,)):
            self.tables = tables
            self.call(tables[0])

    def call(self, index: int, *args) -> None:
        if index in self.tables:
            super().call(index, *args)

    def engines(self) -> list[int]:
        select = self.registers.get(SELECT, 0)
        return list(range(len(self.user))) if select >> 31 else [(select >> 16 & 0xff) + (select >> 8 & 0xff)]

    def physical_read(self, domain: str, address: int) -> int:
        if domain == 'MMIO' and address == 1:
            address = self.registers[0] >> 2
        if address == FUSE_DATA and (index := self.registers.get(FUSE_INDEX, 0) - 0x39) in range(len(self.fuses)):
            return self.fuses[index]
        if address in FUSES + USER:
            return (self.fuses if address in FUSES else self.user)[self.engines()[0]]
        return self.registers.get(SELECT if address in SELECT else address, 0)

    def physical_write(self, domain: str, address: int, value: int) -> None:
        if domain == 'MMIO' and address == 1:
            address = self.registers[0] >> 2
        if address in USER:
            for engine in self.engines():
                self.user[engine] = value
        elif domain == 'MMIO':
            self.registers[SELECT if address in SELECT else address] = value


def run(data: bytes, states: list[list[int]]) -> list[list[int]]:
    """Return the units that are off in each engine after startup, for the units that the fuses turned off."""
    program = decompile_rom(data).to_dict()
    return [[user >> 16 | fuse for user, fuse in zip(Shaders(data, program, [fuse << 16 for fuse in fuses]).user, fuses)]
            for fuses in states]


def edit(data: bytes, values: dict[str, int]) -> bytes:
    export = engine.export_document(data)
    return engine.import_document(dict(export, fields=[
        dict(field, value=values.get(field['path'], field['value'])) for field in export['fields']]))


def entries(data: bytes) -> dict:
    return {field['path']: field for field in engine.export_document(data)['fields'] if str(field['path']).startswith('shader/')}


def choice(units: Units, key: str, unit: int) -> int:
    return units.units(key)[unit]['value']


@unittest.skipUnless(all(path.exists() for path in (TONGA, HAWAII)), 'ROM fixtures absent')
class ShaderLimitTests(unittest.TestCase):
    def check(self, data: bytes, units: Units, values: dict[str, int], off: list[int | None]) -> bytes:
        """Edit a BIOS and run it for several fuse states. off is the unit that the BIOS turns off in each engine."""
        edited = edit(data, values)
        count = len(off)
        states = [[0] * count, [1] * count, [1 << units.total - 1, 0, 2, 0][:count], [0, 3, 0, 1][:count]]
        expected = []
        for fuses in states:
            # The HD 5000 and 6000 read the fuses once. The others count the units of each engine.
            skip = fuses if units.shared else [fuses[0]] * count
            expected.append([fuse | (0 if other or unit is None else 1 << unit) for fuse, other, unit in zip(fuses, skip, off)])
        self.assertEqual(run(edited, states), expected)
        # The edit must be recognized again, and can be undone.
        again = Units(entries(edited))
        self.assertEqual(again.limited(again.stock), {index for index, unit in enumerate(off) if unit is not None})
        restored = edit(edited, units.stock)
        self.assertEqual((restored[:0x21], restored[0x22:]), (data[:0x21], data[0x22:]), 'Only the checksum can differ')
        return edited

    def test_units(self) -> None:
        for card, (name, total, stock, before, after) in LIMITED.items():
            if not (BIOSES / name).exists():
                continue
            with self.subTest(card=card):
                data = (BIOSES / name).read_bytes()
                units = Units(entries(data))
                every = set(range(len(stock)))
                self.assertEqual((units.total, len(units.engines), units.limited(units.stock)), (total, len(stock), every))
                self.assertEqual((units.count(every), units.count(())), (before, after))
                self.check(data, units, {}, stock)
                edited = self.check(data, units, units.limit(units.stock, ()), [None] * len(stock))
                # Only the limits and the checksum change.
                self.assertLessEqual(sum(a != b for a, b in zip(data, edited)), 1 + (1 if UNITS in units.stock else len(stock)))
                # All units in the first engine, and another unit off in the others
                other = total // 2
                values = {**units.stock, **units.limit(units.stock, every - {0}), **{
                    key: choice(units, key, other) for key in units.pickers[not units.shared:]}}
                self.check(data, units, values, [None] + [other] * (len(stock) - 1) if len(stock) > 1 else [None])

    def test_each_unit_can_stay_off(self) -> None:
        for card in ('R9 285', 'FirePro Emerald', 'FirePro M4000', 'HD 5850'):
            name, total, stock, *_ = LIMITED[card]
            if not (BIOSES / name).exists():
                continue
            data = (BIOSES / name).read_bytes()
            units = Units(entries(data))
            for unit in range(total):
                with self.subTest(card=card, unit=unit):
                    self.check(data, units, {key: choice(units, key, unit) for key in units.pickers}, [unit] * len(stock))

    def test_every_choice_of_engines(self) -> None:
        data = TONGA.read_bytes()
        units = Units(entries(data))
        for mask in range(1, 16):
            limited = {index for index in range(4) if mask >> index & 1}
            with self.subTest(limited=limited):
                self.check(data, units, units.limit(units.stock, limited), [7 if index in limited else None for index in range(4)])

    @unittest.skipUnless(CAYMAN.exists(), 'HD 6950 BIOS absent')
    def test_original_code_of_the_hd_6950(self) -> None:
        """The only HD 6950 BIOS at hand jumps over the limit. Restore the jump that depends on the fuses."""
        data = bytearray(CAYMAN.read_bytes())
        data[data.index(bytes.fromhex('4a8d5422ff0f43')) + 6] = 0x49
        data = bytes(data)
        units = Units(entries(data))
        self.assertEqual((units.total, units.shaders, units.count({0, 1}), units.count(())), (12, 64, 1408, 1536))
        self.check(data, units, {}, [3, 11])
        self.check(data, units, units.limit(units.stock, ()), [None, None])
        self.check(data, units, units.limit(units.stock, {1}), [None, 11])

    def test_removing_the_double_precision_limit(self) -> None:
        data = HAWAII.read_bytes()
        self.assertEqual({key: field['value'] for key, field in entries(data).items()}, {DOUBLE: 2})
        edited = edit(data, {DOUBLE: 0})
        self.assertEqual(sum(a != b for a, b in zip(data, edited)), 2)
        for rom, rate in ((data, 4), (edited, 0)):
            program = decompile_rom(rom).to_dict()
            self.assertEqual(Shaders(rom, program, [0] * 4).user, [rate] * 4)
            self.assertEqual(Shaders(rom, program, [2] * 4).user, [0] * 4, 'The BIOS leaves a rate set by fuses alone')

    def test_other_values_are_rejected(self) -> None:
        for path, key, value in ((TONGA, UNITS, 9), (TONGA, UNITS, 6), (TONGA, ENGINE + '0', 4), (TONGA, UNIT, 0),
                                 (HAWAII, DOUBLE, 1)):
            with self.subTest(key=key, value=value), self.assertRaises(BiosError):
                edit(path.read_bytes(), {key: value})

    def test_other_cards_have_no_limits(self) -> None:
        for name in OTHERS:
            if (BIOSES / name).exists():
                self.assertEqual(entries((BIOSES / name).read_bytes()), {}, name)

    def test_other_startup_code_has_no_limits(self) -> None:
        start = bytes.fromhex('451700' '5102')  # JUMP, DELAY_US, then the limit.
        for path, offset, value in ((TONGA, 0, b'\x55'), (TONGA, 11, b'\xff'), (TONGA, 10, b'\x05'),
                                    (HAWAII, 0, bytes.fromhex('550100'))):  # SET_REG_BLOCK 1
            with self.subTest(path=path.name, offset=offset):
                data = bytearray(path.read_bytes())
                at = data.index(start) + offset
                data[at:at + len(value)] = value
                self.assertEqual(entries(bytes(data)), {})
        for path in (TONGA, HAWAII):
            for old, new in (('3a00005b', '3a01005b'), ('433a00', '433d00')):  # Select block 1, or jump past the reset.
                data = bytearray(path.read_bytes())
                offset, _ = _command(Image(bytes(data)), 35)
                at = data.index(bytes.fromhex(old), offset, offset + 62)
                data[at:at + len(new) // 2] = bytes.fromhex(new)
                self.assertEqual(entries(bytes(data)), {})
        for path in (TONGA, HAWAII):  # The delay is editable, and must not hide the limit.
            data = bytearray(path.read_bytes())
            data[data.index(start) + 4] += 1
            self.assertEqual(entries(bytes(data)), entries(path.read_bytes()))

    @unittest.skipUnless(CYPRESS.exists(), 'HD 5850 BIOS absent')
    def test_unknown_masks_are_refused(self) -> None:
        data = bytearray(CYPRESS.read_bytes())
        data[data.index(bytes.fromhex('0d05552200000100')) + 6] = 3
        self.assertEqual(entries(bytes(data)), {})

    def test_page(self) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except ModuleNotFoundError as error:
            raise unittest.SkipTest('Install requirements-qt.txt for the page check') from error
        from radeation_qt.app import MainWindow
        from radeation_qt.document import EditorDocument
        from radeation_qt.shader_limits import ShaderLimits
        app = QApplication.instance() or QApplication([])
        pages = []
        for path in (TONGA, HAWAII, CYPRESS, BIOSES / OTHERS[0]):
            if not path.exists():
                continue
            window = MainWindow()
            self.assertTrue(window.open_path(path))
            index = next((i for i in range(window.tabs.count())
                          if window.tabs.tabText(i).startswith('Experimental')), None)
            self.assertEqual(index is None, path.name in OTHERS)
            if index is not None:
                window.tabs.setCurrentIndex(index)
                window.show()
                app.processEvents()
                self.addCleanup(window.hide)
                pages.append((window.document, window.findChild(ShaderLimits)))
        for document, page in pages:
            box = page.all_units or page.double
            self.assertFalse(box.isChecked())
            box.click()
            self.assertNotEqual(document.build(), document.original_rom)
            self.assertTrue(all(b.key.startswith('shader/') for b in document.bindings if b.editable and b.value != b.original))
            document.undo()
            self.assertFalse(box.isChecked())
            box.click()
            box.click()
            self.assertEqual(document.build(), document.original_rom)
        document, page = pages[0]
        for index in range(4):
            self.assertFalse(page.all_units.isChecked())
            page.engines[index].click()
            self.assertEqual(page.units.limited(page.values()), set(range(index + 1, 4)))
            self.assertIn(f'{1792 + 64 * (index + 1)} of 2048', page.status.text())
        self.assertTrue(page.all_units.isChecked())
        self.assertFalse(page.pickers[UNIT].isEnabled())
        document.undo()
        self.assertEqual([box.isChecked() for box in page.engines], [True] * 3 + [False])
        picker = page.pickers[UNIT]
        picker.setCurrentIndex(2)
        picker.activated.emit(2)
        self.assertEqual(Units(entries(document.build())).stock[UNIT], choice(page.units, UNIT, 2))
        document.undo()
        self.assertEqual(picker.currentText(), 'Unit 7 (this BIOS)')
        for document, page in pages:
            (page.all_units or page.double).click()
            rom = document.build()
            self.assertEqual(EditorDocument.from_project(json.loads(document.project_bytes())).build(), rom)
            if page.all_units:  # The limit can be set again in a BIOS without it.
                again = ShaderLimits(EditorDocument._from_rom(rom))
                again.refresh()
                self.assertTrue(again.all_units.isChecked())
                again.all_units.click()
                self.assertEqual(again.units.limited(again.values()), set(range(len(again.units.engines))))


if __name__ == '__main__':
    unittest.main()
