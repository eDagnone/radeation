"""Modern record views preserve policy identity without implying graph semantics."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from radeation_cli import engine
from radeation_cli.binary import BiosError
from radeation_qt.document import EditorDocument, curves

ROOT = Path(__file__).resolve().parents[1]
NAMES = ('RXVega64.AMD.8192.170320', 'RX5700XT.Dicasver.8192.230213',
         'RX6700XT.Biostar.12288.210125', 'RX7700XT.XFX.12288.230801',
         'RX9070XT.PowerColor.16384.250813')


class ModernRecordDocumentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sources = {name: (ROOT / 'bios' / (name + '.rom')).read_bytes() for name in NAMES}
        cls.exports = {name: engine.export_document(data) for name, data in cls.sources.items()}

    def test_each_field_has_one_binding_and_each_policy_has_its_own_scope(self) -> None:
        for name, exported in self.exports.items():
            with self.subTest(sample=name):
                doc = EditorDocument(exported)
                self.assertEqual(len(doc.bindings), len(exported['fields']))
                self.assertEqual(len(doc.by_key), len(doc.bindings))
                self.assertFalse(any(b.key.startswith('powerplay/') for b in doc.bindings))
                self.assertEqual(any(b.editable for b in doc.bindings), 'RX5700XT' in name)
                self.assertEqual(bool(curves(doc)), 'RX7700XT' not in name)
                self.assertFalse(doc.dirty)
                bindings = {b.entry['path']: b for b in doc.bindings}
                for field in exported['fields']:
                    self.assertEqual(bindings[field['path']].entry, field)
                for policy in exported['powerplay']:
                    for section, shape in policy['sections'].items():
                        for index, record in enumerate(shape['records']):
                            for field_name, entry in record['fields'].items():
                                binding = bindings[entry['path']]
                                self.assertEqual(binding.key,
                                    f"pp/{policy['offset']:x}/{section}/{index}/{field_name}")
                                self.assertEqual(binding.category, 'PowerPlay')
                binding = next(b for b in doc.bindings if b.key.startswith('pp/'))
                with self.assertRaisesRegex(ValueError, 'read-only'):
                    doc.set_values({binding.key: binding.value + 1})

    def test_existing_exports_import_and_gain_sections_without_changing_source(self) -> None:
        for name in NAMES:
            historical = ROOT / 'bios/json' / (name + '.json')
            for omit_sections in (False, True):
                with (self.subTest(sample=name, omit_sections=omit_sections),
                      tempfile.TemporaryDirectory() as folder):
                    old = json.loads(historical.read_text())
                    source = historical
                    if omit_sections:
                        for policy in old['powerplay']:
                            policy.pop('sections', None)
                        source = Path(folder) / 'without-sections.json'
                        source.write_text(json.dumps(old))
                    self.assertEqual(engine.import_document(old), self.sources[name])
                    doc = EditorDocument(old, source)
                    self.assertEqual(doc.data, self.exports[name])
                    output = Path(folder) / 'normalized.json'
                    rom = Path(folder) / 'unchanged.rom'
                    doc.save(output)
                    doc.save(rom, rom=True)
                    self.assertEqual(rom.read_bytes(), self.sources[name])
                    self.assertEqual(EditorDocument.load(output).values(), doc.values())
                    self.assertFalse(doc.dirty)

    def test_old_export_compatibility_does_not_allow_tampering(self) -> None:
        source = self.exports[NAMES[-1]]
        for old in (False, True):
            for change in ('value', 'editable', 'metadata', 'policy', 'remove', 'extra', 'partial'):
                with self.subTest(old=old, change=change):
                    doc = copy.deepcopy(source)
                    if old:
                        for policy in doc['powerplay']:
                            del policy['sections']
                    field = next(f for f in doc['fields'] if f['path'].startswith('powerplay/'))
                    if change == 'value':
                        field['value'] += 1
                    elif change == 'editable':
                        field['editable'] = True
                    elif change == 'metadata':
                        field['definition']['relative_offset'] += 1
                    elif change == 'policy':
                        doc['powerplay'][0]['provenance']['rom_offset'] = -1
                    elif change == 'remove':
                        doc['fields'].remove(field)
                    elif change == 'extra':
                        doc['powerplay'][0]['unexpected'] = True
                    else:
                        doc['powerplay'][0]['sections'] = {}
                    with self.assertRaises(BiosError):
                        EditorDocument(doc)

    def test_serialized_section_fields_are_validated_independently(self) -> None:
        source = self.exports[NAMES[1]]
        for change in ('value', 'editable', 'metadata', 'remove'):
            with self.subTest(change=change):
                doc = json.loads(json.dumps(source))
                fields = next(iter(doc['powerplay'][0]['sections'].values()))['records'][0]['fields']
                field = next(iter(fields.values()))
                if change == 'value':
                    field['value'] += 1
                elif change == 'editable':
                    field['editable'] = True
                elif change == 'metadata':
                    field['description'] = 'changed'
                else:
                    fields.pop(next(iter(fields)))
                with self.assertRaises(BiosError):
                    EditorDocument(doc)
