from pathlib import Path
import unittest
import datetime as dt
from radeation_cli import engine, codec, powerplay
from radeation_cli.binary import BiosError

ROOT = Path(__file__).resolve().parents[1]


class DamagedLegacyDocumentTests(unittest.TestCase):
    def test_powerplay_documents_exported_before_diagnostics_still_import(self) -> None:
        data = (ROOT / 'bios/HD3450.Asus.512.080905.rom').read_bytes()
        document = powerplay.read_document(data)
        document.pop('diagnostics')
        self.assertEqual(powerplay.write_table(data, document), powerplay.extract_table(data)[0])

    def test_damaged_rom_scalar_edit_preserves_every_other_byte(self) -> None:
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
        self.assertEqual(engine.import_document(document), bytes(expected))

    def test_damaged_commands_and_structure_are_not_editable(self) -> None:
        data = (ROOT / 'bios/HD6770.172721.rom').read_bytes()
        schema = engine.schema_for(data)
        document = engine.export_document(data)
        for field, exported in zip(schema['fields'], document['fields']):
            if (field.get('anchor', [''])[0] == 'command'
                    or field['kind'] == 'table_status' or field.get('internal_flags', 0) & 8):
                self.assertFalse(exported['editable'], field['name'])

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
                data_fields = [f for f in schema['fields']
                               if f.get('anchor', [''])[0] == 'data']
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
                self.assertEqual(engine.import_document(document), bytes(expected))
                with self.assertRaisesRegex(BiosError, 'normalization metadata'):
                    engine.import_document(document, save_mode='atombios')
        from radeation_cli.tables import replace
        from radeation_cli.powerplay import extract_table
        with self.assertRaisesRegex(BiosError, 'normalization metadata'):
            replace(data, 'data', 15, extract_table(data)[0])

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
