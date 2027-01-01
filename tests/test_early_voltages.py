"""Core and memory voltages of X1000 cards."""
from pathlib import Path
import unittest

from radeation_cli import rabit
from radeation_cli.atombios.voltages import CORE_TABLE
from radeation_cli.binary import BiosError, Image
from radeation_cli.rabit_integrity import normalize

BIOS = Path(__file__).resolve().parents[1] / 'bios'
X1800 = 'X1800GTO.MSI.256.051028.rom'
X1900 = 'X1900XT.Sapphire.512.060331.rom'
CARDS = sorted({path.name for pattern in ('*X1800*', '*X1900*', '*X1950XT*', '*X1950 XT*') for path in BIOS.glob(pattern)})


def export(name: str) -> tuple[bytes, dict, dict[str, dict]]:
    data = (BIOS / name).read_bytes()
    document = rabit.export_document(data)
    return data, document, {field['path']: field for field in document['fields']}


def export_data(data: bytes) -> dict[str, dict]:
    return {field['path']: field for field in rabit.export_document(data)['fields']}


def voltages(fields: dict[str, dict]) -> dict[str, dict]:
    return {path: field for path, field in fields.items()
            if path == 'boot.voltage_index' or path.startswith('memory.voltage.') or path.endswith('.voltage_index')}


def label(field: dict) -> str:
    return next(choice['label'] for choice in field['choices'] if choice['value'] == field['value'])


