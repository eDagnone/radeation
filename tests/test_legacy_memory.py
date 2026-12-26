"""Memory modules decoded from VRAM_Info 1.3 and 1.4."""
from pathlib import Path
import unittest

from radeation_cli import codec, engine
from radeation_cli.binary import Image
from radeation_cli.legacy_memory import module_fields

ROOT = Path(__file__).resolve().parents[1]


def rom(name: str) -> bytes:
    return (ROOT / 'bios' / name).read_bytes()


def timings(schema: dict) -> list[dict]:
    return [field for field in schema['fields'] if field['function'].startswith('Memory Information Block')
            and field['name'] != 'Disabled channels']


class LegacyMemoryTests(unittest.TestCase):

    def test_decoded_modules_match_the_captured_layouts(self) -> None:
        # These samples have layouts captured from the native editor.
        for name in ('HD3850.RV670sapphire.bin', 'HD5870.Asus.1024.090914.rom'):
            with self.subTest(name):
                data = rom(name)
                places = {(field['name'].strip(), field['offset'], field['kind'])
                          for field in timings(engine.schema_for(data))}
                self.assertEqual({(field['name'], field['offset'], field['kind'])
                                  for field in module_fields(Image(data))}, places)

    def test_edit_changes_one_timing(self) -> None:
        for name in ('ATI Radeon HD 4870__RV770_sapphire.rom', 'ATI Radeon HD 5770__Juniper_Powercolor.rom',
                     'ATI Radeon HD 5450__Cedarsapphire.rom', 'HD2400.268120.rom'):
            with self.subTest(name):
                data = rom(name)
                document = engine.export_document(data)
                self.assertEqual(engine.import_document(document), data)
                schema = engine.schema_for(data)
                field = next(field for field in timings(schema) if field['name'].strip() == 'tRFC')
                item = document['fields'][schema['fields'].index(field)]
                item['value'] += 1
                expected = bytearray(data)
                codec.write(expected, field, item['value'])
                output = engine.import_document(document)
                self.assertEqual({i for i, (a, b) in enumerate(zip(output, data)) if a != b} - {0x21},
                                 {field['offset']})
                self.assertEqual(output[field['offset']], expected[field['offset']])

    def test_unknown_structure_adds_nothing(self) -> None:
        data = rom('ATI Radeon HD 4870__RV770_sapphire.rom')
        image = Image(data)
        start = image.table('data', 28)['offset']
        self.assertTrue(module_fields(image))
        module = start + 20
        for offset, value in ((start + 4, 0xff), (start + 19, 9), (module + 4, 1), (module + 11, 0xf0)):
            with self.subTest(offset=offset - start):
                changed = bytearray(data)
                changed[offset] = value
                self.assertEqual(module_fields(Image(bytes(changed), strict=False)), [])


if __name__ == '__main__':
    unittest.main()
