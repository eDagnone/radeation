"""Early PPLIB tables omit the stored header size without omitting the header."""
from pathlib import Path
import unittest

from radeation_cli.binary import BiosError
from radeation_cli.powerplay import extract_table, read_document, write_table

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = {
    'HD2600XT.RV630_sapphire_agp.rom': (3, 7, 80000, 70000),
    'HD3850.RV670msi_V112.rom': (4, 10, 66900, 82900),
    'HD3850.RV670sapphire.bin': (4, 10, 72300, 90000),
    'HD3870.RV670_sapphire.rom': (4, 10, 81000, 120000),
    'HD3870X2.R680sapphire.rom': (4, 10, 82500, 90100),
}


class RV6xxPowerPlayTests(unittest.TestCase):
    def test_real_tables_preserve_values_references_and_bytes(self) -> None:
        for name, (states, clocks, engine, memory) in SAMPLES.items():
            with self.subTest(rom=name):
                data = (ROOT / 'bios' / name).read_bytes()
                raw, _ = extract_table(data)
                document = read_document(data)
                sections = document['sections']
                self.assertEqual(sections['header']['size'], 37)
                self.assertEqual(sections['header']['records'][0]['fields']['TableSize']['value'], 0)
                self.assertEqual(sections['states']['count'], states)
                self.assertEqual(sections['clocks']['count'], clocks)
                self.assertEqual(sections['nonclock']['count'], states)
                first = sections['clocks']['records'][0]['fields']
                self.assertEqual(first['EngineClock']['value'], engine)
                self.assertEqual(first['MemoryClock']['value'], memory)
                for record in sections['clocks']['records']:
                    self.assertEqual(record['fields']['EngineClock']['unit'], '10kHz')
                    self.assertEqual(record['fields']['MemoryClock']['unit'], '10kHz')
                for index, record in enumerate(sections['states']['records']):
                    fields = record['fields']
                    self.assertEqual(fields['NonClockInfoIndex']['value'], index)
                    expected = [0, 0, 0] if index == 0 else list(range(3 * index - 2, 3 * index + 1))
                    self.assertEqual([fields[f'ClockInfoIndex{i}']['value'] for i in range(3)], expected)
                self.assertEqual(write_table(data, document), raw)
                first['EngineClock']['value'] += 100
                edited = write_table(data, document)
                expected = bytearray(raw)
                start = first['EngineClock']['offset']
                expected[start:start + 3] = (engine + 100).to_bytes(3, 'little')
                self.assertEqual(edited, bytes(expected))
                self.assertEqual(read_document(edited)['sections']['states'], sections['states'])

    def test_malformed_header_and_array_bounds_remain_rejected(self) -> None:
        data = (ROOT / 'bios' / next(iter(SAMPLES))).read_bytes()
        raw, _ = extract_table(data)
        for size in (1, 36, 38, 65535):
            with self.subTest(header_size=size):
                malformed = bytearray(raw)
                malformed[19:21] = size.to_bytes(2, 'little')
                with self.assertRaises(BiosError):
                    read_document(bytes(malformed))
        for length in (20, 36, len(raw) - 1):
            with self.subTest(truncated_length=length):
                malformed = bytearray(raw[:length])
                malformed[:2] = length.to_bytes(2, 'little')
                with self.assertRaises(BiosError):
                    read_document(bytes(malformed))
        for offset in (36, len(raw) + 1):
            with self.subTest(state_offset=offset):
                malformed = bytearray(raw)
                malformed[9:11] = offset.to_bytes(2, 'little')
                with self.assertRaises(BiosError):
                    read_document(bytes(malformed))

    def test_format6_does_not_accept_zero_header_size(self) -> None:
        raw, _ = extract_table((ROOT / 'bios' / next(iter(SAMPLES))).read_bytes())
        malformed = bytearray(raw)
        malformed[2] = 6
        with self.assertRaisesRegex(BiosError, 'PPLIB header is shorter than 37 bytes'):
            read_document(bytes(malformed))


if __name__ == '__main__':
    unittest.main()
