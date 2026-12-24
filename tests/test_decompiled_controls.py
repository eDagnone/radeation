import copy
from pathlib import Path
import unittest
from unittest.mock import patch

from radeation_cli import atom_command_fields, atom_decompile, engine
from radeation_cli.binary import BiosError

ROOT = Path(__file__).resolve().parents[1]


class DecompiledControlTests(unittest.TestCase):
    def setUp(self) -> None:
        # Some tests observe or replace the decompiler, so none may start from a cached result.
        atom_command_fields._literals.cache_clear()
        engine._packed_schema.cache_clear()
        atom_decompile.survey_table.cache_clear()

    def load(self, name: str = 'RX580.Asus.8192.170328.rom') -> tuple[bytes, dict]:
        data = (ROOT / 'bios' / name).read_bytes()
        return data, engine.export_document(data)

    def test_load_invokes_decompiler_and_delay_edits_round_trip(self) -> None:
        for name in ('HD5870.Asus.1024.090914.rom', 'HD7970.XFX.3072.120715.rom',
                     'X1800XT.PowerColor.256.051123.rom'):
            with self.subTest(name=name):
                data = (ROOT / 'bios' / name).read_bytes()
                with patch.object(atom_decompile, 'survey_rom', wraps=atom_decompile.survey_rom) as decompile:
                    doc = engine.export_document(data)
                self.assertTrue(decompile.called)
                self.assertTrue(doc['decompiler']['available'])
                self.assertEqual(engine.import_document(doc), data)
                field = next(f for f in doc['fields'] if f.get('source', {}).get('kind') == 'command'
                             and f.get('unit') in ('ms', 'us') and f['editable'])
                offset = field['source']['offset']
                old = field['value']
                field['value'] = old ^ 1
                output = engine.import_document(doc)
                self.assertEqual(output[offset], data[offset] ^ 1)
                reopened = engine.export_document(output)
                self.assertEqual(next(f['value'] for f in reopened['fields'] if f['path'] == field['path']), old ^ 1)

    def test_unknown_immediate_cannot_be_unlocked_by_metadata(self) -> None:
        _, doc = self.load()
        field = next(f for f in doc['fields'] if f['path'].startswith('command_constants/') and not f['editable'])
        field['editable'] = True
        field['value'] ^= 1
        with self.assertRaisesRegex(BiosError, 'read-only'):
            engine.import_document(doc)

    def test_voltage_domain_is_enforced_and_metadata_cannot_bypass_it(self) -> None:
        _, doc = self.load()
        field = next(f for f in doc['fields'] if f['path'] == 'firmware/BootUpVDDCIVoltage')
        self.assertEqual(field['allowed_values'], [800, 850, 900, 950])
        for invalid in (0, 851):
            edited = copy.deepcopy(doc)
            candidate = next(f for f in edited['fields'] if f['path'] == field['path'])
            candidate.update(value=invalid, allowed_values=[invalid], choices=[])
            with self.assertRaisesRegex(BiosError, 'must be one of'):
                engine.import_document(edited)
        field['value'] = 900
        self.assertEqual(next(f['value'] for f in engine.export_document(engine.import_document(doc))['fields']
                              if f['path'] == field['path']), 900)

    def test_zero_source_voltage_does_not_disable_domain_validation(self) -> None:
        data, doc = self.load()
        original = next(f for f in doc['fields'] if f['path'] == 'firmware/BootUpVDDCIVoltage')
        raw = bytearray(data)
        raw[original['offset']:original['offset'] + 2] = b'\0\0'
        source = bytes(raw)
        doc = engine.export_document(source)
        self.assertEqual(engine.import_document(doc), source)
        field = next(f for f in doc['fields'] if f['path'] == original['path'])
        self.assertEqual(field['allowed_values'], [800, 850, 900, 950])
        field['value'] = 851
        with self.assertRaisesRegex(BiosError, 'must be one of'):
            engine.import_document(doc)

    def test_lut_and_consumer_edits_use_new_domain(self) -> None:
        _, doc = self.load('HD7970.XFX.3072.120715.rom')
        lookup = {f['path']: f for f in doc['fields']}
        lookup['voltage/objects/0/lut/3/voltage_level_mv']['value'] = 1030
        lookup['firmware/BootUpVDDCVoltage']['value'] = 1030
        lookup['firmware/BootUpVDDCVoltage']['allowed_values'] = [1030]
        output = engine.import_document(doc)
        fields = {f['path']: f for f in engine.export_document(output)['fields']}
        self.assertIn(1030, fields['firmware/BootUpVDDCVoltage']['allowed_values'])
        self.assertNotIn(1025, fields['firmware/BootUpVDDCVoltage']['allowed_values'])
        self.assertEqual(fields['firmware/BootUpVDDCVoltage']['value'], 1030)

    def test_powerplay_domain_rejects_invalid_memory_voltage(self) -> None:
        _, doc = self.load('HD7970.XFX.3072.120715.rom')
        field = doc['powerplay']['sections']['vddci_mclk_dependency']['records'][0]['fields']['Voltage']
        self.assertEqual(field['allowed_values'], [875])
        field.update(value=876, allowed_values=[876])
        with self.assertRaisesRegex(BiosError, 'must be one of'):
            engine.import_document(doc)

    def test_older_json_without_generated_fields_and_constraints_still_loads(self) -> None:
        for name in ('RX580.Asus.8192.170328.rom', 'X1800XT.PowerColor.256.051123.rom'):
            data, doc = self.load(name)
            doc.pop('decompiler')
            doc['fields'] = [f for f in doc['fields'] if not f['path'].startswith('command_constants/')]
            for field in doc['fields']:
                if 'allowed_values' in field and field['path'].startswith('firmware/'):
                    field.pop('allowed_values')
                    field.pop('choices')
            for section in doc.get('powerplay', {}).get('sections', {}).values():
                for record in section['records']:
                    for field in record['fields'].values():
                        field.pop('allowed_values', None)
                        field.pop('choices', None)
            self.assertEqual(engine.import_document(doc), data)

    def test_decompiler_failure_keeps_existing_fields_available(self) -> None:
        with patch.object(atom_decompile, 'survey_rom', side_effect=BiosError('bad command')):
            _, doc = self.load()
        self.assertFalse(doc['decompiler']['available'])
        self.assertTrue(any(f['editable'] for f in doc['fields']))


if __name__ == '__main__':
    unittest.main()
