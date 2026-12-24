"""Real legacy ROM edits preserve bytes outside their validated fields."""
import copy
import json
from pathlib import Path
import unittest

from radeation_cli import engine
from radeation_cli.binary import BiosError, Image
from radeation_cli.identification import refresh_fields

ROOT = Path(__file__).resolve().parents[1]
CASES = ('ATI Radeon HD 4870__RV770_sapphire.rom', 'HD5870.Asus.1024.090914.rom',
         'HD6970.ATI.2048.101124.rom', 'HD2600XT.RV630_sapphire_agp.rom')


def source(name: str = CASES[1]) -> bytes:
    return (ROOT / 'bios' / name).read_bytes()


def named(document: dict, name: str) -> dict:
    return next(f for f in document['fields'] if f['name'] == name)


class RbeFieldParityTests(unittest.TestCase):
    def test_information_roundtrip_and_fixed_date_bounds(self) -> None:
        for name in CASES:
            with self.subTest(name=name):
                data = source(name)
                document = engine.export_document(data)
                self.assertEqual(engine.import_document(document), data)
                edits = {'Date and Time': '01/02/03 04:05', 'Controller Type': 'GPU',
                         'BIOS Revision': 'ATOM-TEST', 'Copyright': '(C) Test'}
                expected = bytearray(data)
                schema = engine.schema_for(data)
                for field in schema['fields']:
                    if field['name'] in edits:
                        self.assertFalse(field['read_only'])
                        value = edits[field['name']]
                        named(document, field['name'])['value'] = value
                        expected[field['offset']:field['offset'] + field['length']] = value.encode().ljust(field['length'], b' ')
                output = engine.import_document(document)
                self.assertEqual(output, bytes(expected))
                self.assertEqual(output[0x5e:0x70], data[0x5e:0x70])
                reopened = engine.export_document(output)
                for key, value in edits.items():
                    self.assertEqual(named(reopened, key)['value'], value)
                    self.assertTrue(named(reopened, key)['editable'])
                self.assertEqual(engine.import_document(reopened), output)

    def test_string_capacity_nul_latin1_and_malformed_chain(self) -> None:
        data = source()
        for name in ('Date and Time', 'Controller Type', 'BIOS Revision', 'Copyright'):
            field = named(engine.schema_for(data), name)
            for value in ('X' * (field['length'] + 1), 'X\0Y'):
                document = engine.export_document(data)
                named(document, name)['value'] = value
                with self.subTest(name=name, value=value), self.assertRaises(BiosError):
                    engine.import_document(document)
            document = engine.export_document(data)
            named(document, name)['value'] = 'é'
            reopened = engine.export_document(engine.import_document(document))
            self.assertEqual(named(reopened, name)['value'], 'é')
            self.assertTrue(named(reopened, name)['editable'])
        for pointer in (0x20, 0xff):
            broken = bytearray(data)
            broken[0x6e] = pointer
            document = engine.export_document(broken)
            self.assertFalse(named(document, 'BIOS Part Number')['editable'])
            forged = copy.deepcopy(document)
            named(forged, 'BIOS Part Number')['value'] = '113-FORGED'
            with self.assertRaises(BiosError):
                engine.import_document(forged)
            for field in document['fields']:
                if field['name'] in ('Controller Type', 'BIOS Revision', 'Copyright'):
                    self.assertFalse(field['editable'])
            self.assertEqual(engine.import_document(document), bytes(broken))
        broken = bytearray(data)
        broken[334:Image(data).header] = b'X' * (Image(data).header - 334)
        document = engine.export_document(broken)
        self.assertFalse(named(document, 'BIOS Revision')['editable'])
        self.assertEqual(engine.import_document(document), bytes(broken))

    def test_part_number_expansion_relocates_following_fields_without_duplicates(self) -> None:
        data = source()
        for reverse in (False, True):
            document = engine.export_document(data)
            named(document, 'BIOS Part Number')['value'] += 'ABCD'
            named(document, 'Controller Type')['value'] = 'GPU'
            named(document, 'BIOS Revision')['value'] = 'ATOM-EDIT'
            named(document, 'Copyright')['value'] = '(C) Edited'
            if reverse:
                document['fields'].reverse()
            output = engine.import_document(document)
            reopened = engine.export_document(output)
            self.assertEqual(named(reopened, 'Controller Type')['value'], 'GPU')
            self.assertEqual(named(reopened, 'BIOS Revision')['value'], 'ATOM-EDIT')
            self.assertEqual(named(reopened, 'Copyright')['value'], '(C) Edited')
            self.assertEqual(engine.import_document(reopened), output)
            schema = engine.schema_for(output)
            refresh_fields(output, schema)
            self.assertEqual(len(schema['fields']), len({tuple(f['path']) for f in schema['fields']}))
        schema = engine.schema_for(source(CASES[0]))
        refresh_fields(source(CASES[0]), schema)
        self.assertEqual(len(schema['fields']), len({tuple(f['path']) for f in schema['fields']}))

    def test_pci_aliases_mirror_and_conflicts_are_order_independent(self) -> None:
        for name in CASES[1:]:
            data = source(name)
            schema = engine.schema_for(data)
            aliases = [named(schema, key) for key in ('PCI Device ID', 'PCI Device ID (ROM strap)')]
            for alias in aliases:
                document = engine.export_document(data)
                named(document, alias['name'])['value'] = '0x1234'
                expected = bytearray(data)
                for field in aliases:
                    expected[field['offset']:field['offset'] + 2] = b'\x34\x12'
                self.assertEqual(engine.import_document(document), bytes(expected))
            document = engine.export_document(data)
            for key in ('PCI Device ID', 'PCI Device ID (ROM strap)'):
                named(document, key)['value'] = 0x1234
            output = engine.import_document(document)
            self.assertEqual(engine.import_document(engine.export_document(output)), output)
            for invalid in ('oops', True, 2.5):
                bad = engine.export_document(data)
                named(bad, 'PCI Device ID')['value'] = invalid
                with self.assertRaisesRegex(BiosError, 'PCI Device ID'):
                    engine.import_document(bad)
            for reverse in (False, True):
                bad = copy.deepcopy(document)
                named(bad, 'PCI Device ID')['value'] = 0x1235
                if reverse:
                    bad['fields'].reverse()
                with self.assertRaisesRegex(BiosError, 'Conflicting PCI'):
                    engine.import_document(bad)
            broken = bytearray(data)
            broken[aliases[1]['offset']] ^= 1
            document = engine.export_document(broken)
            self.assertFalse(named(document, 'PCI Device ID')['editable'])
            self.assertFalse(named(document, 'PCI Device ID (ROM strap)')['editable'])

    def test_hd4870_fan_fields_edit_disjoint_bits_without_normalization(self) -> None:
        data = source(CASES[0])
        document = engine.export_document(data)
        fields = [f for f in document['fields'] if f['editable'] and
                  f.get('source', {}).get('kind') == 'command' and f['source']['index'] == 57]
        self.assertEqual(len(fields), 30)
        expected = bytearray(data)
        for index, field in enumerate(fields):
            value = (field['value'] + 1) % (1 << field['bits'])
            field['value'] = value
            location = field['source']
            width = location['size']
            mask = ((1 << field['bits']) - 1) << location['low']
            at = location['offset']
            previous = int.from_bytes(expected[at:at + width], 'little')
            expected[at:at + width] = ((previous & ~mask) | (value << location['low'])).to_bytes(width, 'little')
            if 'duty' in field['name'].lower() or field['name'].endswith('PWM'):
                self.assertEqual(field['unit'], 'PWM counts')
        output = engine.import_document(document)
        self.assertEqual(output, bytes(expected))
        reopened = engine.export_document(output)
        actual = {tuple(f['path']): f for f in reopened['fields']}
        for field in fields:
            self.assertEqual(actual[tuple(field['path'])]['value'], field['value'])
        self.assertEqual(engine.import_document(reopened), output)

    def test_hd4870_fan_requires_complete_program_and_relocates(self) -> None:
        data = source(CASES[0])
        image = Image(data)
        table = image.table('command', 57)
        for relative in (3, 6, 11, 17, 41, 70, 72, 94):
            broken = bytearray(data)
            broken[table['offset'] + relative] ^= 1
            document = engine.export_document(broken)
            self.assertFalse(any(f['editable'] and f.get('source', {}).get('index') == 57
                                 for f in document['fields']))
            self.assertEqual(engine.import_document(document), bytes(broken))
        relocated = bytearray(data)
        target = max(t['offset'] + t['size'] for t in image.tables) + 16
        relocated[target:target + table['size']] = data[table['offset']:table['offset'] + table['size']]
        master = image.u16(image.header + 30)
        relocated[master + 118:master + 120] = target.to_bytes(2, 'little')
        document = engine.export_document(relocated)
        field = named(document, 'Maximum fan temperature')
        field['value'] = 102
        output = engine.import_document(document)
        expected = bytearray(relocated)
        at = target + 0x1d
        packed = int.from_bytes(expected[at:at + 4], 'little')
        expected[at:at + 4] = ((packed & ~(255 << 17)) | (102 << 17)).to_bytes(4, 'little')
        self.assertEqual(output, bytes(expected))

    def test_native_information_field_bytes_when_oracle_is_available(self) -> None:
        oracle = ROOT / 'tools/external/radeon-bios-editor/oracle/results/hd5870-cases'
        if not oracle.exists():
            self.skipTest('Optional recovered native oracle fixtures are absent')
        data = (oracle / 'input.rom').read_bytes()
        cases = json.loads((oracle / 'diffs.json').read_text())
        for key, name in (('date', 'Date and Time'), ('chip', 'Controller Type'),
                          ('copyright', 'Copyright'), ('atom-version', 'BIOS Revision')):
            document = engine.export_document(data)
            named(document, name)['value'] = cases[key]['actions'][0][2]
            output = engine.import_document(document)
            field = named(engine.schema_for(data), name)
            start, length = field['offset'], field['length']
            native = (oracle / (key + '.rom')).read_bytes()
            self.assertEqual(output[start:start + length], native[start:start + length])


if __name__ == '__main__':
    unittest.main()
