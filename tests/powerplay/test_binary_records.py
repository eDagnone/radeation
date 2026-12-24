import random
import unittest
from radeation_cli.powerplay.legacy.binary import PowerPlayError, extract_table, pack, put, read, span
from radeation_cli.powerplay.legacy.records import THERMAL, DEPENDENCY, LIMIT, LEAKAGE, remove_records


class BinaryTests(unittest.TestCase):
    def test_integer_width_boundaries(self) -> None:
        for size in (1, 2, 3, 4, 8):
            for value in (0, 1, (1 << (8 * size)) - 1):
                self.assertEqual(read(pack(value, size), 0, size), value)
            for value in (-1, 1 << (8 * size), True, 1.0, "1", None):
                with self.assertRaises(PowerPlayError):
                    pack(value, size)

    def test_bounds_and_no_partial_mutation(self) -> None:
        data = bytearray(b'abc')
        for offset, size in ((-1, 1), (0, -1), (2, 2), (4, 0)):
            with self.assertRaises(PowerPlayError):
                span(data, offset, size)
        with self.assertRaises(PowerPlayError):
            put(data, 2, 2, 42)
        with self.assertRaises(PowerPlayError):
            put(data, 0, 1, 256)
        self.assertEqual(data, b'abc')
        self.assertEqual(span(data, 3, 0), b'')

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


class RecordTests(unittest.TestCase):
    def test_known_binary_vectors(self) -> None:
        self.assertEqual(DEPENDENCY.encode([[0x123456, 0x789a]]), bytes.fromhex('5634129a78'))
        self.assertEqual(LIMIT.decode(bytes.fromhex('563412efcdab34127856')), [[0x123456, 0xabcdef, 0x1234, 0x5678]])
        self.assertEqual(LEAKAGE.encode([[65535, 0xffffffff]]), b'\xff' * 5 + b'\x00')
        self.assertEqual(THERMAL.decode(b'\x10\x20\x03'), [[16, 32, 3]])

    def test_random_roundtrips_and_truncation(self) -> None:
        rng = random.Random(761)
        for layout in (THERMAL, DEPENDENCY, LIMIT, LEAKAGE):
            for count in (0, 1, 10, 255):
                records = [[rng.randrange(1 << (w * 8)) for w in layout.widths] for _ in range(count)]
                expected = [[v, leak & 0xffffff] for v, leak in records] if layout is LEAKAGE else records
                self.assertEqual(layout.decode(layout.encode(records)), expected)
            for size in range(1, layout.size):
                with self.assertRaises(PowerPlayError):
                    layout.decode(bytes(size))
            with self.assertRaises(PowerPlayError):
                layout.encode([[0]])

    def test_removal_is_validated_before_changes(self) -> None:
        records = [[1], [2], [3]]
        self.assertEqual(remove_records(records, [2, 0, 2]), [[2]])
        for indices in ([-1], [3], [True], [1.5], '1'):
            with self.assertRaises(PowerPlayError):
                remove_records(records, indices)
        self.assertEqual(records, [[1], [2], [3]])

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

    def test_cac_reserved_byte_is_ignored_and_cleared(self) -> None:
        self.assertEqual(LEAKAGE.decode(bytes.fromhex('3412abcdef99')), [[0x1234, 0xefcdab]])
        self.assertEqual(LEAKAGE.encode([[0x1234, 0xffefcdab]]), bytes.fromhex('3412abcdef00'))
