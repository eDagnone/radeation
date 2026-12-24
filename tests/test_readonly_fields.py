"""Previously locked stored text and ACPI enumerations roundtrip without relocation."""
import copy
from pathlib import Path
import unittest

from radeation_cli import engine
from radeation_cli.binary import BiosError
from radeation_cli.identification import _strings
from radeation_cli.binary import Image
from radeation_qt.document import EditorDocument
from tests.test_gcn import ROMS
from tests.test_rbe_field_parity import CASES

ROOT = Path(__file__).resolve().parents[1]


class ReadonlyFieldAuditTests(unittest.TestCase):
    def test_gcn_identification_chain_is_editable_without_relocation(self) -> None:
        for path in ROMS:
            data = path.read_bytes()
            document = engine.export_document(data)
            selected = [f for f in document['fields'] if f['path'].startswith('board/strings/')]
            self.assertGreaterEqual(len(selected), 8)
            allowed = {0x21}
            for field in selected:
                self.assertTrue(field['editable'], field['path'])
                field['value'] = 'T'
                allowed.update(range(field['offset'], field['offset'] + field['size'] - 1))
            output = engine.import_document(document)
            self.assertEqual(len(output), len(data))
            self.assertTrue(all(i in allowed for i, (a, b) in enumerate(zip(data, output)) if a != b))
            reopened = engine.export_document(output)
            for field in reopened['fields']:
                if field['path'].startswith('board/strings/'):
                    self.assertEqual(field['value'].rstrip(), 'T')
            self.assertEqual(engine.import_document(reopened), output)

    def test_legacy_text_and_acpi_are_stored_values(self) -> None:
        for name in CASES:
            data = (ROOT / 'bios' / name).read_bytes()
            document = engine.export_document(data)
            schema = engine.schema_for(data)
            by_path = {str(raw['path']): f for raw, f in zip(schema['fields'], document['fields'])}
            allowed = set()
            values = {}
            for field in schema['fields']:
                text = field.get('identification') in (2, 3, 9, 10, 12)
                acpi = field.get('description', '').startswith('Stored ACPI display enumeration;')
                if not (text or acpi):
                    continue
                exported = by_path[str(field['path'])]
                self.assertTrue(exported['editable'], exported['name'])
                value = 'T' if text else exported['value'] ^ 1
                exported['value'] = value
                values[exported['path']] = value
                allowed.update(range(field['offset'], field['offset'] + (field['length'] if text else 4)))
            self.assertTrue(values)
            output = engine.import_document(document)
            self.assertTrue(all(i in allowed for i, (a, b) in enumerate(zip(data, output)) if a != b))
            reopened = engine.export_document(output)
            for field in reopened['fields']:
                if str(field['path']) in values:
                    self.assertEqual(field['value'], values[str(field['path'])])
            self.assertEqual(engine.import_document(reopened), output)

    def test_bounds_and_fake_acpi_labels_remain_protected(self) -> None:
        for path in (ROMS[0], ROOT / 'bios' / CASES[1]):
            original = engine.export_document(path.read_bytes())
            target = next(f for f in original['fields'] if f['name'] == 'Bus Type' and f['kind'] == 'string')
            for value in ('T\0X', 'X' * 1000):
                document = copy.deepcopy(original)
                next(f for f in document['fields'] if f['path'] == target['path'])['value'] = value
                with self.assertRaises(BiosError):
                    engine.import_document(document)
            if original['format'] == 'atombios-json':
                fields = engine.schema_for(path.read_bytes())['fields']
                for field in fields:
                    if 'ACPI enumeration' in field['name'] and field.get('object_anchor', [])[2:4] != ['record', 4]:
                        self.assertTrue(field['read_only'])

    def test_qt_uses_the_backend_permissions(self) -> None:
        for path in (ROMS[0], ROOT / 'bios' / CASES[1]):
            doc = EditorDocument.load(path)
            bindings = [b for b in doc.bindings if b.name in ('Bus Type', 'Memory Type') and b.entry['kind'] == 'string']
            self.assertEqual(len(bindings), 2)
            self.assertTrue(all(b.editable for b in bindings))
            doc.set_values({b.key: 'T' for b in bindings})
            self.assertTrue(doc.dirty)
            doc.undo()
            self.assertFalse(doc.dirty)

    def test_gcn_historical_permissions_preserve_pending_edits(self) -> None:
        data = ROMS[0].read_bytes()
        document = engine.export_document(data)
        for field in document['fields']:
            if field['path'].startswith('board/strings/') and field['path'].rsplit('/', 1)[1] not in ('0', '4', '8'):
                field['editable'] = False
        self.assertEqual(engine.import_document(document), data)
        field = next(f for f in document['fields'] if f['path'] == 'board/strings/2')
        field['value'] = 'T'
        output = engine.import_document(document)
        self.assertEqual(next(f for f in engine.export_document(output)['fields'] if f['path'] == field['path'])['value'].rstrip(), 'T')
        field['offset'] += 1
        with self.assertRaises(BiosError):
            engine.import_document(document)

    def test_legacy_optional_identification_tail_stops_at_empty_string(self) -> None:
        data = bytearray((ROOT / 'bios' / CASES[0]).read_bytes())
        spans = _strings(data, Image(data))
        self.assertGreater(len(spans), 8)
        data[spans[8][0]] = 0
        self.assertEqual(len(_strings(data, Image(data))), 8)
        document = engine.export_document(data)
        for field in document['fields']:
            if field['name'] in ('Changelist', 'Build number', 'Config file'):
                self.assertFalse(field['editable'])
