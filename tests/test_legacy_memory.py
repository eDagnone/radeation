"""Memory modules decoded from VRAM_Info 1.3, 1.4 and 2.1."""
import contextlib
import json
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
        for name in ('HD3850.RV670sapphire.bin', 'HD5870.Asus.1024.090914.rom', 'HD6970.ATI.2048.101124.rom'):
            with self.subTest(name):
                data = rom(name)
                captured = json.loads((ROOT / f'radeation_cli/legacy_layouts/{name}.json').read_text())
                places = {(field['name'].strip(), field['offset'], field['kind']) for field in timings(captured)}
                self.assertEqual({(field['name'], field['offset'], field['kind'])
                                  for field in module_fields(Image(data)) if field['tab'] == 'MemInfo'}, places)

    def test_clock_registers_match_the_captured_layout(self) -> None:
        data = rom('HD6970.ATI.2048.101124.rom')
        # The layout also lists the D1 copy, which shares its value, and has no name for 0x2b54.
        captured = {(field['name'].strip().replace('NOT_IN_DATABASE_2b54 ', 'MC_SEQ_WR_CTL_2'), field['offset'])
                    for field in engine.schema_for(data)['fields']
                    if field['function'].startswith('Clock dependent') and '_D1[' not in field['name']}
        decoded = {(field['name'], field['offset']) for field in module_fields(Image(data)) if field['tab'] == 'MemAdjustment'}
        self.assertEqual(len(captured), 133)
        self.assertLessEqual(captured, decoded)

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

    def test_hd_6000_edits_change_one_register(self) -> None:
        for path in sorted((ROOT / 'bios').glob('*6[67]*(67??)__*.rom')):
            with self.subTest(path.name):
                data = path.read_bytes()
                document, schema = engine.export_document(data), engine.schema_for(data)
                found = [field for field in schema['fields'] if field['name'].startswith('mmMC_SEQ_RAS_TIMING')]
                self.assertTrue(timings(schema) and found)
                document['fields'][schema['fields'].index(found[-1])]['value'] ^= 1
                output = engine.import_document(document)
                self.assertEqual({i for i, (a, b) in enumerate(zip(output, data)) if a != b} - {0x21}, {found[-1]['offset']})

    def test_reserved_flag_of_hd_6000_cards_is_read_only(self) -> None:
        # Linux's atombios.h: ucFlag at offset 15 of ATOM_VRAM_MODULE_V4, ucReserve in ATOM_VRAM_MODULE_V7
        for name, editable in (('HD5870.Asus.1024.090914.rom', True), ('HD6970.ATI.2048.101124.rom', False),
                               ('Radeon HD 6870 (6738)__kernel-bug-attachment-124081.rom', False)):
            if not (ROOT / 'bios' / name).exists():
                continue
            with self.subTest(name):
                data = rom(name)
                document, fields = engine.export_document(data), engine.schema_for(data)['fields']
                field = next(field for field in timings(dict(fields=fields)) if field['name'].strip() == 'Enable/Disable Flag')
                document['fields'][fields.index(field)]['value'] ^= 1
                with contextlib.nullcontext() if editable else self.assertRaises(engine.BiosError):
                    engine.import_document(document)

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
