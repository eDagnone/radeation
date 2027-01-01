"""Write support of signed cards: narrow scope, exact bytes and rejected contradictions."""
import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest

from radeation_cli import engine, modern
from radeation_cli.__main__ import main
from radeation_cli.binary import BiosError
from radeation_qt.document import EditorDocument

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'bios/RX5700XT.Dicasver.8192.230213.rom'
STRAPS = 'roms/0/memory_timings/straps/'
PSP_VBIOS_SIZE = 0xe000


class ModernEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = SOURCE.read_bytes()
        cls.export = json.loads(json.dumps(engine.export_document(cls.data)))
        cls.fields = {f['path']: f for f in cls.export['fields']}
        cls.policy = next(p for p in cls.fields if p.endswith('/smc_pptable/Version')).rsplit('/', 1)[0] + '/'

    def edited(self, values: dict) -> dict:
        document = copy.deepcopy(self.export)
        for field in document['fields']:
            if field['path'] in values:
                field['value'] = values[field['path']]
        return document

    def write(self, values: dict) -> bytes:
        return engine.import_document(self.edited(values))

    def differences(self, output: bytes) -> set[int]:
        self.assertEqual(len(output), len(self.data))
        blocks = [i for i in range(0, len(output), 4096) if self.data[i:i + 4096] != output[i:i + 4096]]
        return {i for block in blocks for i in range(block, min(block + 4096, len(output)))
                if self.data[i] != output[i]}

    def test_every_writable_field_changes_only_its_own_bits_and_the_checksum(self) -> None:
        writable = [f for f in self.fields.values() if f['editable']]
        self.assertTrue(writable)
        images = self.export['roms'][0]['pci_images']
        for field in writable:
            with self.subTest(path=field['path']):
                output = modern.checksum(self.encode(field), images)
                span = set(range(field['offset'], field['offset'] + field['size']))
                self.assertLessEqual(self.differences(output), span | {0x21})
                self.assertLess(field['offset'] + field['size'], PSP_VBIOS_SIZE)
                self.assertEqual(sum(output[:PSP_VBIOS_SIZE]) & 255, 0)

    def encode(self, field: dict) -> bytes:
        start, end = field['offset'], field['offset'] + field['size']
        raw = self.data[start:end]
        encoded, _ = modern.encode_field(field, field['value'] ^ 1, raw)
        mask = ((1 << field['bits']) - 1) << field['low']
        self.assertEqual((int.from_bytes(raw, 'little') ^ int.from_bytes(encoded, 'little')) & ~mask, 0)
        return self.data[:start] + encoded + self.data[end:]

    def test_writable_scope_excludes_structure_masks_and_thermal_limits(self) -> None:
        for name in ('Version', 'FeaturesToRun/0', 'UlvVoltageOffsetGfx', 'ThotspotLimit',
                     'qAvfsGb/0/a', 'FreqTableGfx/2'):
            path = self.policy + name
            with self.subTest(name=name):
                self.assertFalse(self.fields[path]['editable'])
                with self.assertRaisesRegex(BiosError, 'read-only'):
                    self.write({path: self.fields[path]['value'] + 1})
        for path, field in self.fields.items():
            if path.startswith(STRAPS) and '/gddr6/' not in path or path.endswith('/TestMode'):
                self.assertFalse(field['editable'], path)

    def test_strap_copy_reproduces_the_source_strap_registers(self) -> None:
        source, target = f'{STRAPS}8/', f'{STRAPS}9/'
        output = self.write({target + path[len(source):]: f['value'] for path, f in self.fields.items()
                             if path.startswith(source) and f['editable']})
        records = engine.export_document(output)['roms'][0]['memory_timings'][0]['records']
        self.assertNotEqual(*(self.export['roms'][0]['memory_timings'][0]['records'][i]['raw_hex'][8:] for i in (8, 9)))
        self.assertEqual(records[9]['raw_hex'][8:], records[8]['raw_hex'][8:])
        self.assertEqual(records[9]['clock_range_10khz'], 180000)

    def test_contradictory_and_unencodable_policy_values_are_rejected(self) -> None:
        for values in ({'SocketPowerLimitAc/0': 0}, {'SocketPowerLimitAc/0': 65536}, {'SocketPowerLimitAc/0': -1},
                       {'SocketPowerLimitAc/0': '200'}, {'FanPwmMin': 101}, {'FanZeroRpmEnable': 2},
                       {'FreqTableGfx/0': 2200}, {'FreqTableUclk/2': 900}, {'FanStopTemp': 61},
                       {'FanMaximumRpm': 2000}, {'MaxVoltageGfx': 6201}, {'MaxVoltageGfx': 2999},
                       {'MemMvddVoltage/3': 0}):
            with self.subTest(values=values), self.assertRaises(BiosError):
                self.write({self.policy + name: value for name, value in values.items()})

    def test_nested_copies_and_metadata_cannot_carry_edits(self) -> None:
        path = self.policy + 'SocketPowerLimitAc/0'
        for change in ('nested', 'conflict', 'metadata', 'unlock', 'missing'):
            document = self.edited({path: 200} if change == 'conflict' else {})
            nested = document['powerplay'][0]['sections']['smc_pptable.SocketPowerLimitAc']['records'][0]['fields']['value']
            self.assertEqual(nested['path'], path)
            field = next(f for f in document['fields'] if f['path'] == path)
            if change in ('nested', 'conflict'):
                nested['value'] = 210
            elif change == 'metadata':
                field['offset'] += 2
            elif change == 'unlock':
                next(f for f in document['fields'] if not f['editable'])['editable'] = True
            else:
                document['fields'].remove(field)
            with self.subTest(change=change), self.assertRaises(BiosError):
                engine.import_document(document)

    def test_other_devices_and_driver_supplied_tables_stay_locked(self) -> None:
        pcir = next(f['offset'] for f in self.fields.values() if f['path'] == 'roms/0/PCI/device_id')
        table = self.fields['roms/0/FirmwareInfo/pplib_pptable_id']['offset']
        for at, straps in ((pcir, False), (table, True)):
            data = bytearray(self.data)
            data[at] ^= 1
            writable = [f['path'] for f in engine.export_document(bytes(data))['fields'] if f['editable']]
            with self.subTest(offset=at):
                self.assertEqual(any(p.startswith(STRAPS) for p in writable), straps)
                self.assertFalse(any(p.startswith('powerplay/') for p in writable))

    def test_voltages_change_only_their_bytes_in_the_table_for_the_driver(self) -> None:
        for name, suffix, stock, count in (('RX5700XT.Dicasver.8192.230213.rom', 'MaxVoltageGfx', 4800, 12),
                                           ('RX6700XT.Biostar.12288.210125.rom', 'MaxVoltageGfx', 4800, 12),
                                           ('RXVega64.AMD.8192.170320.rom', 'VddcLookupTable/entries/7/usVdd', 1200, 10)):
            data = (ROOT / 'bios' / name).read_bytes()
            document = engine.export_document(data)
            voltages = [f for f in document['fields'] if f['editable'] and f.get('unit') in ('mV', '0.25 mV')
                        and 'overdrive_table' not in f['path']]
            field = next(f for f in voltages if f['path'].endswith(suffix))
            self.assertEqual((field['value'], len(voltages)), (stock, count), name)
            field['value'] -= 100
            output = engine.import_document(document)
            expected = bytearray(data)
            expected[field['offset']:field['offset'] + 2] = (stock - 100).to_bytes(2, 'little')
            expected[0x21] = output[0x21]
            self.assertEqual(output, bytes(expected), name)
            with tempfile.TemporaryDirectory() as folder:
                tables = []
                for rom in (data, output):
                    path, table = Path(folder) / 'card.rom', Path(folder) / 'pp_table.bin'
                    path.write_bytes(rom)
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertFalse(main(['extract-table', str(path), 'data', '15', str(table), '--force']))
                    tables.append(table.read_bytes())
            self.assertEqual(int.from_bytes(tables[1][:2], 'little'), len(tables[1]))
            self.assertIn(len([i for i, (a, b) in enumerate(zip(*tables)) if a != b]), (1, 2), name)

    def test_editor_saves_reopens_and_undoes_edits(self) -> None:
        document = EditorDocument.load(SOURCE)
        power = next(b for b in document.bindings if b.entry['path'] == self.policy + 'SocketPowerLimitAc/0')
        timing = next(b for b in document.bindings if b.entry['path'].startswith(f'{STRAPS}9/')
                      and b.name == 'tRFC')
        values = {power.key: 200, timing.key: timing.value - 1}
        document.set_values(values)
        self.assertEqual([b.key for b, *_ in document.changes() if b.editable], list(values)[::-1])
        with tempfile.TemporaryDirectory() as folder:
            project, rom = Path(folder) / 'edit.json', Path(folder) / 'edit.rom'
            document.save(project)
            document.save(rom, rom=True)
            expected = self.write({power.entry['path']: 200, timing.entry['path']: values[timing.key]})
            self.assertEqual(rom.read_bytes(), expected)
            reopened = EditorDocument.load(project)
            self.assertEqual(reopened.original_rom, self.data)
            self.assertEqual({k: reopened.by_key[k].value for k in values}, values)
            self.assertEqual(engine.import_document(reopened.data), expected)
        document.undo()
        self.assertEqual(engine.import_document(document.data), self.data)


if __name__ == '__main__':
    unittest.main()
