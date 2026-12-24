"""Full-document PowerPlay edits preserve legacy ROMs and coexist with named fields."""
import copy
from pathlib import Path
import unittest
from unittest.mock import patch

from radeation_cli import engine, powerplay
from radeation_cli.binary import BiosError, Image
from radeation_qt.document import EditorDocument

ROOT = Path(__file__).resolve().parents[1]
ROMS = sorted(path for path in (ROOT / 'bios').glob('*.rom')
              if any(model in path.name for model in ('HD3450', 'HD5870', 'HD6970')))


class LegacyPowerPlayDocumentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = (ROOT / 'bios/HD5870.Asus.1024.090914.rom').read_bytes()

    def test_old_edited_json_enrichment_preserves_edits_and_allows_new_edits(self) -> None:
        document = engine.export_document(self.data)
        del document['powerplay']
        field = next(f for f in document['fields'] if f['name'] == 'Subsystem vendor ID' and f['editable'])
        field['value'] += 1
        expected = engine.import_document(document)
        opened = EditorDocument(document)
        self.assertEqual(engine.import_document(opened.data), expected)
        self.assertFalse(opened.dirty)
        key = 'pp/clocks/0/EngineClock'
        opened.set_values({key: opened.by_key[key].value + 100})
        refreshed = engine.export_document(engine.import_document(opened.data))
        self.assertEqual(next(f['value'] for f in refreshed['fields'] if f['path'] == field['path']), field['value'])

    def test_full_documents_export_and_round_trip_all_six_roms(self) -> None:
        self.assertEqual(len(ROMS), 6)
        for path in ROMS:
            with self.subTest(rom=path.name):
                data = path.read_bytes()
                document = engine.export_document(data)
                self.assertEqual(document['powerplay'], powerplay.read_document(data))
                self.assertEqual(engine.import_document(document), data)
                del document['powerplay']
                self.assertEqual(engine.import_document(document), data)

    def test_clock_edits_change_only_the_selected_bytes_and_reread(self) -> None:
        for path in ROMS:
            with self.subTest(rom=path.name):
                data = path.read_bytes()
                document = engine.export_document(data)
                pp = document['powerplay']
                field = pp['sections']['clocks']['records'][0]['fields']['EngineClock']
                field['value'] += 100
                output = engine.import_document(document)
                expected = bytearray(data)
                start = pp['source']['table_offset'] + field['offset']
                expected[start:start + 3] = field['value'].to_bytes(3, 'little')
                self.assertEqual(output, bytes(expected))
                refreshed = engine.export_document(output)
                self.assertEqual(refreshed['powerplay']['sections']['clocks']['records'][0]
                                 ['fields']['EngineClock']['value'], field['value'])
                self.assertEqual(engine.import_document(refreshed), output)

    def test_invalid_powerplay_metadata_and_references_rejected(self) -> None:
        document = engine.export_document(self.data)
        for key in ('source', 'table'):
            with self.subTest(metadata=key):
                edited = copy.deepcopy(document)
                edited['powerplay'][key]['sha256'] = '0' * 64
                with self.assertRaisesRegex(BiosError, 'metadata changed'):
                    engine.import_document(edited)
        document['powerplay']['sections']['states']['records'][0]['fields']['ClockInfoIndex0']['value'] = 255
        with self.assertRaisesRegex(BiosError, 'missing clocks record'):
            engine.import_document(document)

    def test_structural_table_change_cannot_accompany_powerplay_edit(self) -> None:
        document = engine.export_document(self.data)
        document['powerplay']['sections']['clocks']['records'][0]['fields']['EngineClock']['value'] += 100
        status = next(field for field in document['fields'] if field['name'] == 'PowerPlayInfo'
                      and field['kind'] == 'table_status')
        status['value'] = 'Disabled'
        with self.assertRaisesRegex(BiosError, 'separately from structural'):
            engine.import_document(document)

    def test_unchanged_powerplay_allows_disabling_table(self) -> None:
        document = engine.export_document(self.data)
        status = next(field for field in document['fields'] if field['name'] == 'PowerPlayInfo'
                      and field['kind'] == 'table_status')
        status['value'] = 'Disabled'
        output = engine.import_document(document)
        self.assertIsNone(engine._powerplay_document(output))
        self.assertNotIn('powerplay', engine.export_document(output))

    def test_overlapping_scalar_edit_rejected_without_losing_unrelated_edits(self) -> None:
        schema = engine.schema_for(self.data)
        pp = powerplay.read_document(self.data)
        fields = pp['sections']['clocks']['records'][0]['fields']
        for index, name in enumerate(('EngineClock', 'VDDCI')):
            schema['fields'].append(dict(path=[99, 0, index], name=name, tab='Test',
                function='Test', kind='u16', choices=[], supported=True, read_only=False,
                offset=pp['source']['table_offset'] + fields[name]['offset'], radix=10, ext_flags=0))
        with patch.object(engine, 'schema_for', return_value=schema):
            document = engine.export_document(self.data)
            document['powerplay']['sections']['clocks']['records'][0]['fields']['EngineClock']['value'] += 100
            document['fields'][-2]['value'] += 200
            with self.assertRaisesRegex(BiosError, 'overlapping PowerPlay'):
                engine.import_document(document)
            document['fields'][-2]['value'] -= 200
            document['fields'][-1]['value'] += 200
            output = engine.import_document(document)
            clocks = powerplay.read_document(output)['sections']['clocks']['records'][0]['fields']
            self.assertEqual(clocks['EngineClock']['value'], fields['EngineClock']['value'] + 100)
            self.assertEqual(clocks['VDDCI']['value'], fields['VDDCI']['value'] + 200)

    def test_unsupported_and_empty_tables_skipped_but_malformed_supported_table_rejected(self) -> None:
        table = Image(self.data).table('data', 15)
        start = table['offset']
        unsupported = bytearray(self.data)
        unsupported[start + 2] = 99
        self.assertIsNone(engine._powerplay_document(bytes(unsupported)))
        empty = bytearray(self.data)
        empty[start:start + 2] = (8).to_bytes(2, 'little')
        self.assertIsNone(engine._powerplay_document(bytes(empty)))
        malformed = bytearray(self.data)
        malformed[start + 9:start + 11] = (65535).to_bytes(2, 'little')
        with self.assertRaises(BiosError):
            engine.export_document(bytes(malformed))


if __name__ == '__main__':
    unittest.main()