@unittest.skipUnless(CARDS, 'The reference BIOS files are optional')
class EarlyVoltageTests(unittest.TestCase):

    def test_stock_voltages(self) -> None:
        for name, core, memory in ((X1900, '1150 mV', '2100 mV'), ('X1950XTX.ATI.512.060726.rom', '1150 mV', '1800 mV'),
                                   ('X1800XT.Sapphire.512.051018.rom', '1250 mV', 'Step 0 (code 0x72)'),
                                   (X1800, '1050 mV', 'Step 0 (code 0x72)')):
            with self.subTest(name):
                fields = export(name)[2]
                self.assertEqual(label(fields['boot.voltage_index']), core)
                self.assertEqual(label(fields['memory.voltage.80.mvddc']), memory)

    def test_the_two_memory_rails_are_separate(self) -> None:
        fields = export('X1900XTX.Sapphire.512.051221.rom')[2]
        self.assertEqual([label(fields[f'memory.voltage.90.{rail}']) for rail in ('mvddc', 'mvddq')], ['2050 mV', '2100 mV'])

    def test_x1900_states(self) -> None:
        fields = export(X1900)[2]
        self.assertEqual([[fields[f'powerplay.{state}.{name}']['value'] for name in ('sclk', 'mclk', 'voltage_mv')]
                          for state in (0, 1)], [[50000, 60000, 1150], [62500, 72500, 1400]])

    def test_edits_change_only_their_bytes_and_the_checksums(self) -> None:
        for name in CARDS:
            with self.subTest(name):
                data, document, fields = export(name)
                edited = voltages(fields)
                self.assertLessEqual({'boot.voltage_index', 'memory.voltage.90.mvddc', 'memory.voltage.90.mvddq'}, edited.keys())
                for field in edited.values():
                    self.assertTrue(field['editable'])
                    field['value'] = field['allowed_values'][-2] if 'allowed_values' in field else field['maximum'] - 1
                output = rabit.import_document(document)
                offsets = {field['offset'] for field in edited.values()}
                self.assertEqual(len(offsets), len(edited))
                integrity = document['bios']['integrity']
                changed = {i for i, (a, b) in enumerate(zip(data, output)) if a != b}
                self.assertLessEqual(len(changed - offsets - set(range(integrity, integrity + 64))), 1)  # The ROM checksum
                self.assertEqual(sum(output) % 256, sum(data) % 256 if sum(data) % 256 else 0)
                reopened = voltages({field['path']: field for field in rabit.export_document(output)['fields']})
                self.assertEqual({path: field['value'] for path, field in reopened.items()},
                                 {path: field['value'] for path, field in edited.items()})

    def test_steps_that_need_a_sixth_pin_are_rejected(self) -> None:
        # Codes 0x20 to 0x27 lose their top bit in the LM64, which would raise the voltage.
        for path in ('boot.voltage_index', 'powerplay.1.voltage_index'):
            for value in (7, 29):
                _, document, fields = export(X1900)
                fields[path]['value'] = value
                with self.subTest(path, value=value), self.assertRaises(BiosError):
                    rabit.import_document(document)

    def changed(self, name: str, offset: int, value: bytes) -> dict:
        source = (BIOS / name).read_bytes()
        data = normalize(source[:offset] + value + source[offset + len(value):], source)
        document = rabit.export_document(data)
        self.assertEqual(rabit.import_document(document), data)
        return document

    def test_the_limit_does_not_depend_on_the_device_id(self) -> None:
        name = 'X1800XT.Sapphire.512.051018.rom'
        offset = int.from_bytes((BIOS / name).read_bytes()[0x18:0x1a], 'little') + 6
        for device in (0xffff, 0x71ff, 0x71c2):  # Unknown, X1950 and X1600
            document = self.changed(name, offset, device.to_bytes(2, 'little'))
            field = next(field for field in document['fields'] if field['path'] == 'powerplay.1.voltage_index')
            for value in (0, 7):
                field['value'] = value
                with self.subTest(hex(device), value=value), self.assertRaises(BiosError):
                    rabit.import_document(document)

    def test_a_stored_step_below_the_limit_can_be_corrected(self) -> None:
        offset = next(field['offset'] for field in export(X1900)[1]['fields'] if field['path'] == 'powerplay.1.voltage_index')
        document = self.changed(X1900, offset, b'\3')
        next(field for field in document['fields'] if field['path'] == 'powerplay.1.voltage_index')['value'] = 8
        self.assertEqual(rabit.import_document(document)[offset], 8)

    def test_a_wrong_number_of_steps_makes_the_states_read_only(self) -> None:
        data = (BIOS / X1900).read_bytes()
        table = next(item for item in Image(data).tables if (item['kind'], item['index']) == ('data', CORE_TABLE))
        fields = {field['path']: field for field in self.changed(X1900, table['offset'] + 8, b'\x1e')['fields']}
        self.assertFalse(fields['powerplay.1.voltage_index']['editable'])
        self.assertEqual(fields['boot.voltage_index']['allowed_values'], list(range(8, 29)))

    def test_cards_without_the_converters_have_no_voltages(self) -> None:
        # These BIOSes hold the same voltage tables.
        for name in ('ATI Radeon X1950 Pro__X1950PRO_sapphirepcie.VBI', 'ATI Radeon X1950 GT__sapphire_X1950GT.VBI',
                     'ATI Radeon X1600 PRO__X1600PRO.VBI', 'ATI Radeon X1300 LE__X1300asus.VBI'):
            with self.subTest(name):
                self.assertEqual(voltages(export(name)[2]), {})
            self.assertEqual('boot.voltage_pin' in export(name)[2], 'X1600' in name)

    def test_x1600_voltage_pin(self) -> None:
        cards = sorted(path.name for path in BIOS.glob('*X1600*') if 'Mobility' not in path.name and path.suffix.lower() in ('.rom', '.vbi', '.bin'))
        self.assertGreaterEqual(len(cards), 7)
        for name in cards:
            with self.subTest(name):
                data, document, fields = export(name)
                pin = fields['boot.voltage_pin']
                self.assertEqual(label(pin), 'High')
                pin['value'] ^= 0x80
                output = rabit.import_document(document)
                self.assertEqual(data[pin['offset']] ^ output[pin['offset']], 0x80)
                reopened = export_data(output)['boot.voltage_pin']
                self.assertEqual(label(reopened), 'Low')


if __name__ == '__main__':
    unittest.main()
