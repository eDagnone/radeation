import json
from pathlib import Path
import unittest

from radeation_cli.binary import BiosError, Image
from radeation_cli import table_status

ROOT = Path(__file__).resolve().parents[1]


class TableStatusTests(unittest.TestCase):
    def sample(self, filename: str = 'HD6970.ATI.2048.101124.rom') -> tuple[bytes, dict, list[dict]]:
        data = (ROOT / 'bios' / filename).read_bytes()
        schema = json.loads((ROOT / 'bios/json' / (filename + '.json')).read_text())
        fields = [field for field in schema['fields'] if field['setter'] == '0x1000fe50']
        return data, schema, fields

    def test_all_status_fields_match_original_captured_getters(self) -> None:
        for sample in sorted((ROOT / 'bios' / schema.name[:-5] for schema in (ROOT / 'bios/json').glob('*.rom.json'))):
            data, _, fields = self.sample(sample.name)
            self.assertIn(len(fields), (113, 115))
            invalid = {(entry['kind'], entry['index']) for entry in Image(data, strict=False).invalid_tables}
            for field in fields:
                kind, index, _ = table_status.location(data, field, strict=False)
                if (kind, index) in invalid:
                    self.assertEqual(field['original_display'], 'Enabled but empty')
                    self.assertEqual(table_status.read(data, field), 'Enabled')
                    continue
                with self.subTest(sample=sample.name, path=field['path']):
                    self.assertEqual(table_status.read(data, field), field['original_display'])

    def test_disable_removes_payload_and_preserves_original_input(self) -> None:
        data, schema, fields = self.sample()
        field = next(field for field in fields if field['name'] == 'GetDisplaySurfaceSize')
        table = Image(data).table('command', 1)
        output, length = table_status.apply(data, field, 'Disabled', schema['used_length'])
        self.assertEqual(table_status.read(output, field), 'Disabled')
        self.assertEqual(length, schema['used_length'] - table['size'])
        self.assertEqual(table_status.read(data, field), 'Enabled')
        self.assertEqual(table_status.apply(output, field, 'Disabled', length), (output, length))

    def test_shared_command_table_aliases_are_disabled_together(self) -> None:
        data, schema, fields = self.sample('HD3450.Asus.512.080905.rom')
        selected = next(field for field in fields if field['anchor'] == ['command_directory', 0, 4 + 27 * 2])
        output, _ = table_status.apply(data, selected, 'Disabled', schema['used_length'])
        for index in (27, 32, 69):
            field = next(field for field in fields if field['anchor'] == ['command_directory', 0, 4 + index * 2])
            self.assertEqual(table_status.read(output, field), 'Disabled')

    def test_absent_table_cannot_be_enabled_even_with_stale_payload(self) -> None:
        data, schema, fields = self.sample()
        field = next(field for field in fields if field['name'] == 'GetDisplaySurfaceSize')
        table = Image(data).table('command', 1)
        payload = data[table['offset']:table['offset'] + table['size']]
        output, length = table_status.apply(data, field, 'Disabled', schema['used_length'])
        for descriptor in (field, dict(field, enabled_payload_hex=payload.hex())):
            for label in ('Enabled', 'Enabled but empty'):
                with self.assertRaises(BiosError):
                    table_status.apply(output, descriptor, label, length)

    def test_native_out_of_directory_entry_is_readable_but_not_writable(self) -> None:
        data, schema, fields = self.sample()
        field = next(field for field in fields if field['name'] == 'GetVoltageInfo')
        self.assertEqual(table_status.read(data, field), field['original_display'])
        with self.assertRaises(BiosError):
            table_status.apply(data, field, 'Disabled', schema['used_length'])

    def test_invalid_status_and_anchor_rejected(self) -> None:
        data, schema, fields = self.sample()
        for value in (True, False, 1, 0, 'enabled', '0', None):
            with self.subTest(value=value), self.assertRaises(BiosError):
                table_status.apply(data, fields[0], value, schema['used_length'])
        with self.assertRaises(BiosError):
            table_status.read(data, {'anchor': ['data_directory', 0, 0xffff]})


if __name__ == '__main__':
    unittest.main()
