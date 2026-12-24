"""Real extracted policies, version boundaries, and captured MPT coverage."""
import json
import math
from pathlib import Path
import unittest

from radeation_cli.gcn_fields import Fields
from radeation_cli.powerplay import modern_policy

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
