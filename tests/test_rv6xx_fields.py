import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from radeation_cli import codec, engine


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = {
    'HD2600XT.RV630_sapphire_agp.rom': 1164,
    'HD3850.RV670msi_V112.rom': 1042,
    'HD3850.RV670sapphire.bin': 1106,
    'HD3870X2.R680sapphire.rom': 1099,
    'HD3870.RV670_sapphire.rom': 844,
}


class RV6xxFieldTests(unittest.TestCase):
    def test_native_field_values_and_metadata(self) -> None:
        for name, count in SAMPLES.items():
            with self.subTest(rom=name):
                data = (ROOT / 'bios' / name).read_bytes()
                captured = json.loads((engine.SCHEMAS / (name + '.json')).read_text())
                self.assertEqual(captured['capture']['source_sha256'], hashlib.sha256(data).hexdigest())
                schema = engine.schema_for(data)
                self.assertEqual(schema['sample'], name)
                self.assertEqual(len(captured['fields']), count)
                document = engine.export_document(data)
                self.assertEqual(len(document['fields']), len(schema['fields']))
                by_path = {tuple(field['path']): (field, exported)
                           for field, exported in zip(schema['fields'], document['fields'])}
                self.assertEqual(len(by_path), len(schema['fields']))
                unavailable = []
                for original in captured['fields']:
                    self.assertIn(tuple(original['path']), by_path)
                    field, exported = by_path[tuple(original['path'])]
                    with self.subTest(path=field['path'], field=field['name']):
                        semantic_fan = (exported.get('source', {}).get('kind') == 'command'
                                        and exported['source']['index'] == 57)
                        for key in ('path', 'tab', 'function'):
                            self.assertEqual(field[key], original[key])
                        self.assertIsInstance(exported['path'], str)
                        for key in ('name', 'kind', 'choices'):
                            self.assertEqual(exported[key], [] if key == 'choices' and semantic_fan else original[key])
                        if field['supported']:
                            if semantic_fan and original['choices']:
                                native = next(choice['value'] for choice in original['choices']
                                              if choice['label'] == original['original_display'])
                                self.assertEqual(exported['value'], native)
                                self.assertEqual(codec.display(data, field), hex(native) if field['radix'] == 16 else str(native))
                            else:
                                self.assertEqual(codec.display(data, field), original['original_display'])
                            self.assertEqual(exported['value'], codec.read(data, field))
                            self.assertEqual(exported['editable'], not field['read_only'])
                        else:
                            unavailable.append(field['name'])
                # The graph control is represented by the nested PowerPlay document.
                self.assertEqual(unavailable, ['Power states table', 'Compare this bios to ',
                                              'Compare exposed registers settings for : '])
                self.assertIn('powerplay', document)
                self.assertEqual(engine.import_document(document), data)

    def test_bin_schema_discovery_ignores_exported_documents(self) -> None:
        name = 'HD3850.RV670sapphire.bin'
        schema = (engine.SCHEMAS / (name + '.json')).read_text()
        data = (ROOT / 'bios' / name).read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / (name + '.json')).write_text(schema)
            (folder / 'exported.json').write_text('{"format":"atombios-json"}')
            (folder / (name + '.oracle.json')).write_text('{"tabs":[]}')
            with patch.object(engine, 'SCHEMAS', folder):
                self.assertEqual(engine.schema_for(data)['sample'], name)


if __name__ == '__main__':
    unittest.main()
