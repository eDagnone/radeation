import json
from pathlib import Path
import unittest
from radeation_cli.powerplay.legacy.table import Table

REF = Path(__file__).parent / 'reference'


class TableTests(unittest.TestCase):
    def test_reference_json_and_canonical_bytes(self) -> None:
        paths = list(REF.glob('*.input.bin'))
        self.assertGreaterEqual(len(paths), 33)
        for path in paths:
            name = path.name.removesuffix('.input.bin')
            expected_binary = REF / (name + '.bin')
            if not expected_binary.exists():
                continue
            with self.subTest(source=name):
                table = Table.parse(path.read_bytes())
                expected = json.loads((REF / (name + '.json')).read_text())
                self.assertEqual(table.describe(), expected)
                self.assertEqual(table.encode(), expected_binary.read_bytes())
                self.assertEqual(Table.parse(table.encode()).encode(), table.encode())
