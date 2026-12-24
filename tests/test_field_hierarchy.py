"""Semantic exports preserve the complete authoritative field inventory."""
import copy
import datetime as dt
from pathlib import Path
import unittest

from radeation_cli import codec, engine, field_hierarchy
from radeation_cli.binary import BiosError

ROOT = Path(__file__).resolve().parents[1]


class HierarchyLayoutTests(unittest.TestCase):
    def fields(self) -> list[dict]:
        return [dict(path=[0, 0, i], tab='MemInfo', function='Memory Information Block #0 - GDDR5',
                     name=name, value=i, choices=[], editable=bool(i % 2), kind='u16')
                for i, name in enumerate(('A B', 'A-B', 'A_B', '', 'Reserved'))]

    def test_duplicate_and_empty_names_are_preserved_and_order_independent(self) -> None:
        raw = self.fields()
        fields = field_hierarchy.export_fields(raw)
        self.assertEqual(len(fields), len(raw))
        self.assertEqual(len({f['path'] for f in fields}), len(raw))
        for original, exported in zip(raw, fields):
            for key in original.keys() - {'path', 'tab', 'function'}:
                self.assertEqual(exported[key], original[key])
        self.assertTrue(all(f['group'] == 'Memory / Modules / Module 0' for f in fields))
        self.assertTrue(all(f['category'] == 'Memory timings' for f in fields))
        self.assertEqual(field_hierarchy.export_fields(list(reversed(raw))), list(reversed(fields)))
        restored = field_hierarchy.resolve_fields(fields, field_hierarchy.field_paths(raw))
        self.assertEqual([f['path'] for f in restored], [f['path'] for f in raw])
        self.assertEqual(raw, self.fields())

    def test_duplicate_internal_identities_are_rejected(self) -> None:
        raw = self.fields()
        raw[1]['path'] = raw[0]['path']
        with self.assertRaisesRegex(BiosError, 'Duplicate'):
            field_hierarchy.export_fields(raw)

    def test_unrecognized_paths_and_shapes_are_rejected(self) -> None:
        for value in (None, {}, [None], [{'path': [0, 0, 0]}], [{'path': 'unknown'}]):
            with self.subTest(value=value), self.assertRaises(BiosError):
                field_hierarchy.resolve_fields(value, field_hierarchy.field_paths(self.fields()))

    def test_unsupported_document_versions_are_rejected_before_decoding(self) -> None:
        for version in ('unsupported', None, 1):
            with self.subTest(version=version), self.assertRaisesRegex(BiosError, 'Expected'):
                engine.import_document({'format': version})


