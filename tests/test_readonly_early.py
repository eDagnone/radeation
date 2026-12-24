import copy
from pathlib import Path
import unittest

from radeation_cli import engine, rabit
from radeation_cli.binary import BiosError
from radeation_qt.document import EditorDocument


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

    def test_derived_and_activation_fields_keep_explained_locks(self) -> None:
        for path in ('firmware.asic_max_engine_clock', 'powerplay.0.voltage_mv'):
            entry = field(self.original, path)
            self.assertFalse(entry['editable'])
            self.assertTrue(entry['reason'])
            document = copy.deepcopy(self.original)
            field(document, path)['value'] += 1
            with self.assertRaisesRegex(BiosError, 'read-only'):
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

    def test_qt_bindings_follow_backend_permissions(self) -> None:
        editor = EditorDocument(self.original)
        bindings = {binding.entry.get('path'): binding for binding in editor.bindings}
        for path in ('firmware.max_engine_clock', 'firmware.max_memory_clock',
                     'powerplay.0.minimum_temperature', 'powerplay.0.maximum_temperature',
                     'powerplay.0.pcie_lanes'):
            self.assertTrue(bindings[path].editable)
        self.assertFalse(bindings['firmware.asic_max_engine_clock'].editable)
        self.assertFalse(bindings['powerplay.0.voltage_mv'].editable)

    def previous_export(self):
        document = copy.deepcopy(self.original)
        for entry in document['fields']:
            path = entry['path']
            if path in ('firmware.max_engine_clock', 'firmware.max_memory_clock'):
                entry['editable'] = False
            if path == 'firmware.asic_max_engine_clock':
                entry.pop('reason')
            if path.startswith('powerplay.'):
                name = path.rsplit('.', 1)[1]
                if name in ('misc', 'voltage_mv', 'minimum_temperature',
                            'maximum_temperature', 'pcie_lanes'):
                    entry['editable'] = False
                    entry.pop('reason', None)
                    entry.pop('allowed_values', None)
        return document

    def test_previous_access_metadata_supports_noop_and_value_edits(self) -> None:
        document = self.previous_export()
        self.assertEqual(rabit.import_document(document), self.source)
        changes = {'firmware.max_engine_clock': 70001,
                   'powerplay.0.minimum_temperature': 25,
                   'powerplay.0.maximum_temperature': 110,
                   'powerplay.0.pcie_lanes': 8}
        for path, value in changes.items():
            field(document, path)['value'] = value
        reopened = rabit.export_document(rabit.import_document(document))
        for path, value in changes.items():
            self.assertEqual(field(reopened, path)['value'], value)

    def test_previous_metadata_does_not_authorize_tampering_or_locked_edits(self) -> None:
        for key, value in (('offset', 1000), ('size', 2), ('kind', 'bytes'),
                           ('editable', 'true'), ('editable', 0), ('reason', 'invented')):
            document = self.previous_export()
            field(document, 'powerplay.0.minimum_temperature')[key] = value
            with self.subTest(key=key), self.assertRaises(BiosError):
                rabit.import_document(document)
        for path in ('firmware.asic_max_engine_clock', 'powerplay.0.voltage_mv',
                     'powerplay.0.misc'):
            document = self.previous_export()
            field(document, path)['value'] += 1
            with self.subTest(path=path), self.assertRaisesRegex(BiosError, 'read-only'):
                rabit.import_document(document)


if __name__ == '__main__':
    unittest.main()
