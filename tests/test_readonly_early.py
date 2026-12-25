import copy
from pathlib import Path
import unittest

from radeation_cli import engine, rabit
from radeation_cli.binary import BiosError


SAMPLE = Path(__file__).resolve().parents[1] / 'bios/X1800XT.PowerColor.256.051123.rom'


def field(document: dict, path: str) -> dict:
    return next(item for item in document['fields'] if item['path'] == path)


class EarlyReadonlyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = SAMPLE.read_bytes()
        self.original = rabit.export_document(self.source)

    def test_stored_settings_roundtrip_without_changing_other_payload(self) -> None:
        edits = {
            'firmware.max_engine_clock': 70001,
            'firmware.max_memory_clock': 81001,
            'powerplay.0.minimum_temperature': 25,
            'powerplay.0.maximum_temperature': 110,
            'powerplay.0.pcie_lanes': 8,
        }
        document = copy.deepcopy(self.original)
        integrity = document['bios']['integrity']
        allowed = {0x21} | set(range(integrity, integrity + 28))
        for path, value in edits.items():
            entry = field(document, path)
            self.assertTrue(entry['editable'])
            entry['value'] = value
            allowed.update(range(entry['offset'], entry['offset'] + entry['size']))
        output = rabit.import_document(document)
        reopened = engine.export_document(output)
        for path, value in edits.items():
            self.assertEqual(field(reopened, path)['value'], value)
        changed = {i for i, (old, new) in enumerate(zip(self.source, output)) if old != new}
        self.assertLessEqual(changed, allowed)
        self.assertEqual(len(output), len(self.source))
        self.assertEqual(sum(output[:document['bios']['pci_images'][0]['size']]) & 255, 0)
        self.assertEqual(rabit.import_document(reopened), output)

    def test_invalid_values_are_rejected(self) -> None:
        for path, values in (
            ('firmware.max_engine_clock', (-1, 2**32, True, 1.5)),
            ('firmware.max_memory_clock', (-1, 2**32, True, 1.5)),
            ('powerplay.0.minimum_temperature', (-1, 256, True, 1.5)),
            ('powerplay.0.maximum_temperature', (0, -1, 256, True, 1.5)),
            ('powerplay.0.pcie_lanes', (0, 3, 17, 256, True, 1.5)),
        ):
            for value in values:
                with self.subTest(path=path, value=value):
                    document = copy.deepcopy(self.original)
                    field(document, path)['value'] = value
                    with self.assertRaises(BiosError):
                        rabit.import_document(document)

    def test_inactive_state_temperature_remains_locked(self) -> None:
        source = bytearray(self.source)
        offset = field(self.original, 'powerplay.0.maximum_temperature')['offset']
        source[offset] = 0
        document = rabit.export_document(bytes(source))
        entry = field(document, 'powerplay.0.maximum_temperature')
        self.assertEqual(entry['value'], 0)
        self.assertFalse(entry['editable'])
        self.assertIn('activation', entry['reason'])
        entry['value'] = 110
        with self.assertRaisesRegex(BiosError, 'read-only'):
            rabit.import_document(document)


if __name__ == '__main__':
    unittest.main()