@unittest.skipUnless((ROOT / 'bios/HD6970.ATI.2048.101124.rom').exists(), 'Local ROM corpus unavailable')
class HierarchyRomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        names = ('HD6970.ATI.2048.101124.rom', 'HD5870.Asus.1024.090914.rom',
                 'HD3450.Asus.512.080905.rom', 'HD6770.172721.rom',
                 'HD2600XT.RV630_sapphire_agp.rom')
        cls.samples = []
        for name in names:
            data = (ROOT / 'bios' / name).read_bytes()
            cls.samples.append((name, data, engine.schema_for(data), engine.export_document(data)))

    def test_all_fields_and_top_level_data_survive(self) -> None:
        for name, data, schema, document in self.samples:
            with self.subTest(rom=name):
                self.assertEqual(document['format'], field_hierarchy.FORMAT)
                self.assertEqual(len(document['fields']), len(schema['fields']))
                self.assertEqual(len({f['path'] for f in document['fields']}), len(schema['fields']))
                self.assertTrue(all(isinstance(f['path'], str) and '/' in f['path'] for f in document['fields']))
                self.assertTrue(all('tab' not in f and 'function' not in f for f in document['fields']))
                for raw, exported in zip(schema['fields'], document['fields']):
                    for key in ('name', 'kind', 'choices', 'unit', 'description', 'bits', 'source',
                                'optional', 'allowed_values', 'reason'):
                        if key in raw:
                            self.assertEqual(exported[key], raw[key])
                    self.assertEqual(exported['value'], codec.read(data, raw) if raw['supported'] else None)
                    self.assertEqual(exported['editable'], raw['supported'] and not raw['read_only'])
                    if not raw['supported']:
                        self.assertEqual(exported['unavailable_reason'], raw['unsupported_reason'])
                self.assertEqual(engine.source_bytes(document), data)
                self.assertEqual(document.get('powerplay'), engine._powerplay_document(data))
                self.assertEqual(engine.import_document(document), data)

    def test_scalar_edits_and_compatibility_saves_reopen(self) -> None:
        for name, _, _, original in self.samples:
            with self.subTest(rom=name):
                document = copy.deepcopy(original)
                field = next(f for f in document['fields']
                             if f['name'] == ('Bus Type' if name.startswith('HD6770') else 'Subsystem vendor ID') and f['editable'])
                field['value'] = 'PCI' if field['kind'] == 'string' else field['value'] ^ 1
                for mode in ('lossless', 'atombios'):
                    output = engine.import_document(document, save_mode=mode, timestamp=dt.datetime(2026, 11, 26, 1, 2, 3))
                    reopened = engine.export_document(output)
                    actual = next(f for f in reopened['fields'] if f['path'] == field['path'])
                    self.assertEqual(actual['value'], field['value'])
                    self.assertEqual(engine.import_document(reopened), output)

    def test_structural_edits_and_string_expansion_reopen(self) -> None:
        _, _, _, original = self.samples[0]
        for name, value in (('GetDisplaySurfaceSize', 'Disabled'),
                            ('BIOS Part Number', original['fields'][0]['value'] + 'X')):
            document = copy.deepcopy(original)
            field = next(f for f in document['fields'] if f['name'] == name)
            field['value'] = value
            with self.subTest(field=name):
                output = engine.import_document(document)
                reopened = engine.export_document(output)
                actual = next(f for f in reopened['fields'] if f['path'] == field['path'])
                self.assertEqual(actual['value'], value)
                self.assertEqual(engine.import_document(reopened), output)

    def test_missing_duplicate_and_readonly_edits_remain_rejected(self) -> None:
        _, _, _, original = self.samples[0]
        for mode in ('missing', 'duplicate', 'readonly', 'wrong_type', 'unknown'):
            doc = copy.deepcopy(original)
            if mode == 'missing':
                doc['fields'].pop(0)
            elif mode == 'duplicate':
                doc['fields'].append(doc['fields'][0])
            elif mode == 'readonly':
                field = next(f for f in doc['fields'] if not f['editable'])
                field.update(editable=True, value='changed')
            else:
                doc['fields'][0]['path'] = [0, 0, 0] if mode == 'wrong_type' else 'unknown'
            with self.subTest(mode=mode), self.assertRaises(BiosError):
                engine.import_document(doc)

    def test_other_real_document_formats_are_unchanged(self) -> None:
        from radeation_cli import gcn, modern, rabit
        for name, backend in (('R9290X.Asus.4096.140805.rom', gcn),
                              ('RX7700XT.XFX.12288.230801.rom', modern),
                              ('X1800XT.PowerColor.256.051123.rom', rabit)):
            with self.subTest(rom=name):
                data = (ROOT / 'bios' / name).read_bytes()
                document = engine.export_document(data)
                self.assertEqual(document, backend.export_document(data))
                self.assertEqual(engine.import_document(document), data)

    def test_readonly_audit_keeps_authoritative_restrictions(self) -> None:
        import contextlib
        import io
        from tools.audit_readonly import audit, restriction
        _, _, schema, document = self.samples[0]
        with contextlib.redirect_stdout(io.StringIO()):
            result = audit([ROOT / 'bios/HD6970.ATI.2048.101124.rom'])['bioses'][0]
        self.assertNotIn('error', result)
        rows = {f['path']: f for f in result['fields']}
        for raw, exported in zip(schema['fields'], document['fields']):
            if not exported['editable']:
                row = rows[str(exported['path'])]
                category, reason = restriction(exported, raw)
                self.assertEqual(row['category'], category)
                self.assertEqual(row['reason'], reason)

    def test_qt_preserves_edits_and_every_binding(self) -> None:
        from radeation_qt.document import EditorDocument
        _, _, _, original = self.samples[0]
        document = copy.deepcopy(original)
        field = next(f for f in document['fields'] if f['name'] == 'Subsystem vendor ID')
        field['value'] ^= 1
        expected = engine.import_document(document)
        opened = EditorDocument(document)
        self.assertEqual(engine.import_document(opened.data), expected)
        self.assertFalse(opened.dirty)
        self.assertTrue({f['path'] for f in opened.data['fields']} <= set(opened.by_key))
        self.assertTrue(all(opened.by_key[f['path']].category == f['category'] for f in opened.data['fields']))
        binding = next(b for b in opened.bindings if b.name == 'Subsystem vendor ID')
        opened.set_values({binding.key: binding.value ^ 1})
        opened.undo()
        self.assertEqual(engine.import_document(opened.data), expected)
        opened.redo()
        self.assertNotEqual(engine.import_document(opened.data), expected)
