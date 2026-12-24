"""Audited modern header strings and SVID2 stored encodings stay read-only."""
from pathlib import Path
import unittest
from unittest.mock import patch

from radeation_cli import modern
from radeation_cli.binary import BiosError, Image

ROOT = Path(__file__).resolve().parents[1]


class ModernOmissionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = (ROOT / 'bios/RX5700XT.Dicasver.8192.230213.rom').read_bytes()
        cls.image = Image(cls.data)

    def decode(self, data: bytes | bytearray | None = None) -> dict:
        data = self.data if data is None else bytes(data)
        with patch.object(modern, '_decompiler', return_value=dict(available=False)):
            document = modern.export_document(data)
        return {field['path']: field for field in document['fields']}

    def test_exact_audited_strings_and_svid2_records(self) -> None:
        fields = self.decode()
        for name, offset, value in [
                ('bios_part_number', 0x18c, 'xxx-xxx-xxx'),
                ('boot_message', 0x1b1, '\r\nNAVI10 A1/A2 D19901 XT 8GB 300e/875m' + ' ' * 40 + '\r\n')]:
            field = fields[f'roms/0/ROM_Header/{name}']
            self.assertEqual((field['offset'], field['value'], field['size']),
                             (offset, value, len(value) + 1))
        for number, offset, rail, label, trim, slope in [
                (1, 0xde10, 5, 'VDDGFX', 2, 1), (3, 0xde2a, 1, 'VDDC', 0, 1),
                (5, 0xde44, 4, 'VDDCI', 2, 3), (7, 0xde5e, 2, 'MVDDC', 2, 3)]:
            prefix = f'roms/0/VoltageObject_Info/objects/{number}'
            expected = [('voltage_type', offset, rail), ('voltage_mode', offset + 1, 7),
                        ('object_size', offset + 2, 12), ('offset_trim', offset + 4, trim),
                        ('loadline_slope', offset + 4, slope)]
            for name, position, value in expected:
                field = fields[f'{prefix}/{name}']
                self.assertEqual((field['offset'], field['value']), (position, value))
                self.assertFalse(field['editable'])
                self.assertEqual(field['reason'], modern.REASON)
                self.assertTrue(field['description'])
            field = fields[f'{prefix}/voltage_type']
            self.assertEqual(next(c['label'] for c in field['choices'] if c['value'] == rail), label)
        voltage = [f for f in fields.values() if f['group'].startswith('VoltageObject_Info/')]
        self.assertEqual(len(voltage), 20)
        self.assertFalse(any(f.get('unit') == 'mV' for f in voltage))

    def test_strings_require_valid_pointers_and_bounded_terminators(self) -> None:
        for pointer in (0x6e, self.image.header + 16):
            for start in (1, 0x6f, self.image.header, 0xffff):
                data = bytearray(self.data)
                data[pointer:pointer + 2] = start.to_bytes(2, 'little')
                with self.subTest(pointer=pointer, start=start), self.assertRaises(BiosError):
                    self.decode(data)
            data = bytearray(self.data)
            start = self.image.u16(pointer)
            data[start:self.image.header] = b'X' * (self.image.header - start)
            with self.subTest(pointer=pointer, case='unterminated'), self.assertRaises(BiosError):
                self.decode(data)
        data = bytearray(self.data)
        data[0x6e:0x70] = b'\0\0'
        data[self.image.header + 16:self.image.header + 18] = b'\0\0'
        fields = self.decode(data)
        self.assertNotIn('roms/0/ROM_Header/bios_part_number', fields)
        self.assertNotIn('roms/0/ROM_Header/boot_message', fields)
        data = bytearray(self.data)
        data[0x180:0x198] = data[self.image.pcir:self.image.pcir + 0x18]
        data[0x18:0x1a] = (0x180).to_bytes(2, 'little')
        with self.assertRaises(BiosError):
            self.decode(data)

    def test_voltage_object_sizes_must_progress_within_the_table(self) -> None:
        table = self.image.table('data', 32)
        for position, size in [(table['offset'] + 6, 0), (table['offset'] + 6, 3),
                               (table['offset'] + 6, table['size']), (0xde12, 11), (0xde12, 13)]:
            data = bytearray(self.data)
            data[position:position + 2] = size.to_bytes(2, 'little')
            with self.subTest(position=position, size=size), self.assertRaises(BiosError):
                self.decode(data)
        data = bytearray(self.data)
        data[table['offset']:table['offset'] + 2] = (table['size'] + 1).to_bytes(2, 'little')
        with self.assertRaises(BiosError):
            self.decode(data)


if __name__ == '__main__':
    unittest.main()
