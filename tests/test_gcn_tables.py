"""Real-ROM table boundaries and revision-specific scalar locations."""
import copy
import os
from pathlib import Path
import unittest

from radeation_cli.binary import BiosError, Image
from radeation_cli.gcn_fields import Fields
from radeation_cli.gcn_tables import parse, validate_edits
from radeation_cli import gcn

ROOT = Path(os.environ.get('RADEATION_TEST_ROOT', Path(__file__).resolve().parents[1]))
ROM = ROOT / 'bios/RX580.Asus.8192.170328.rom'


def fields_for(data) -> dict:
    fields = Fields(data)
    parse(Image(data), fields)
    return {field['path']: field for field in fields.items}


class TableTests(unittest.TestCase):

    def test_polaris_firmware_and_lcd_are_current_revisions(self) -> None:
        fields = fields_for(ROM.read_bytes())
        self.assertEqual(fields['firmware/DefaultEngineClock']['value'], 30000)
        self.assertEqual(fields['firmware/BootUpVDDCVoltage']['value'], 900)
        self.assertEqual(fields['firmware/BootUpVDDCIVoltage']['value'], 850)
        self.assertEqual(fields['firmware/BootUpMVDDCVoltage']['value'], 1550)
        self.assertEqual(fields['display/lcd/BacklightPWM']['value'], 200)
        self.assertEqual(fields['display/lcd/PowerSequenceDEtoVARY_BL_in4Ms']['value'], 90)
        self.assertEqual(fields['board/strings/0']['value'], '115-D009PI2-101')
        self.assertEqual(fields['board/strings/0']['padding'], 'spaces')

    def test_voltage_count_cannot_escape_object(self) -> None:
        raw = bytearray(ROM.read_bytes())
        fields = fields_for(raw)
        field = fields['voltage/objects/2/gpio_entry_num']
        raw[field['offset']] += 1
        with self.assertRaisesRegex(BiosError, 'LUT count'):
            fields_for(raw)

    def test_voltage_object_cannot_escape_table(self) -> None:
        raw = bytearray(ROM.read_bytes())
        fields = fields_for(raw)
        offset = fields['voltage/objects/0/object_size']['offset']
        raw[offset:offset + 2] = (65535).to_bytes(2, 'little')
        with self.assertRaisesRegex(BiosError, 'containing table'):
            fields_for(raw)

    def test_display_record_cannot_stall(self) -> None:
        raw = bytearray(ROM.read_bytes())
        fields = fields_for(raw)
        offset = fields['display/connectors/0/records/0/record_size']['offset']
        raw[offset] = 0
        with self.assertRaisesRegex(BiosError, 'record size'):
            fields_for(raw)

    def test_short_tag_record_does_not_decode_next_record_as_tag(self) -> None:
        raw = (ROOT / 'bios/HD7770.Asus.2048.130410.rom').read_bytes()
        fields = fields_for(raw)
        prefix = 'display/connectors/4/records/'
        self.assertNotIn(prefix + '0/tags/0/ACPIDeviceEnum', fields)
        self.assertEqual(fields[prefix + '1/MaxPixClk']['value'], 27000)
        self.assertEqual(fields[prefix + '1/FlowCntlGpioId']['value'], 9)

    def test_i2c_assignment_alias_edit_cannot_leave_display_reference_dangling(self) -> None:
        document = gcn.export_document(ROM.read_bytes())
        fields = {f['path']: f for f in document['fields']}
        self.assertEqual(fields['display/connectors/2/records/1/i2c_id']['value'], 0x90)
        fields['board/tables/10/assignments/0/i2c_id/hw_engine_id']['value'] = 7
        with self.assertRaisesRegex(BiosError, 'Dangling I2C reference'):
            gcn.import_document(document)

    def test_coordinated_i2c_rename_and_references_roundtrip(self) -> None:
        document = gcn.export_document(ROM.read_bytes())
        fields = {f['path']: f for f in document['fields']}
        fields['board/tables/10/assignments/0/i2c_id/hw_engine_id']['value'] = 7
        fields['display/connectors/2/records/1/i2c_id/hw_engine_id']['value'] = 7
        output = gcn.import_document(document)
        actual = fields_for(output)
        self.assertEqual(actual['board/tables/10/assignments/0/i2c_id']['value'], 0xf0)
        self.assertEqual(actual['display/connectors/2/records/1/i2c_id']['value'], 0xf0)

    def test_i2c_assignment_ids_cannot_become_duplicates(self) -> None:
        document = gcn.export_document(ROM.read_bytes())
        fields = {f['path']: f for f in document['fields']}
        fields['board/tables/10/assignments/0/i2c_id/i2c_line_mux']['value'] = 1
        with self.assertRaisesRegex(BiosError, 'Duplicate I2C assignment'):
            gcn.import_document(document)

    def test_invalid_display_gpio_reference_fails_and_existing_target_passes(self) -> None:
        document = gcn.export_document(ROM.read_bytes())
        field = next(f for f in document['fields']
                     if f['path'] == 'display/connectors/0/records/2/pin_id')
        field['value'] = 254
        with self.assertRaisesRegex(BiosError, 'Dangling GPIO reference'):
            gcn.import_document(document)
        field['value'] = 2
        output = gcn.import_document(document)
        self.assertEqual(fields_for(output)[field['path']]['value'], 2)

    def test_unchanged_original_invalid_references_are_preserved(self) -> None:
        raw = bytearray(ROM.read_bytes())
        original = fields_for(raw)
        pin = original['display/connectors/0/records/2/pin_id']
        raw[pin['offset']] = 254
        document = gcn.export_document(bytes(raw))
        field = next(f for f in document['fields'] if f['path'] == 'firmware/DefaultEngineClock')
        field['value'] += 1
        output = gcn.import_document(document)
        self.assertEqual(output[pin['offset']], 254)
        before = list(fields_for(raw).values())
        after = copy.deepcopy(before)
        next(f for f in after if f['path'] == pin['path'])['value'] = 253
        with self.assertRaisesRegex(BiosError, 'Dangling GPIO reference'):
            validate_edits(before, after)


if __name__ == '__main__':
    unittest.main()
