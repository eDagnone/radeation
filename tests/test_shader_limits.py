"""Shader limits, by running the edited BIOS's own code for each state of the fuses."""
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import random
import sys
import unittest

ROOT = Path(os.environ.get('RADEATION_TEST_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radeation_cli import engine
from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.binary import BiosError, Image
from radeation_cli.shader_limits import DOUBLE, ENGINE, FUSES as FUSES_RULE, Units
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


def disabled(units: Units) -> list[int]:
    return [entry['value'] for entry in units.engines.values()]


@unittest.skipUnless(all(path.exists() for path in (TONGA, HAWAII)), 'ROM fixtures absent')
class ShaderLimitTests(unittest.TestCase):
    def check(self, data: bytes, units: Units, masks: list[int]) -> bytes:
        """Disable these units of each engine, and run the BIOS for several fuse states."""
        edited = edit(data, units.edit(dict(zip(units.engines, masks))))
        count, stock = len(masks), disabled(units)
        states = [[0] * count, [1] * count, [1 << units.total - 1, 0, 2, 0][:count], [0, 3, 0, 1][:count]]
        expected = []
        for fuses in states:
            if units.fuses:  # The HD 5000 and 6000 read the fuses once, and a newly disabled unit turns this check off.
                skip = [fuses[0] and not any(mask & ~old for mask, old in zip(masks, stock))] * count
            else:  # The others check each engine that still has its original value.
                skip = [fuse and mask == old for fuse, mask, old in zip(fuses, masks, stock)]
            expected.append([fuse | (0 if other else mask) for fuse, other, mask in zip(fuses, skip, masks)])
        self.assertEqual(run(edited, states), expected)
        self.assertEqual(disabled(Units(entries(edited))), masks, 'The edit must be recognized again')
        return edited

    def test_units(self) -> None:
        choose = random.Random(1)
        for card, (name, total, stock, before, after) in LIMITED.items():
            if not (BIOSES / name).exists():
                continue
            with self.subTest(card=card):
                data = (BIOSES / name).read_bytes()
                units = Units(entries(data))
                masks = [1 << unit for unit in stock]
                self.assertEqual((units.total, disabled(units)), (total, masks))
                self.assertEqual((units.count(dict(enumerate(masks))), units.count(dict.fromkeys(units.engines, 0))), (before, after))
                self.assertEqual(self.check(data, units, masks), data)
                self.check(data, units, [0] * len(stock))
                self.check(data, units, [0] + masks[1:])
                edited = self.check(data, units, [choose.randrange((1 << total) - 1) for _ in stock])
                again = Units(entries(edited))
                self.assertEqual(run(edit(edited, again.edit(dict.fromkeys(again.engines, 0))), [[0] * len(stock)]), [[0] * len(stock)])

    def test_each_unit(self) -> None:
        for card in ('R9 285', 'FirePro Emerald', 'FirePro M4000', 'HD 5850'):
            name, total, stock, *_ = LIMITED[card]
            if (BIOSES / name).exists():
                data = (BIOSES / name).read_bytes()
                units = Units(entries(data))
                for unit in range(total):
                    with self.subTest(card=card, unit=unit):
                        self.check(data, units, [1 << unit] + [0] * (len(stock) - 1))

    @unittest.skipUnless(CAYMAN.exists(), 'HD 6950 BIOS absent')
    def test_original_code_of_the_hd_6950(self) -> None:
        """The only HD 6950 BIOS at hand jumps over the limit. Restore the jump that depends on the fuses."""
        data = bytearray(CAYMAN.read_bytes())
        data[data.index(bytes.fromhex('4a8d5422ff0f43')) + 6] = 0x49
        data = bytes(data)
        units = Units(entries(data))
        self.assertEqual((units.total, units.shaders, disabled(units)), (12, 64, [1 << 3, 1 << 11]))
        for masks in ([1 << 3, 1 << 11], [0, 0], [0, 1 << 11], [6, 1]):
            self.check(data, units, masks)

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
        for path, key, value in ((TONGA, ENGINE + '0', 255), (TONGA, ENGINE + '0', 256), (HAWAII, DOUBLE, 1),
                                 (CYPRESS, ENGINE + '0', 1023), (CYPRESS, FUSES_RULE, 248)):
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
                offset, _ = Image(bytes(data)).command(35)
                at = data.index(bytes.fromhex(old), offset, offset + 62)
                data[at:at + len(new) // 2] = bytes.fromhex(new)
                self.assertEqual(entries(bytes(data)), {})
        for path in (TONGA, HAWAII):  # The delay is editable, and must not hide the limit.
            data = bytearray(path.read_bytes())
            data[data.index(start) + 4] += 1
            self.assertEqual(entries(bytes(data)), entries(path.read_bytes()))

    def test_changed_code_is_refused(self) -> None:
        data = TONGA.read_bytes()
        edited = bytearray(edit(data, {ENGINE + '0': 3}))
        offset, code = Image(bytes(edited)).command(32)
        edited[offset + code.index(bytes.fromhex('0965417f')) + 3] = 0xff
        self.assertEqual(entries(bytes(edited)), {})

    def test_page(self) -> None:
        try:
            from PySide6.QtWidgets import QApplication, QPushButton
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
                          if window.tabs.tabText(i) == 'Unlocking'), None)
            self.assertEqual(index is None, path.name in OTHERS)
            if index is not None:
                window.tabs.setCurrentIndex(index)
                window.show()
                app.processEvents()
                self.addCleanup(window.hide)
                pages.append((window.document, window.findChild(ShaderLimits)))
        for document, page in pages:
            switch = page.double or page.switches[ENGINE + '0'][7 if document.original_rom == TONGA.read_bytes() else 0]
            self.assertFalse(switch.isChecked())
            switch.click()
            self.assertTrue(switch.isChecked())
            self.assertTrue(all(b.key.startswith('shader/') for b in document.bindings if b.editable and b.value != b.original))
            rom = document.build()
            self.assertNotEqual(rom, document.original_rom)
            self.assertEqual(EditorDocument.from_project(json.loads(document.project_bytes())).build(), rom)
            document.undo()
            self.assertFalse(switch.isChecked())
            switch.click()
            switch.click()
            self.assertEqual(document.build(), document.original_rom)
        document, page = pages[0]
        buttons = {button.text(): button for button in page.findChildren(QPushButton) if button.text() in ('Enable all', 'Original')}
        buttons['Enable all'].click()
        self.assertEqual(page.status.text(), '2048 of 2048 on')
        engine = page.switches[ENGINE + '2']
        for unit in range(7):
            engine[unit].click()
        self.assertFalse(engine[7].isEnabled(), 'One unit must stay on')
        self.assertEqual(disabled(Units(entries(document.build()))), [0, 0, 127, 0])
        buttons['Original'].click()
        self.assertEqual(document.build(), document.original_rom)
        with self.assertRaises(ValueError):
            document.set_values({ENGINE + '0': 255})
        project = json.loads(document.project_bytes())
        project['diffs'] = {'shader/units_per_engine': 8}
        self.assertEqual(disabled(Units(entries(EditorDocument.from_project(project).build()))), [0] * 4)

    @unittest.skipUnless(CYPRESS.exists(), 'HD 5850 BIOS absent')
    def test_a_chosen_rule_is_kept(self) -> None:
        units = Units(entries(CYPRESS.read_bytes()))
        stock = {key: entry['value'] for key, entry in units.engines.items()}
        some, always = units.fuses['allowed_values']
        enabled = dict.fromkeys(stock, 0)
        self.assertEqual(units.edit(enabled, {**stock, FUSES_RULE: always})[FUSES_RULE], always)
        more = {**stock, ENGINE + '0': 3}
        self.assertEqual(units.edit(more, {**stock, FUSES_RULE: some})[FUSES_RULE], always)
        self.assertEqual(units.edit(stock, {**more, FUSES_RULE: always})[FUSES_RULE], some)


if __name__ == '__main__':
    unittest.main()
