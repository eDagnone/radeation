"""Memory channel layouts, against published edits and by running the edited BIOS's own initialization code."""
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(os.environ.get('RADEATION_TEST_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radeation_cli import gcn
from radeation_cli.atom_decompile import decompile_rom
from radeation_cli.binary import BiosError, Image
from radeation_cli.memory_channels import CODES, CONTROLLERS, NAMES, Layout, MemoryChannels
from tools.gcn_oracle.execute_atom_ir import ExecutionStopped, Machine

BIOS = ROOT / 'bios'
ROMS = {'Cape Verde': 'HD7770.Asus.2048.130410.rom', 'Pitcairn': 'HD7870.Sapphire.2048.original.rom',
        'Bonaire': 'R7260X.Asus.2048.140611.rom', 'Tahiti': 'R9280X.Sapphire.3072.140727.rom',
        'Hawaii': 'R9290X.Asus.4096.140805.rom', 'Polaris': 'RX580.Asus.8192.170328.rom'}
UNSUPPORTED = ('R9380X.Asus.4096.151105.rom', 'R9285.Gigabyte.2048.F4.rom')
CHMAP, CHREMAP, CHREMAP2, MEMSIZE, BANK_MAP, TWOCHAN, ENABLE = 0x801, 0x802, 0x81c, 0x150a, 0x9d7, 0xc8c, 0x1848


def layout(names: str) -> Layout:
    return Layout(tuple(map(NAMES.index, names.split())), None)


class Registers(Machine):
    """Keeps written registers, unlike the base class. Unwritten ones read as zero, or as given."""
    def __init__(self, data: bytes, program: dict, registers: dict[int, int]) -> None:
        super().__init__(data, program)
        self.registers = dict(registers)
        self.controllers = {}

    def physical_read(self, domain: str, address: int) -> int:
        return self.registers.get(address, 0) if domain == 'MMIO' else 0

    def physical_write(self, domain: str, address: int, value: int) -> None:
        if domain == 'MMIO':
            self.registers[address] = value
            if address == TWOCHAN:
                self.controllers[self.registers[0x800] >> 4 & 0xf] = value & 0xff


@unittest.skipUnless(all((BIOS / name).exists() for name in ROMS.values()), 'GCN ROM fixtures absent')
class MemoryChannelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.roms = {family: (BIOS / name).read_bytes() for family, name in ROMS.items()}
        cls.exports = {family: gcn.export_document(data) for family, data in cls.roms.items()}
        cls.programs = {family: decompile_rom(data).to_dict() for family, data in cls.roms.items()}
        cls.channels = {family: MemoryChannels(cls.roms[family], cls.values_of(export))
                        for family, export in cls.exports.items()}

    @staticmethod
    def values_of(export: dict) -> dict:
        return {field['path']: field['value'] for field in export['fields']}

    def edit(self, family: str, chosen: Layout) -> bytes:
        export, values = self.exports[family], self.channels[family].values(chosen)
        document = dict(export, fields=[dict(field, value=values.get(field['path'], field['value']))
                                        for field in export['fields']])
        return gcn.import_document(document, baseline=export)

    def modules(self, data: bytes) -> list[bytes]:
        image = Image(data)
        base = image.table('data', 28)['offset']
        position, result = base + 20, []
        for _ in range(data[base + 16]):
            size = image.u16(position + 4)
            result.append(data[position:position + size])
            position += size
        return result

    def run_init(self, family: str, data: bytes, registers: dict[int, int] = {}) -> Registers:
        machine = Registers(data, self.programs[family], registers)
        try:
            machine.call(5)
        except ExecutionStopped:
            pass  # Later steps wait for the hardware.
        if family == 'Polaris':
            machine.call(72)  # One of these steps, MemoryDeviceInit, sets the VRAM size.
        return machine

    def test_every_family_is_recognized(self) -> None:
        for family, channels in self.channels.items():
            self.assertEqual(channels.family, family)
            self.assertEqual(channels.megabytes * channels.total, int(ROMS[family].split('.')[2]))
        for name in UNSUPPORTED:
            data = (BIOS / name).read_bytes()
            with self.subTest(name), self.assertRaisesRegex(BiosError, 'not supported'):
                MemoryChannels(data, self.values_of(gcn.export_document(data)))

    def test_published_edits(self) -> None:
        """The worked examples of https://modbios.io/отключение-каналов/, scaled to the VRAM of these cards."""
        for family, names, expected in (
                ('Pitcairn', 'B0 B1 C0 C1', {0: '1a8bf800', 8: '3c00', 12: '02', 20: '10'}),
                ('Tahiti', 'E1 D1 C0 C1 F0 F1 A0 A1', {0: 'ca00', 8: 'b30e', 12: '03', 20: '20'}),
                ('Hawaii', 'A0 A1 B0 B1 E0 E1 F0 F1', {0: '103298ba', 8: '0f0f', 12: '03', 20: '20'}),
                ('Polaris', 'A0 A1 C0 C1', {0: '10543276', 8: 'ff00', 12: '02', 20: '0010', 36: '32540700'})):
            data = self.edit(family, layout(names))
            for module in self.modules(data):
                for offset, value in expected.items():
                    self.assertEqual(module[offset:offset + len(value) // 2].hex(), value, (family, offset))
            image = Image(data)
            vram, init = image.table('data', 28), image.table('command', 5)
            if family == 'Tahiti':
                code = data[init['offset']:init['offset'] + init['size']]
                self.assertEqual(code[0x2b4:0x2ba].hex(), '09131109b30e')
            elif family == 'Hawaii':
                end = vram['offset'] + vram['size']
                self.assertEqual(data[end - 8:end].hex(), '103298ba5476dcfe')
            elif family == 'Polaris':
                self.assertEqual(data[vram['offset'] + 19], 2)

    def test_tahiti_wiring_matches_the_table_of_the_bios(self) -> None:
        values = self.channels['Tahiti'].source
        for row in range(6):
            path, mask = f'vram/two_channel_rows/{row}/', 0
            for controller, wired in enumerate(CONTROLLERS):
                ports = values[f'{path}mcc{controller}']
                mask |= 1 << wired[ports >> 1 & 3] | 1 << wired[ports >> 3 & 3]
            self.assertEqual(mask, values[path + 'EnableChannels'])

    def test_edited_initialization_code_selects_the_channels(self) -> None:
        for family, channels in self.channels.items():
            stock = self.run_init(family, self.roms[family]).registers
            self.assertEqual(stock[CHMAP] >> 12 & 15, CODES[channels.total])
            counts = {}
            for chosen in channels.layouts:
                counts.setdefault(len(chosen.channels), []).append(chosen)
            for count, layouts in counts.items():
                for chosen in (layouts[0], layouts[-1]):
                    with self.subTest(family=family, layout=chosen.names):
                        self.check_registers(family, chosen, self.run_init(family, self.edit(family, chosen)))
        tahiti = self.channels['Tahiti'].layouts[-60]
        data = self.edit('Tahiti', tahiti)
        for strap in range(1, 4):
            self.check_registers('Tahiti', tahiti, self.run_init('Tahiti', data, {0x41: strap << 26}))

    def check_registers(self, family: str, chosen: Layout, machine: Registers) -> None:
        channels, registers, count = self.channels[family], machine.registers, len(chosen.channels)
        self.assertEqual(registers[CHMAP] >> 12 & 15, CODES[count])
        if family == 'Tahiti':
            size = 3 if count == 6 else 2
            mapped = []
            for i in range(count // size):
                controller = registers[CHREMAP] >> i * 3 & 7
                ports = machine.controllers[controller]
                mapped += (CONTROLLERS[controller] if size == 3 else
                           [CONTROLLERS[controller][ports >> 1 & 3], CONTROLLERS[controller][ports >> 3 & 3]])
        elif family in ('Hawaii', 'Polaris'):
            word = registers[CHREMAP] | registers.get(CHREMAP2, 0) << 32
            mapped = [word >> i * 4 & 15 for i in range(count)]
        else:
            mapped = [registers[CHREMAP] >> i * 3 & 7 for i in range(count)]
        self.assertEqual(sorted(mapped), sorted(chosen.channels))
        self.assertEqual(registers[MEMSIZE] & 0xffff, channels.megabytes * count)
        if family != 'Polaris':
            self.assertEqual(registers[ENABLE] & 0xffff, sum(1 << channel for channel in chosen.channels))
        if count in (2, 4, 8):
            self.assertEqual(registers[BANK_MAP] & 0xffff, {2: 0x4321, 4: 0x5432, 8: 0x6543}[count])

    def test_layouts(self) -> None:
        for family, channels in self.channels.items():
            sets = [frozenset(chosen.channels) for chosen in channels.layouts]
            self.assertEqual(len(sets), len(set(sets)))
            self.assertEqual({len(chosen) for chosen in sets}, set(
                {4: (2,), 8: (4, 2), 12: (8, 6, 4, 2), 16: (8, 4, 2)}[channels.total]))
            for channel in range(channels.total):  # Any bad channel can be avoided.
                self.assertTrue(channels.without([channel]))
            for chosen in channels.layouts[::17]:
                self.assertEqual(channels.current({**channels.source, **channels.values(chosen)}).names, chosen.names)
            self.assertEqual(len(channels.current(channels.source).channels), channels.total)
            data = self.edit(family, channels.layouts[0])
            with self.assertRaisesRegex(BiosError, 'does not use all'):
                MemoryChannels(data, self.values_of(gcn.export_document(data)))


if __name__ == '__main__':
    unittest.main()
