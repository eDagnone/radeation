"""Audited modern header strings and SVID2 stored encodings stay read-only."""
import copy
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

    def test_packed_fields_isolate_siblings_and_modern_payload(self) -> None:
        prefix = 'roms/0/VoltageObject_Info/objects/1/'
        for byte, trim, slope in [(0xfc, 0, 7), (0xe3, 3, 0), (0x06, 2, 1)]:
            data = bytearray(self.data)
            data[0xde14] = byte
            data[0xde15:0xde1c] = b'\xff' * 7
            fields = self.decode(data)
            with self.subTest(byte=byte):
                self.assertEqual(fields[prefix + 'offset_trim']['value'], trim)
                self.assertEqual(fields[prefix + 'loadline_slope']['value'], slope)
                self.assertEqual(fields[prefix + 'offset_trim']['size'], 1)
                self.assertEqual(fields[prefix + 'loadline_slope']['size'], 1)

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

    def test_unknown_voltage_revisions_and_modes_stay_raw(self) -> None:
        table = self.image.table('data', 32)
        for revision, mode in [(99, 7), (1, 7), (2, 99)]:
            data = bytearray(self.data)
            data[table['offset'] + 3] = revision
            if mode != 7:
                for offset in (0xde10, 0xde2a, 0xde44, 0xde5e):
                    data[offset + 1] = mode
            with self.subTest(revision=revision, mode=mode):
                fields = self.decode(data)
                self.assertFalse(any(f['group'].startswith('VoltageObject_Info/') for f in fields.values()))
                with patch.object(modern, '_decompiler', return_value=dict(available=False)):
                    document = modern.export_document(bytes(data))
                raw = next(t for t in document['roms'][0]['tables'] if t['index'] == 32 and t['kind'] == 'data')
                self.assertEqual(raw['raw_hex'], data[table['offset']:table['offset'] + table['size']].hex())

    def test_embedded_rom_instances_have_absolute_offsets_and_distinct_paths(self) -> None:
        copies = [(0x40000, self.data), (0x120000, self.data)]
        container = bytearray(b'\xff' * 0x180000)
        container[:4] = b'\xaa\x55\xaa\x55'
        for base, data in copies:
            container[base:base + len(data)] = data
        with patch.object(modern, '_decompiler', return_value=dict(available=False)):
            document = modern.export_document(bytes(container))
        self.assertEqual([rom['offset'] for rom in document['roms']], [base for base, _ in copies])
        found = {field['path']: field for field in document['fields']}
        for base, _ in copies:
            for suffix, offset in [('ROM_Header/bios_part_number', 0x18c),
                                   ('ROM_Header/boot_message', 0x1b1),
                                   ('VoltageObject_Info/objects/1/offset_trim', 0xde14)]:
                self.assertEqual(found[f'roms/{base:x}/{suffix}']['offset'], base + offset)

    def test_old_exports_can_omit_only_new_fields(self) -> None:
        with patch.object(modern, '_decompiler', return_value=dict(available=False)):
            current = modern.export_document(self.data)
            self.assertEqual(modern.import_document(current), self.data)
            old = copy.deepcopy(current)
            old['fields'] = [field for field in old['fields']
                             if field['name'] not in ('bios_part_number', 'boot_message')
                             and not field['group'].startswith('VoltageObject_Info/')]
            self.assertEqual(modern.import_document(old), self.data)
            bad_documents = []
            missing = copy.deepcopy(old)
            missing['fields'].pop()
            bad_documents.append(missing)
            for name, property, value in [('offset_trim', 'value', 0),
                                           ('loadline_slope', 'editable', True),
                                           ('bios_part_number', 'description', 'changed'),
                                           ('boot_message', 'offset', 0)]:
                changed = copy.deepcopy(current)
                next(f for f in changed['fields'] if f['name'] == name)[property] = value
                bad_documents.append(changed)
            metadata = copy.deepcopy(old)
            metadata['roms'][0]['atom_header_offset'] += 1
            bad_documents.append(metadata)
            for supplied_fields in (None, {}, [None], [{'path': []}],
                                    current['fields'] + [current['fields'][0]]):
                malformed = copy.deepcopy(old)
                malformed['fields'] = supplied_fields
                bad_documents.append(malformed)
            for document in bad_documents:
                with self.subTest(change=document is metadata), self.assertRaises(BiosError):
                    modern.import_document(document)


if __name__ == '__main__':
    unittest.main()
