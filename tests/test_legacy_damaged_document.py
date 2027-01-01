from pathlib import Path
import unittest
import datetime as dt
from radeation_cli import engine, codec
from radeation_cli.binary import BiosError, Image
from tests.legacy_checksum import with_checksum

ROOT = Path(__file__).resolve().parents[1]


class DamagedLegacyDocumentTests(unittest.TestCase):

    def test_damaged_rom_scalar_edit_changes_only_its_field_and_the_checksum(self) -> None:
        data = (ROOT / 'bios/HD6770.172721.rom').read_bytes()
        document = engine.export_document(data)
        self.assertEqual(engine.import_document(document), data)
        self.assertTrue(document['diagnostics'])
        schema = engine.schema_for(data)
        field = next(f for f in schema['fields'] if f['name'] == 'Bootup VDDC voltage')
        item = document['fields'][schema['fields'].index(field)]
        self.assertEqual(item['value'], 1125)
        self.assertTrue(item['editable'])
        item['value'] = 1126
        expected = bytearray(data)
        codec.write(expected, field, 1126)
        self.assertEqual(engine.import_document(document), with_checksum(expected))

    def test_unknown_layout_uses_revision_based_firmware_fields(self) -> None:
        for sample in ('HD3450.Asus.512.080905.rom', 'HD5870.Asus.1024.090914.rom',
                       'HD6970.ATI.2048.101124.rom'):
            with self.subTest(sample=sample):
                data = bytearray((ROOT / 'bios' / sample).read_bytes())
                header = int.from_bytes(data[0x48:0x4a], 'little')
                new_header = 0x300
                data[new_header:new_header + 36] = data[header:header + 36]
                data[0x48:0x4a] = new_header.to_bytes(2, 'little')
                schema = engine.schema_for(data)
                # Memory modules, and regulator levels with their names, are decoded from the ROM itself, so they survive an unknown layout.
                levels = [f for f in schema['fields'] if f.get('anchor', [])[:2] == ['data', 32]]
                self.assertEqual(bool(levels), not sample.startswith('HD3450'))
                modules = [f for f in schema['fields'] if f['function'].startswith('Memory Information Block')]
                self.assertTrue(modules)
                data_fields = [f for f in schema['fields'] if f.get('anchor', [''])[0] == 'data'
                               and f not in modules + levels and f['tab'] != 'MemAdjustment']
                self.assertEqual({f['name']: f['anchor'] for f in data_fields}, {
                    'Engine Clock': ['data', 4, 8],
                    'Memory Clock': ['data', 4, 12],
                    'Bootup VDDC voltage': ['data', 4, 46],
                })
                self.assertEqual(len(data_fields), 3)
                document = engine.export_document(data)
                self.assertEqual(engine.import_document(document), bytes(data))
                field = next(f for f in data_fields if f['name'] == 'Engine Clock')
                exported = document['fields'][schema['fields'].index(field)]
                self.assertTrue(exported['editable'])
                exported['value'] += 100
                expected = bytearray(data)
                codec.write(expected, field, exported['value'])
                self.assertEqual(engine.import_document(document), with_checksum(expected))
                with self.assertRaisesRegex(BiosError, 'normalization metadata'):
                    engine.import_document(document, save_mode='atombios')
        from radeation_cli.tables import replace
        from radeation_cli.powerplay import extract_table
        with self.assertRaisesRegex(BiosError, 'normalization metadata'):
            replace(data, 'data', 15, extract_table(data)[0])

    def test_unknown_firmware_revision_opens_without_clocks(self) -> None:
        data = bytearray((ROOT / 'bios/HD5870.Asus.1024.090914.rom').read_bytes())
        data[Image(data).table('data', 4)['offset'] + 3] = 9
        document = engine.export_document(bytes(data))
        names = {field['name'] for field in document['fields']}
        self.assertNotIn('Engine Clock', names)
        self.assertIn('Memory Density', names)
        self.assertEqual(engine.import_document(document), bytes(data))

    def test_compatibility_saved_rom_retains_fields_on_reopen(self) -> None:
        data = (ROOT / 'bios/HD6770.172721.rom').read_bytes()
        document = engine.export_document(data)
        saved = engine.import_document(document, save_mode='atombios',
                                       timestamp=dt.datetime(2026, 11, 28, 10, 11, 12))
        reopened = engine.export_document(saved)
        reopened_fields = {f['path']: f for f in reopened['fields']}
        for field in document['fields']:
            if not field['editable']:
                continue
            with self.subTest(path=field['path']):
                self.assertIn(field['path'], reopened_fields)
                restored = reopened_fields[field['path']]
                self.assertTrue(restored['editable'])
                expected = '11/28/26,10:11' if field['name'] == 'Date and Time' else field['value']
                self.assertEqual(restored['value'], expected)
        self.assertEqual(engine.import_document(reopened), saved)
        field = next(f for f in reopened['fields'] if f['name'] == 'Bootup VDDC voltage')
        field['value'] += 1
        edited = engine.import_document(reopened, save_mode='atombios',
                                        timestamp=dt.datetime(2026, 11, 28, 10, 11, 13))
        edited_field = next(f for f in engine.export_document(edited)['fields']
                            if f['path'] == field['path'])
        self.assertEqual(edited_field['value'], field['value'])
