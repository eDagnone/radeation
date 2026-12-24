"""Early fan controls retain bounded owners through real ROM round trips."""
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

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
    def test_previous_export_accepts_exact_timing_name_upgrade_only(self) -> None:
        source = data_for('X1800XT.PowerColor.256.051123.rom')
        baseline = rabit.export_document(source)
        previous = copy.deepcopy(baseline)
        previous.pop('decompiler', None)
        previous['fields'] = json.loads((ROOT / 'tests/fixtures/x1800-previous-fields.json').read_text())
        names = {'tcl': 'tCL', 'trcdr': 'tRCDRD', 'trcdw': 'tRCDWR',
                 'trp': 'tRP', 'trrd': 'tRRD', 'tr2w': 'tR2W', 'trfc': 'tRFC'}
        from radeation_cli.rabit_memory import ATOM_TIMINGS
        old_names = {key: name for key, name, *_ in ATOM_TIMINGS}
        for field in baseline['fields']:
            if field['path'].startswith('memory.profiles.') and '.timings.' in field['path']:
                key = field['path'].rsplit('.', 1)[1]
                field['name'] = names[key]
                prefix = old_names[key] + '. '
                if not field['description'].startswith(prefix):
                    field['description'] = prefix + field['description']
        with patch.object(rabit, 'export_document', return_value=baseline):
            self.assertEqual(rabit.import_document(previous), source)
            for key in ('name', 'description', 'offset'):
                forged = copy.deepcopy(previous)
                field = next(field for field in forged['fields']
                             if field['path'] == 'memory.profiles.0.timings.tcl')
                field[key] = field[key] + 1 if key == 'offset' else field[key] + ' changed'
                with self.subTest(key=key), self.assertRaises(BiosError):
                    rabit.import_document(forged)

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

    def test_real_values_units_and_existing_paths(self) -> None:
        expected = (([20, 70, 75, 80, 85, 90, 95, 98], [27, 35, 37, 39, 42, 45, 48, 135]),
                    ([50, 60, 70, 75, 80, 85, 90, 95], [37, 53, 66, 83, 101, 135, 135, 135]))
        for name, (temperatures, pwm) in zip(CASES, expected):
            with self.subTest(name=name):
                source = data_for(name)
                document = engine.export_document(source)
                self.assertEqual(engine.import_document(document), source)
                fields = fan_fields(document)
                self.assertEqual(len(fields), 29)
                by_relative = {field['source']['relative']: field for field in fields if field['kind'] == 'u8'}
                self.assertEqual([by_relative[0xbc + i]['value'] for i in range(8)], temperatures)
                self.assertEqual([by_relative[0xc4 + i]['value'] for i in range(8)], pwm)
                self.assertTrue(all(by_relative[0xc4 + i]['unit'] == 'PWM counts' for i in range(8)))
                self.assertTrue(all(field['choices'] == [] for field in fields))
                if name.startswith('HD2600'):
                    self.assertEqual(by_relative[0xbc]['path'], 'cooling/fan_curve/temperature_c_t0')
                    self.assertEqual(by_relative[0xc4]['path'], 'cooling/fan_curve/pwm_value_f0')
                    self.assertNotEqual(by_relative[0xbc]['path'], by_relative[0xc4]['path'])
                fw = [field for field in document['fields'] if field.get('source', {}).get('kind') == 'data']
                self.assertEqual([field['unit'] for field in fw], ['10 kHz', '10 kHz'])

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

    def test_relocated_command_preserves_parameters_and_edit_locations(self) -> None:
        for name in CASES:
            source = bytearray(data_for(name))
            image = Image(source)
            table = image.table('command', 57)
            start, width = table['offset'], table['size']
            target = max(t['offset'] + t['size'] for t in image.tables) + 16
            source[target:target + width] = source[start:start + width]
            master = image.u16(image.header + 30)
            source[master + 4 + 57 * 2:master + 6 + 57 * 2] = target.to_bytes(2, 'little')
            document = engine.export_document(source)
            fields = fan_fields(document)
            self.assertEqual(len(fields), 29)
            field = next(field for field in fields if field['source']['relative'] == 0xbc)
            self.assertEqual(field['source']['offset'], target + 0xbc)
            field['value'] = 54
            output = engine.import_document(document)
            expected = bytearray(source)
            expected[target + 0xbc] = 54
            self.assertEqual(output, bytes(expected))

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

    def test_only_authoritatively_optional_fields_may_be_omitted(self) -> None:
        source = data_for(CASES[0])
        document = engine.export_document(source)
        required = [field for field in document['fields'] if not field.get('optional')]
        command_rows = [field for field in document['fields']
                        if field['group'].startswith('Firmware / Commands /')]
        self.assertEqual(len(required), 3)
        self.assertTrue(command_rows)
        document['fields'] = required + command_rows
        self.assertEqual(engine.import_document(document), source)
        missing_command = copy.deepcopy(document)
        missing_command['fields'].pop()
        with self.assertRaises(BiosError):
            engine.import_document(missing_command)
        document.pop('decompiler')
        document['fields'] = required
        self.assertEqual(engine.import_document(document), source)
        document['fields'] = required[:-1]
        for field in document['fields']:
            field['optional'] = True
        with self.assertRaises(BiosError):
            engine.import_document(document)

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
