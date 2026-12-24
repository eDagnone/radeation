import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from radeation_cli import engine

ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/HD6970.ATI.2048.101124.rom'
SCHEMA = ROOT / 'bios/json' / (ROM.name + '.json')


def containers(value: object) -> set[int]:
    """Identify every mutable object, whatever its type."""
    if isinstance(value, dict):
        return {id(value)}.union(*map(containers, value.values()))
    if isinstance(value, (list, tuple, set)):
        return {id(value)}.union(*map(containers, value)) if value or not isinstance(value, tuple) else set()
    assert isinstance(value, (str, int, float, type(None))), type(value)
    return set()


class IdentificationTests(unittest.TestCase):
    def identify(self, text: str) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'schema.json'
            path.write_text(text)
            return engine._identify(str(path))

    def test_any_key_order_and_nesting_identifies_like_a_full_parse(self) -> None:
        keys = dict(layout='a', sample='s', header=1, pcir=2, tables=[{'kind': 'data'}])
        fields = dict(fields=[{'name': '"fields"', 'choices': [{'label': 'x "variants"'}]}])
        variants = dict(variants=[{'layout': 'b', 'tables': []}])
        cases = [
            {**keys, **fields}, {**keys, **fields, **variants}, {**fields, **keys, **variants},
            {**variants, **keys, **fields}, {**fields, **variants, **keys},
            {**keys, 'capture': {'fields': 1}, **fields, **variants},
            {**keys, 'note': 'fields', **fields, 'other': 'variants'},
            {**keys, **fields, 'capture': {'variants': [1]}},
            {**keys, **fields, **variants, 'capture': {'variants': [1]}},
        ]
        for value in cases:
            for indent in (None, 2):
                with self.subTest(keys=list(value), indent=indent):
                    actual = self.identify(json.dumps(value, indent=indent))
                    for key in (*keys, 'variants'):
                        self.assertEqual(actual.get(key), value.get(key))

    def test_damaged_files_are_errors(self) -> None:
        for text in ('', '[', '{"layout": "a"', '{"layout": "a", "fields": ['):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.identify(text)


@unittest.skipUnless(ROM.is_file() and SCHEMA.is_file(), 'ROM corpus is not installed')
class SchemaCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = ROM.read_bytes()

    def test_captured_files_identify_like_a_full_parse(self) -> None:
        for path, *_ in engine._schema_files():
            with self.subTest(path=Path(path).name):
                complete = json.loads(Path(path).read_text())
                actual = engine._identify(path)
                for key in ('layout', 'sample', 'header', 'pcir', 'tables', 'variants'):
                    self.assertEqual(actual.get(key), complete.get(key))

    def test_results_share_no_mutable_objects(self) -> None:
        first, second = engine.schema_for(self.data), engine.schema_for(self.data)
        self.assertEqual(first, second)
        self.assertTrue(containers(first).isdisjoint(containers(second)))
        document = engine.export_document(self.data)
        self.assertTrue(containers(document).isdisjoint(containers(engine.export_document(self.data))))
        for field in first['fields']:
            for value in field.values():
                if isinstance(value, (dict, list)):
                    value.clear()
            field.clear()
        self.assertEqual(engine.schema_for(self.data), second)
        self.assertEqual(engine.export_document(self.data), document)

    def test_mutable_input_is_not_remembered(self) -> None:
        data = bytearray(self.data)
        before = engine.schema_for(data)
        offset = next(field['offset'] for field in before['fields'] if field.get('required_prefix'))
        data[offset] ^= 1
        self.assertNotEqual(engine.schema_for(data), before)
        self.assertEqual(engine.schema_for(self.data), before)

    def test_changed_added_and_removed_files_are_noticed(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(engine, 'SCHEMAS', Path(directory)):
            path = Path(directory) / SCHEMA.name
            with self.assertRaises(engine.BiosError):
                engine.schema_for(self.data)
            shutil.copyfile(SCHEMA, path)
            self.assertEqual(engine.schema_for(self.data)['sample'], ROM.name)
            stat = path.stat()
            path.write_text(path.read_text().replace(f'"{ROM.name}"', f'"{ROM.name[:-1]}x"', 1))
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.assertEqual(path.stat().st_size, stat.st_size)
            self.assertEqual(engine.schema_for(self.data)['sample'], ROM.name[:-1] + 'x')
            path.unlink()
            with self.assertRaises(engine.BiosError):
                engine.schema_for(self.data)
        with patch.object(engine, 'SCHEMAS', Path(directory)):
            with self.assertRaises(engine.BiosError):
                engine.schema_for(self.data)

    def test_every_changed_byte_is_found(self) -> None:
        after = bytearray(self.data)
        offsets = {0, 511, 512, 1023, len(after) - 1}
        for offset in offsets:
            after[offset] ^= 255
        self.assertEqual(engine._changed_offsets(self.data, after), offsets)
        self.assertEqual(engine._changed_offsets(self.data[:700], after[:700]), {0, 511, 512})
        self.assertEqual(engine._changed_offsets(self.data, self.data), set())


if __name__ == '__main__':
    unittest.main()
