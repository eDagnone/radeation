"""Semantic exports preserve the complete authoritative field inventory."""
import copy
import datetime as dt
from pathlib import Path
import unittest

from radeation_cli import engine, field_hierarchy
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
