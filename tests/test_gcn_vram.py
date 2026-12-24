"""Live-layout, semantic timing and malformed-boundary checks for VRAM 2.x."""
import os
from pathlib import Path
import struct
import unittest

from radeation_cli.binary import BiosError, Image
from radeation_cli.gcn_fields import Fields
from radeation_cli.gcn_vram import parse

ROOT = Path(os.environ.get('RADEATION_TEST_ROOT', Path(__file__).resolve().parents[1]))
ROM = ROOT / 'bios/RX580.Asus.8192.170328.rom'


def read_fields(data: bytes | bytearray) -> list[dict]:
    image = Image(data)
    fields = Fields(data)
    parse(image, fields)
    return fields.items


def replace_integer(data: bytes | bytearray, field: dict, value: int) -> bytes:
    result = bytearray(data)
    start, size = field['offset'], field['size']
    mask = ((1 << field['bits']) - 1) << field['low']
    old = int.from_bytes(result[start:start + size], 'little')
    encoded = (old & ~mask) | ((value << field['low']) & mask)
    result[start:start + size] = encoded.to_bytes(size, 'little')
    return bytes(result)


@unittest.skipUnless(ROM.exists(), 'GCN ROM fixture absent')
class VramTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = ROM.read_bytes()
        self.image = Image(self.data)
        self.table = self.image.table('data', 28)
        self.base = self.table['offset']
        self.fields = read_fields(self.data)

    def test_all_ten_roms_have_complete_named_timings_and_variable_modules(self) -> None:
        expected = {'HD7770.Asus': (1, 7), 'R7260X.Asus': (1, 10),
                    'R9290X.Asus': (3, 20), 'R9380X.Asus': (3, 11),
                    'RX580.Asus': (1, 12), 'R9285.Gigabyte': (3, 8),
                    'RX480.MSI': (1, 12), 'HD7870.Sapphire': (3, 16),
                    'R9280X.Sapphire': (1, 10), 'HD7970.XFX': (4, 10)}
        files = list((ROOT / 'bios' / name for name in ('HD7770.Asus.2048.130410.rom', 'R7260X.Asus.2048.140611.rom', 'R9290X.Asus.4096.140805.rom', 'R9285.Gigabyte.2048.F4.rom', 'HD7870.Sapphire.2048.original.rom')))
        files += list((ROOT / 'bios' / name for name in ('R9380X.Asus.4096.151105.rom', 'RX580.Asus.8192.170328.rom', 'RX480.MSI.8192.161128_1.rom', 'R9280X.Sapphire.3072.140727.rom', 'HD7970.XFX.3072.120715.rom')))
        self.assertEqual(len(files), 10)
        for rom in files:
            with self.subTest(rom=rom.name):
                fields = read_fields(rom.read_bytes())
                modules, timings = next(v for k, v in expected.items() if rom.name.startswith(k))
                self.assertEqual(sum(f['name'] == 'strMemPNString' for f in fields), modules)
                self.assertEqual(sum(f['name'] == 'tCL' and f['editable'] for f in fields), timings)
                for f in fields:
                    if f['path'].startswith('vram/mem_clk_patch/') and f['path'].endswith('/raw'):
                        self.assertFalse(f['editable'])

    def test_editing_encoded_cas_field_preserves_neighboring_bits_and_metadata(self) -> None:
        field = next(f for f in self.fields if f['name'] == 'tCL')
        changed = replace_integer(self.data, field, field['value'] ^ 1)
        result = read_fields(changed)
        self.assertEqual([f['path'] for f in result], [f['path'] for f in self.fields])
        for before, after in zip(self.fields, result):
            self.assertEqual({k: v for k, v in before.items() if k != 'value'},
                             {k: v for k, v in after.items() if k != 'value'})
        neighbor = next(f for f in self.fields if f['offset'] == field['offset'] and f['name'] == 'tW2R')
        self.assertEqual(next(f['value'] for f in result if f['path'] == neighbor['path']), neighbor['value'])
        self.assertEqual(next(f['value'] for f in result if f['path'] == field['path']), field['value'] ^ 1)

    def test_unknown_timing_sequence_is_explicit_raw_readonly(self) -> None:
        data = bytearray(self.data)
        patch = self.base + self.image.u16(self.base + 6)
        struct.pack_into('<H', data, patch + 4, 0xEEEE)
        fields = read_fields(data)
        words = [f for f in fields if f['path'].startswith('vram/mem_clk_patch/rows/') and '/registers/' in f['path']]
        self.assertEqual(len(words), 12 * 12)
        self.assertTrue(all(not f['editable'] and f['path'].endswith('/raw') for f in words))
        self.assertTrue(all('Unknown timing' in f['reason'] for f in words))

    def test_unknown_register_and_unknown_access_modes_remain_readonly(self) -> None:
        data = bytearray(self.data)
        phy = self.base + self.image.u16(self.base + 10)
        struct.pack_into('<H', data, phy + 4, 0xEEEE)
        fields = read_fields(data)
        raw = next(f for f in fields if f['path'] == 'vram/mc_phy_init/rows/0/registers/0/raw')
        self.assertFalse(raw['editable'])
        self.assertIn('Unknown', raw['reason'])
        data[phy + 6] = 0xA4
        fields = read_fields(data)
        words = [f for f in fields if f['path'].startswith('vram/mc_phy_init/rows/') and '/registers/' in f['path']]
        self.assertTrue(all(not f['editable'] for f in words))

    def test_table_and_module_bounds_prevent_cross_table_reads(self) -> None:
        cases = []
        data = bytearray(self.data)
        struct.pack_into('<H', data, self.base + 6, self.table['size'] - 2)
        cases.append(data)
        data = bytearray(self.data)
        struct.pack_into('<H', data, self.base + 24, 64)
        cases.append(data)
        data = bytearray(self.data)
        patch = self.base + self.image.u16(self.base + 6)
        struct.pack_into('<H', data, patch, 41)
        cases.append(data)
        data = bytearray(self.data)
        tile = self.base + self.image.u16(self.base + 8)
        struct.pack_into('<H', data, tile, 300)
        cases.append(data)
        data = bytearray(self.data)
        data[self.base + 19] = 255
        cases.append(data)
        for data in cases:
            with self.subTest(data=data[self.base:self.base + 20].hex()):
                with self.assertRaises(BiosError):
                    read_fields(data)


if __name__ == '__main__':
    unittest.main()
