"""Real extracted policies, version boundaries, and captured MPT coverage."""
import base64
import copy
import hashlib
import json
import math
from pathlib import Path
import unittest
from unittest.mock import patch

from radeation_cli import modern
from radeation_cli.binary import BiosError
from radeation_cli.gcn_fields import Fields
from radeation_cli.powerplay import modern_policy
from tools.gcn_oracle.check_mpt_field_coverage import check, compare

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/powerplay/reference/modern'


def decode(data: bytes | bytearray) -> tuple[dict, dict[str, dict]]:
    fields = Fields(data)
    policies = modern_policy.decode(data, [dict(offset=0, size=len(data))], fields)
    return policies[0], {field['name']: field for field in fields.items}


class ModernPolicyCoverageTests(unittest.TestCase):
    def test_real_extracted_values_and_distinct_navi24_tail(self) -> None:
        for name, family, version, fan, controller in (
                ('vega20', 'vega20', 3, 4950, 1462),
                ('navi21', 'navi21', 6, 3300, 2146),
                ('navi23', 'navi23', 6, 3300, 2146),
                ('navi24-v5', 'navi24', 5, 3630, 2366),
                ('navi24-v6', 'navi24', 6, 3630, 2366)):
            data = (FIXTURES / (name + '.bin')).read_bytes()
            policy, fields = decode(data)
            with self.subTest(fixture=name):
                self.assertEqual((policy['family'], policy['smu_version']), (family, version))
                self.assertEqual(policy['decoded_sections'], ['wrapper', 'smc_pptable'])
                self.assertEqual(policy['limitations'], [])
                self.assertEqual(fields['smc_pptable/FanMaximumRpm']['value'], fan)
                self.assertEqual(fields['smc_pptable/I2cControllers/0/Enabled']['offset'], controller)
                self.assertEqual(bytes.fromhex(policy['raw_hex']), data)
                self.assertTrue(all(not field['editable'] for field in fields.values()))
        _, fields = decode((FIXTURES / 'navi23.bin').read_bytes())
        self.assertEqual(fields['smc_pptable/PerPartDroopVsetGfxDfll/0']['value'], 3000)
        self.assertEqual(fields['smc_pptable/PerPartDroopModelGfxDfll/4/c']['offset'], 0x622)
        self.assertIn('/v6.18/', fields['smc_pptable/PerPartDroopModelGfxDfll/4/c']['definition']['reference'])

    def test_fixture_identities(self) -> None:
        for record in json.loads((FIXTURES / 'provenance.json').read_text()):
            data = (FIXTURES / record['file']).read_bytes()
            self.assertEqual(len(data), record['size'])
            self.assertEqual(hashlib.sha256(data).hexdigest(), record['sha256'])

    def test_unknown_versions_and_sizes_do_not_decode_smu(self) -> None:
        for name, version_at in [('vega20', 474), ('navi23', 802), ('navi24-v6', 802)]:
            original = (FIXTURES / (name + '.bin')).read_bytes()
            for case in ('atom', 'wrapper', 'smu', 'size', 'offset'):
                data = bytearray(original)
                if case == 'atom':
                    data[2] = 99
                elif case == 'wrapper':
                    data[4] = 99
                elif case == 'smu':
                    data[version_at:version_at + 4] = (7).to_bytes(4, 'little')
                elif case == 'size':
                    data += b'\0'
                    data[:2] = len(data).to_bytes(2, 'little')
                else:
                    data[5:7] = (1).to_bytes(2, 'little')
                policy, fields = decode(data)
                with self.subTest(fixture=name, case=case):
                    self.assertTrue(policy['limitations'])
                    self.assertFalse(any(key.startswith('smc_pptable/') for key in fields))
                    self.assertEqual(policy['raw_hex'], data.hex())

    def test_nested_versions_are_independently_bounded(self) -> None:
        for name, revision_at, prefix in [('vega20', 34, 'power_saving_clock/'),
                                          ('vega20', 167, 'overdrive_table/'),
                                          ('navi24-v6', 46, 'power_saving_clock/'),
                                          ('navi24-v6', 182, 'overdrive_table/')]:
            data = bytearray((FIXTURES / (name + '.bin')).read_bytes())
            data[revision_at] = 99
            policy, fields = decode(data)
            with self.subTest(fixture=name, prefix=prefix):
                self.assertTrue(policy['limitations'])
                self.assertEqual([key for key in fields if key.startswith(prefix)], [prefix + 'revision'])
                self.assertIn('smc_pptable', policy['decoded_sections'])

    def test_float32_presentation_keeps_bits_and_is_json_safe(self) -> None:
        for name, member in [('vega20', 'smc_pptable/qAvfsGb/0/a'),
                              ('navi24-v6', 'smc_pptable/qAvfsGb/0/a')]:
            original = (FIXTURES / (name + '.bin')).read_bytes()
            _, fields = decode(original)
            offset = fields[member]['offset']
            for bits, expected in [(0x3fc00000, 1.5), (0x80000000, -0.0),
                                   (0x7fc00001, 'NaN'), (0x7f800000, '+Infinity'),
                                   (0xff800000, '-Infinity')]:
                data = bytearray(original)
                data[offset:offset + 4] = bits.to_bytes(4, 'little')
                policy, fields = decode(data)
                field = fields[member]
                with self.subTest(fixture=name, bits=hex(bits)):
                    self.assertEqual(field['value'], bits)
                    self.assertEqual(field['encoding'], 'float32')
                    self.assertEqual(field['decoded_value'], expected)
                    json.dumps(policy, allow_nan=False)
                    if bits == 0x80000000:
                        self.assertEqual(math.copysign(1, field['decoded_value']), -1)
        self.assertNotIn('encoding', fields['smc_pptable/FeaturesToRun/0'])

    def test_signed_storage_remains_signed_and_read_only(self) -> None:
        data = bytearray((FIXTURES / 'navi23.bin').read_bytes())
        member = next(field for field in modern_policy.LAYOUTS['navi22']['fields']
                      if field['name'] == 'smc_pptable/FuzzyFan_ErrorSetDelta')
        data[member['offset']:member['offset'] + 2] = (-123).to_bytes(2, 'little', signed=True)
        _, fields = decode(data)
        field = fields[member['name']]
        self.assertEqual(field['value'], -123)
        self.assertTrue(field['signed'])
        self.assertFalse(field['editable'])

    def test_native_float_storage_uses_the_same_lossless_presentation(self) -> None:
        layout = copy.deepcopy(modern_policy.LAYOUTS['vega20'])
        member = next(field for field in layout['fields'] if field['name'] == 'smc_pptable/qAvfsGb/0/a')
        member['type'] = 'float'
        data = bytearray((FIXTURES / 'vega20.bin').read_bytes())
        data[member['offset']:member['offset'] + 4] = bytes.fromhex('0100c07f')
        with patch.dict(modern_policy.LAYOUTS, vega20=layout):
            policy, fields = decode(data)
        field = fields[member['name']]
        self.assertEqual(field['value'], 0x7fc00001)
        self.assertEqual(field['decoded_value'], 'NaN')
        self.assertIn('raw 32-bit encoding', field['description'])
        json.dumps(policy, allow_nan=False)

    def test_feature_words_keep_unknown_bits_and_captured_labels(self) -> None:
        data = bytearray((FIXTURES / 'navi23.bin').read_bytes())
        data[806:810] = (0xffffffff).to_bytes(4, 'little')
        _, fields = decode(data)
        field = fields['smc_pptable/FeaturesToRun/0']
        self.assertEqual(field['value'], 0xffffffff)
        self.assertEqual(field['bit_names']['0'], 'DPM_PREFETCHER')

    def test_exported_metadata_cannot_mutate_the_pinned_registry(self) -> None:
        data = (FIXTURES / 'navi24-v6.bin').read_bytes()
        policy, fields = decode(data)
        fields['smc_pptable/FeaturesToRun/0']['bit_names']['0'] = 'tampered'
        policy['supported_smu_versions'].append(99)
        fresh_policy, fresh_fields = decode(data)
        self.assertEqual(fresh_fields['smc_pptable/FeaturesToRun/0']['bit_names']['0'], 'DPM_PREFETCHER')
        self.assertEqual(fresh_policy['supported_smu_versions'], [5, 6])

    def test_unchanged_historical_exports_and_current_tampering(self) -> None:
        for name in ('vega20', 'navi24-v6'):
            data = (FIXTURES / (name + '.bin')).read_bytes()
            policy, fields = decode(data)
            current = dict(source=dict(size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                                       image_base64=base64.b64encode(data).decode()),
                           powerplay=[policy], fields=list(fields.values()))
            historical = copy.deepcopy(current)
            historical['fields'] = []
            historical['powerplay'] = [dict(offset=0, size=len(data), format=data[2], revision=data[3],
                                            raw_hex=data.hex(), sections={}, decoded_sections=[],
                                            limitations=['Unsupported PowerPlay table revision; retained raw.'])]
            with patch.object(modern, 'export_document', side_effect=lambda _: copy.deepcopy(current)):
                self.assertEqual(modern.import_document(current), data)
                self.assertEqual(modern.import_document(historical), data)
                tampered = copy.deepcopy(current)
                tampered['fields'][-1]['value'] += 1
                with self.assertRaises(BiosError):
                    modern.import_document(tampered)
                tampered = copy.deepcopy(current)
                next(field for field in tampered['fields'] if 'decoded_value' in field)['decoded_value'] = 999
                with self.assertRaises(BiosError):
                    modern.import_document(tampered)
                tampered = copy.deepcopy(current)
                next(field for field in tampered['fields'] if 'bit_names' in field)['bit_names']['0'] = 'tampered'
                with self.assertRaises(BiosError):
                    modern.import_document(tampered)

    def test_captured_accesses_and_negative_controls(self) -> None:
        manifest = json.loads((ROOT / 'tools/gcn_oracle/mpt_field_manifest.json').read_text())
        self.assertTrue(check(manifest, list(modern_policy.LAYOUTS.values()))['covered'])
        layouts = copy.deepcopy(list(modern_policy.LAYOUTS.values()))
        navi24 = next(layout for layout in layouts if layout['family'] == 'navi24')
        navi24['fields'] = [field for field in navi24['fields'] if field['offset'] != 0x382]
        self.assertFalse(check(manifest, layouts)['covered'])
        layouts = copy.deepcopy(list(modern_policy.LAYOUTS.values()))
        navi10 = next(layout for layout in layouts if layout['family'] == 'navi10')
        next(field for field in navi10['fields'] if field['name'] == 'smc_pptable/FeaturesToRun/0')['bit_names'].pop('0')
        self.assertFalse(check(manifest, layouts)['covered'])
        layout = copy.deepcopy(modern_policy.LAYOUTS['navi10'])
        access = [dict(offset=0x1e6, size=4, encoding='integer')]
        self.assertEqual(compare(access, layout)[0]['status'], 'exact')
        layout['fields'] = [field for field in layout['fields'] if field['offset'] != 0x1e6]
        self.assertEqual(compare(access, layout)[0]['status'], 'missing')
        layout = copy.deepcopy(modern_policy.LAYOUTS['navi10'])
        next(field for field in layout['fields'] if field['offset'] == 0x1e6)['size'] = 2
        self.assertEqual(compare(access, layout)[0]['status'], 'missing')
        split = dict(fields=[dict(name='left', offset=0x1e6, size=2),
                             dict(name='right', offset=0x1e8, size=2)])
        self.assertEqual(compare(access, split)[0]['status'], 'split')
        split['fields'][1].update(offset=0x1e7, size=3)
        self.assertEqual(compare(access, split)[0]['status'], 'missing')
        split['fields'][1].update(offset=0x1e9, size=1)
        self.assertEqual(compare(access, split)[0]['status'], 'missing')
        access = [dict(offset=0x46e, size=4, encoding='float32')]
        layout = copy.deepcopy(modern_policy.LAYOUTS['vega20'])
        self.assertEqual(compare(access, layout)[0]['status'], 'exact')
        next(field for field in layout['fields'] if field['offset'] == 0x46e).pop('encoding')
        self.assertEqual(compare(access, layout)[0]['status'], 'missing')
