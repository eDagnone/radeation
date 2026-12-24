"""Public document behavior captured from the original runtime."""
import gzip
import importlib.util
import json
from pathlib import Path
import unittest
from radeation_cli.powerplay.legacy.table import ASICS

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('verify_differential', ROOT / 'tools/powerplay/verify_differential.py')
DIFFERENTIAL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DIFFERENTIAL)


class DifferentialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vectors = json.loads(gzip.decompress(DIFFERENTIAL.VECTORS.read_bytes()))

    def test_source_csharp_edit_vectors(self) -> None:
        for case in self.vectors['cases']:
            with self.subTest(source=case['source'], name=case['name']):
                raw = bytes.fromhex(self.vectors['sources'][case['source']])
                self.assertIsNone(DIFFERENTIAL.compare_case(raw, case))

    def test_source_csharp_documents(self) -> None:
        for source, expected in self.vectors['source_documents'].items():
            with self.subTest(source=source):
                raw = bytes.fromhex(self.vectors['sources'][source])
                self.assertIsNone(DIFFERENTIAL.compare_source(raw, expected))

    def test_vectors_cover_all_serializable_inputs_and_clock_families(self) -> None:
        sources = self.vectors['sources']
        self.assertEqual(sum(name.endswith('.input.bin') for name in sources), 33)
        for asic in ASICS:
            for layout in ('fixed', 'variable'):
                self.assertIn(f'synthetic-{asic}-{layout}', sources)
        for geometry in ('negative', 'positive', 'positive-infinity', 'negative-infinity', 'nan', 'fractional'):
            self.assertIn('synthetic-fan-' + geometry, sources)
        required = {'add_state', 'remove_state', 'add_clock', 'remove_clock', 'set_asic', 'set_thermal_controller',
                    'set_fan_enabled', 'add_thermal_state', 'add_dependency', 'add_clock_voltage_limit',
                    'add_cac_leakage', 'remove_records'}
        for source in sources:
            if source.endswith('.input.bin'):
                actions = {operation['action'] for case in self.vectors['cases'] if case['source'] == source
                           for operation in case['document']['operations']}
                with self.subTest(source=source):
                    self.assertTrue(required <= actions)

    def test_comparison_detects_binary_and_acceptance_regressions(self) -> None:
        source = next(name for name in self.vectors['sources'] if name.endswith('.input.bin'))
        raw = bytes.fromhex(self.vectors['sources'][source])
        case = next(dict(case) for case in self.vectors['cases'] if case['source'] == source and case['name'] == 'unchanged')
        expected = bytearray.fromhex(case['expected_hex'])
        expected[-1] ^= 1
        self.assertIsNotNone(DIFFERENTIAL.compare_case(raw, {**case, 'expected_hex': expected.hex()}))
        rejected = {key: value for key, value in case.items() if key != 'expected_hex'}
        rejected['expected_error'] = 'deliberately wrong rejection'
        self.assertIsNotNone(DIFFERENTIAL.compare_case(raw, rejected))
        case['document'] = {**case['document'], 'format': 'deliberately-invalid'}
        self.assertIsNotNone(DIFFERENTIAL.compare_case(raw, case))

    def test_comparison_detects_document_regressions(self) -> None:
        source = next(name for name in self.vectors['sources'] if name.endswith('.input.bin'))
        raw = bytes.fromhex(self.vectors['sources'][source])
        expected = json.loads(json.dumps(self.vectors['source_documents'][source]))
        expected['document']['parameters']['voltageDelay']['value'] ^= 1
        self.assertIsNotNone(DIFFERENTIAL.compare_source(raw, expected))
        self.assertIsNotNone(DIFFERENTIAL.compare_source(raw, {'expected_error': 'deliberately wrong rejection'}))
        self.assertIsNotNone(DIFFERENTIAL.compare_source(b'', expected))
