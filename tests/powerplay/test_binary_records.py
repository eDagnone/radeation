import unittest
from radeation_cli.powerplay.legacy.binary import PowerPlayError, extract_table, pack, put


class BinaryTests(unittest.TestCase):

    def test_extract_rom_and_invalid_pointers(self) -> None:
        rom = bytearray(256)
        rom[:2] = b'\x55\xaa'
        put(rom, 0x48, 2, 80)
        put(rom, 112, 2, 120)
        put(rom, 154, 2, 200)
        rom[200:204] = b'\x04\x00\x05\x01'
        self.assertEqual(extract_table(rom), bytes(rom[200:204]))
        for offset in (0x48, 112, 154):
            broken = rom.copy()
            put(broken, offset, 2, 65535)
            with self.assertRaises(PowerPlayError):
                extract_table(broken)
        for data in (b'', b'abc', b'\x03\0\5\1', b'\xff\xff\5\1'):
            with self.assertRaises(PowerPlayError):
                extract_table(data)


class DeclaredExtentTests(unittest.TestCase):
    def test_fixed_table_cannot_read_past_declared_extent(self) -> None:
        from pathlib import Path
        from radeation_cli.powerplay.legacy.table import Table
        source = Path(__file__).parent / 'reference/HD6970.ATI.2048.101124.rom.input.bin'
        raw = bytearray(source.read_bytes())
        raw[:2] = pack(46, 2)
        with self.assertRaises(PowerPlayError):
            Table.parse(raw)
        raw = bytearray(source.read_bytes())
        raw.extend(b'junk')
        with self.assertRaises(PowerPlayError):
            Table.parse(raw)
