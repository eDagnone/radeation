from collections.abc import Callable
import copy
import datetime as dt
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from radeation_cli import codec
from radeation_cli.binary import BiosError, Image
from radeation_cli.engine import export_document, import_document, schema_for
from radeation_qt.document import EditorDocument

ROOT = Path(__file__).resolve().parents[1]


class BiosCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        schemas = ROOT / 'bios/json'
        cls.samples = sorted(ROOT / 'bios' / schema.name[:-5]
                             for schema in [*schemas.glob('*.rom.json'), *schemas.glob('*.bin.json')])
        cls.data = (ROOT / 'bios/HD6970.ATI.2048.101124.rom').read_bytes()
        cls.document = export_document(cls.data)

    def test_lossless_roundtrip_all_samples(self) -> None:
        self.assertGreaterEqual(len(self.samples), 12)
        for path in self.samples:
            with self.subTest(path=path.name):
                data = path.read_bytes()
                self.assertEqual(import_document(export_document(data)), data)

    def test_numeric_edit_changes_only_its_storage_and_the_checksum(self) -> None:
        schema = schema_for(self.data)
        f = next(f for f in schema['fields'] if f['supported'] and not f['read_only']
                 and f['kind'] == 'u16' and not f['ext_flags'] and not f['choices'])
        doc = copy.deepcopy(self.document)
        entry = doc['fields'][schema['fields'].index(f)]
        entry['value'] ^= 1
        output = import_document(doc)
        self.assertNotEqual(output, self.data)
        self.assertEqual(codec.read(output, f), entry['value'])
        changed = {i for i, (old, new) in enumerate(zip(self.data, output)) if old != new}
        self.assertLessEqual(changed, {0x21, f['offset'], f['offset'] + 1})
        self.assertEqual(len(output), len(self.data))

    def test_every_kind_of_edit_leaves_a_valid_checksum(self) -> None:
        def clock(doc: dict) -> None:
            doc['powerplay']['sections']['clocks']['records'][0]['fields']['EngineClock']['value'] += 100

        def field(name: str, change: Callable) -> Callable:
            def apply(doc: dict) -> None:
                entry = next(f for f in doc['fields'] if f['name'] == name and f['editable'])
                entry['value'] = change(entry['value'])
            return apply

        edits = (clock, field('Subsystem vendor ID', lambda value: value ^ 1),
                 field('GetDisplaySurfaceSize', lambda value: 'Disabled'))
        # The HD 2400 XT dump has a wrong checksum, which only an edit may repair. It has no table to disable.
        for name in ('HD6970.ATI.2048.101124.rom', 'HD5870.Asus.1024.090914.rom',
                     'HD3450.Asus.512.080905.rom', 'ATI Radeon HD 2400 XT__RV610_asus.rom'):
            data = (ROOT / 'bios' / name).read_bytes()
            original = export_document(data)
            self.assertEqual(import_document(original), data)
            for index, edit in enumerate(edits[:1] if 'HD 2400 XT' in name else edits):
                with self.subTest(rom=name, edit=index):
                    doc = copy.deepcopy(original)
                    edit(doc)
                    output = import_document(doc)
                    self.assertNotEqual(output, data)
                    self.assertFalse([d for d in Image(output, strict=False).diagnostics if 'checksum' in d])

    def test_adjacent_bitfields_can_be_edited_together(self) -> None:
        doc = copy.deepcopy(self.document)
        paths = [entry['path'] for field, entry in zip(schema_for(self.data)['fields'], doc['fields'])
                 if field['path'] in ([1, 2, 3], [1, 2, 4])]
        self.assertEqual(len(paths), 2)
        for entry in doc['fields']:
            if entry['path'] in paths:
                entry['value'] ^= 1
        result = export_document(import_document(doc))
        for entry in result['fields']:
            if entry['path'] in paths:
                expected = next(e for e in doc['fields'] if e['path'] == entry['path'])
                self.assertEqual(entry['value'], expected['value'])

    def test_overflow_is_rejected(self) -> None:
        schema = schema_for(self.data)
        f = next(f for f in schema['fields'] if f['supported'] and not f['read_only'] and f['kind'] == 'u8')
        for value in (-1, 256, True, 2.5):
            doc = copy.deepcopy(self.document)
            doc['fields'][schema['fields'].index(f)]['value'] = value
            with self.subTest(value=value), self.assertRaises(BiosError):
                import_document(doc)

    def test_source_corruption_unknown_and_duplicate_paths_rejected(self) -> None:
        doc = copy.deepcopy(self.document)
        doc['source_sha256'] = '0' * 64
        with self.assertRaises(BiosError):
            import_document(doc)
        for mode in ('duplicate', 'missing', 'unknown'):
            doc = copy.deepcopy(self.document)
            if mode == 'duplicate':
                doc['fields'].append(doc['fields'][0])
            elif mode == 'missing':
                doc['fields'].pop()
            else:
                doc['fields'][0]['path'] = 'unknown/field'
            with self.subTest(mode=mode), self.assertRaises(BiosError):
                import_document(doc)

    def test_radeation_save_checksum_and_reopen(self) -> None:
        for path in self.samples:
            with self.subTest(path=path.name):
                data = path.read_bytes()
                saved = import_document(export_document(data), save_mode='atombios',
                                        timestamp=dt.datetime(2026, 11, 26, 1, 2, 3))
                self.assertEqual(len(saved), 65536)
                self.assertEqual(sum(saved) % 256, 0)
                self.assertEqual(saved[80:98], b'11/26/26,01:02:03\0')
                self.assertEqual(import_document(export_document(saved)), saved)

    def test_cli_error_does_not_create_output_or_replace_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'bad.json'
            output = Path(directory) / 'out.rom'
            source.write_text('{"format": "wrong"}')
            run = subprocess.run([str(ROOT / 'radeation-cli'), 'import', str(source), str(output)],
                                 capture_output=True, timeout=120)
            self.assertEqual(run.returncode, 2)
            self.assertFalse(output.exists())
            output.write_bytes(b'keep me')
            source.write_bytes(EditorDocument(self.document).project_bytes())
            run = subprocess.run([str(ROOT / 'radeation-cli'), 'import', str(source), str(output)],
                                 capture_output=True, timeout=120)
            self.assertEqual(run.returncode, 2)
            self.assertEqual(output.read_bytes(), b'keep me')

    def test_changed_command_layout_does_not_expose_stale_fields(self) -> None:
        from radeation_cli.tables import replace
        image = Image(self.data)
        replacement = image.table('command', 58)
        payload = image.span(replacement['offset'], replacement['size'])
        output = replace(self.data, 'command', 57, payload, dt.datetime(2026, 11, 26))
        document = export_document(output)
        self.assertTrue(document['fields'])
        fields = [field for field in schema_for(output)['fields'] if field['path'][0] != 99]
        # 28 holds memory timings, 32 the regulator levels and their names.
        self.assertTrue(all(field.get('anchor', [])[:2] in (['data', 4], ['data', 28], ['data', 32])
                            or field.get('identification') in ('date', 1, 2, 3, 7, 9, 10, 12, 'copyright')
                            for field in fields))
        self.assertFalse(any(field.get('anchor', [])[:2] == ['command', 57] for field in fields))
        self.assertTrue(document['decompiler']['available'])

    def test_extract_cannot_overwrite_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'input.rom'
            source.write_bytes(self.data)
            run = subprocess.run([str(ROOT / 'radeation-cli'), 'extract-table', str(source),
                                  'data', '15', str(source), '--force'], capture_output=True, timeout=120)
            self.assertEqual(run.returncode, 2)
            self.assertEqual(source.read_bytes(), self.data)

    def test_truncated_and_non_atom_images_rejected(self) -> None:
        for data in (b'', b'\0' * 65536, self.data[:512]):
            with self.assertRaises(BiosError):
                Image(data)


if __name__ == '__main__':
    unittest.main()
