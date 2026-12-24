"""Public document behavior captured from the original runtime."""
import gzip
import importlib.util
import json
from pathlib import Path
import unittest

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
