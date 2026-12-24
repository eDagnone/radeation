"""Early fan controls retain bounded owners through real ROM round trips."""
import copy
import json
from pathlib import Path
import unittest

from radeation_cli import engine, rabit
from radeation_cli.binary import BiosError, Image

ROOT = Path(__file__).resolve().parents[1]
CASES = ('HD2400.268120.rom', 'HD2600XT.RV630_sapphire_agp.rom')


def data_for(name: str) -> bytes:
    return (ROOT / 'bios' / name).read_bytes()


def fan_fields(document: dict) -> list[dict]:
    return [field for field in document['fields'] if field.get('source', {}).get('kind') == 'command'
            and field['source']['index'] == 57 and field['group'].startswith('Cooling /')]


class EarlyFanParametersTests(unittest.TestCase):

    def test_historical_atom_export_preserves_edits_and_current_validation(self) -> None:
        source = data_for('X1800XT.PowerColor.256.051123.rom')
        previous = rabit.export_document(source)
        previous.pop('decompiler')
        previous['fields'] = json.loads((ROOT / 'tests/fixtures/x1800-previous-fields.json').read_text())
        self.assertEqual(rabit.import_document(previous), source)
        previous['bios'].pop('radedit')
        self.assertEqual(rabit.import_document(previous), source)
        forged_layout = copy.deepcopy(previous)
        forged_layout['bios']['radedit'] = {}
        with self.assertRaises(BiosError):
            rabit.import_document(forged_layout)
        edited = copy.deepcopy(previous)
        field = next(field for field in edited['fields'] if field['path'] == 'features.fan.2.temperature')
        field['value'] = 67
        reopened = rabit.export_document(rabit.import_document(edited))
        self.assertEqual(next(field['value'] for field in reopened['fields']
                              if field['path'] == 'features.fan.2.temperature'), 67)
        for path, value in (('firmware.asic_max_engine_clock', 1),
                            ('memory.profiles.0.timings.tcl', 32),
                            ('features.fan.2.temperature', True)):
            invalid = copy.deepcopy(previous)
            field = next(field for field in invalid['fields'] if field['path'] == path)
            field['value'] = value
            with self.subTest(path=path), self.assertRaises(BiosError):
                rabit.import_document(invalid)
        for key, value in (('offset', 1), ('name', 'invented'),
                           ('description', 'invented'), ('editable', 0)):
            forged = copy.deepcopy(previous)
            field = next(field for field in forged['fields']
                         if field['path'] == 'firmware.max_engine_clock')
            field[key] = value
            with self.subTest(key=key), self.assertRaises(BiosError):
                rabit.import_document(forged)

    def test_combined_scalar_and_disjoint_bit_edits_change_only_intended_bits(self) -> None:
        for name in CASES:
            with self.subTest(name=name):
                source = data_for(name)
                document = engine.export_document(source)
                fields = fan_fields(document)
                wanted = ((0xbc, 0, 8, 51), (0xc4, 0, 8, 66),
                          (0x37, 8, 8, 60), (0x47, 8, 3, 1), (0x47, 11, 3, 2))
                expected = bytearray(source)
                for relative, low, bits, value in wanted:
                    field = next(field for field in fields if (field['source']['relative'],
                                 field['source']['low'], field['bits']) == (relative, low, bits))
                    field['value'] = value
                    offset = field['source']['offset']
                    width = 1 if field['kind'] == 'u8' else 4
                    old = int.from_bytes(expected[offset:offset + width], 'little')
                    mask = ((1 << bits) - 1) << low
                    expected[offset:offset + width] = ((old & ~mask) | (value << low)).to_bytes(width, 'little')
                output = engine.import_document(document)
                self.assertEqual(output, bytes(expected))
                reopened = engine.export_document(output)
                actual = {field['path']: field['value'] for field in reopened['fields']}
                for field in fields:
                    self.assertEqual(actual[field['path']], field['value'])
                self.assertEqual(engine.import_document(reopened), output)

    def test_changed_revision_program_and_framing_refuse_fan_edits(self) -> None:
        for name in CASES:
            for relative, value in ((3, 3), (0x9c, 0xbd), (0xa0, 5), (0xb9, 1), (0xcc, 0)):
                with self.subTest(name=name, relative=relative):
                    source = bytearray(data_for(name))
                    table = Image(source).table('command', 57)
                    source[table['offset'] + relative] = value
                    document = engine.export_document(source)
                    self.assertFalse(fan_fields(document))
                    self.assertEqual(engine.import_document(document), bytes(source))
                    anchored = {exported['path'] for field, exported in
                                zip(engine.schema_for(source)['fields'], document['fields'])
                                if field.get('anchor', [])[:2] == ['command', 57]}
                    self.assertTrue(anchored)
                    for field in document['fields']:
                        if field['path'] in anchored:
                            self.assertFalse(field['editable'])
                    forged = copy.deepcopy(document)
                    field = next(field for field in forged['fields'] if field['path'] in anchored)
                    field['value'] = 1 if field['value'] is None else field['value'] ^ 1
                    with self.assertRaises(BiosError):
                        engine.import_document(forged)

    def test_lm63_controls_preserve_neighbor_bits_and_checksums(self) -> None:
        source = data_for('X1800XT.PowerColor.256.051123.rom')
        document = engine.export_document(source)
        fields = {field['path']: field for field in document['fields']}
        edits = {'features.fan.hysteresis': 5, 'features.fan.spinup_time': 4,
                 'features.fan.spinup_duty': 3, 'features.fan.fast_tach_spinup': 1,
                 'features.fan.2.temperature': 67, 'features.fan.2.duty': 50}
        for path, value in edits.items():
            fields[path]['value'] = value
        output = engine.import_document(document)
        reopened = engine.export_document(output)
        actual = {field['path']: field['value'] for field in reopened['fields']}
        for path, value in edits.items():
            self.assertEqual(actual[path], value)
        self.assertEqual(output[fields['features.fan.spinup_time']['offset']], 0x3c)
        allowed = {fields[path]['offset'] for path in edits}
        allowed.update(range(document['bios']['integrity'], document['bios']['integrity'] + 4))
        allowed.add(0x21)
        changed = {i for i, (a, b) in enumerate(zip(source, output)) if a != b}
        self.assertLessEqual(changed, allowed)
        self.assertEqual(sum(output[:source[2] * 512]) & 255, 0)
        self.assertEqual(engine.import_document(reopened), output)
        self.assertEqual(fields['firmware.asic_max_engine_clock']['name'], '3D acceleration engine clock')


if __name__ == '__main__':
    unittest.main()
