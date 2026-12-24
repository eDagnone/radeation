"""Native RaBiT memory controls and simultaneous register edits."""
import copy
import hashlib
from pathlib import Path
import unittest

from radeation_cli import rabit
from radeation_cli.binary import BiosError

ROOT = Path(__file__).resolve().parents[1]
X550 = 'X550.RV370.256.050809.rom'


def field(document: dict, path: str) -> dict:
    return next(item for item in document['fields'] if item['path'] == path)


class RabitMemoryTests(unittest.TestCase):
    def test_all_timings_are_numeric_encodings_with_storage_bounds(self) -> None:
        for filename in (X550, 'R9700.R300.021024.rom', 'X1800XT.PowerColor.256.051123.rom'):
            document = rabit.export_document((ROOT / 'bios' / filename).read_bytes())
            timings = [item for item in document['fields']
                       if item['path'].startswith(('memory.timings.', 'memory.profiles.'))]
            for item in timings:
                with self.subTest(filename=filename, path=item['path']):
                    self.assertNotIn('choices', item)
                    if not item['editable']:
                        continue
                    maximum = (1 << item['bits']) - 1
                    for value in (0, maximum):
                        candidate = copy.deepcopy(document)
                        field(candidate, item['path'])['value'] = value
                        reopened = rabit.export_document(rabit.import_document(candidate))
                        self.assertEqual(field(reopened, item['path'])['value'], value)
                    for value in (-1, maximum + 1, 0.5, True, '1'):
                        candidate = copy.deepcopy(document)
                        field(candidate, item['path'])['value'] = value
                        with self.assertRaises(BiosError):
                            rabit.import_document(candidate)
            if not filename.startswith('X1800'):
                twl = field(document, 'memory.timings.twl')
                self.assertEqual(twl['bits'], 4)
                self.assertIn('time_seconds = (value / 2) / MCLK_Hz', twl['description'])

    def test_time_descriptions_follow_hardware_family_not_native_class(self) -> None:
        data = bytearray((ROOT / 'bios' / 'R9700.R300.021024.rom').read_bytes())
        pcir = int.from_bytes(data[0x18:0x1a], 'little')
        for device_id, trcd, tras in ((0x4e44, 1, 4), (0x4e50, 3, 6), (0x5b60, 3, 6)):
            with self.subTest(device_id=hex(device_id)):
                data[pcir + 6:pcir + 8] = device_id.to_bytes(2, 'little')
                document = rabit.export_document(bytes(data))
                for key, bias in (('trcdr', trcd), ('trp', trcd), ('tras', tras)):
                    description = field(document, 'memory.timings.' + key)['description']
                    self.assertIn(f'time_seconds = (value + {bias}) / MCLK_Hz', description)
                self.assertIn('Value 0 is reserved', field(document, 'memory.timings.tcl')['description'])
                self.assertIn('Bias is 0 or 1; unknown', field(document, 'memory.timings.twr')['description'])
                self.assertIn('Conversion unverified', field(document, 'memory.timings.trfc')['description'])
                self.assertIn('(CL + 1 + value / 2)', field(document, 'memory.timings.trbs')['description'])

    def test_every_editable_timing_describes_conversion_to_seconds(self) -> None:
        for filename in (X550, 'R9700.R300.021024.rom', 'X1800XT.PowerColor.256.051123.rom'):
            document = rabit.export_document((ROOT / 'bios' / filename).read_bytes())
            for item in document['fields']:
                if item['editable'] and item['path'].startswith(('memory.timings.', 'memory.profiles.')):
                    with self.subTest(filename=filename, path=item['path']):
                        self.assertIn('time_seconds = ', item['description'])
                        self.assertIn('MCLK_Hz', item['description'])

    def test_clusters_reopen_all_timing_and_feature_values_on_every_fixture(self) -> None:
        from radeation_cli.rabit_features import TV_SUPPORT_KEYS
        for filename in (X550, 'R9700.R300.021024.rom', 'X1800XT.PowerColor.256.051123.rom'):
            document = rabit.export_document((ROOT / 'bios' / filename).read_bytes())
            original = {item['path']: item['value'] for item in document['fields']}
            edits = {}
            for item in document['fields']:
                path = item['path']
                if item['editable'] and path.startswith(('memory.timings.', 'memory.profiles.')):
                    edits[path] = (item['value'] + 1) % (1 << item['bits'])
            edits.update({'memory.size_mb': 128, 'features.tv_enabled': 0,
                          'features.dvi_enabled': 0})
            if filename.startswith('X1800'):
                edits.update({'features.vivo_enabled': 0, 'features.fan.1.temperature': 56,
                              'features.fan.1.duty': 50})
            else:
                edits.update({'tv.standard': 5, **{f'tv.supported.{key}': 1 for key in TV_SUPPORT_KEYS}})
            for path, value in edits.items():
                field(document, path)['value'] = value
            refreshed = rabit.export_document(rabit.import_document(document))
            for item in refreshed['fields']:
                with self.subTest(filename=filename, path=item['path']):
                    self.assertEqual(item['value'], edits.get(item['path'], original[item['path']]))

    def test_combios_memory_controls_and_lossless_roundtrip(self) -> None:
        for name, size, bus in ((X550, 256, 128), ('R9700.R300.021024.rom', 128, 256)):
            source = (ROOT / 'bios' / name).read_bytes()
            document = rabit.export_document(source)
            timings = [f for f in document['fields'] if f['path'].startswith('memory.timings.')]
            self.assertEqual(len(timings), 12)
            self.assertEqual(field(document, 'memory.size_mb')['value'], size)
            self.assertEqual(field(document, 'memory.bus_width')['value'], bus)
            self.assertFalse(field(document, 'memory.type')['editable'])
            self.assertFalse(field(document, 'memory.bus_width')['editable'])
            self.assertEqual(rabit.import_document(document), source)

    def test_every_x550_timing_matches_an_independent_native_save(self) -> None:
        examples = (
            ('twl', '4203f3429312ef6828bc608a3a484fa7d0de7a06c98c3b1e28944b349177b0d3'),
            ('tcl', '22106f34c85786f14f9b411e2ffd27fc6193c875ae076f63e4f0246b41a04539'),
            ('trcdr', '56b898897b6b7acad21affb3e9798e9611ef51640355f839d59761dcbf6ecd04'),
            ('trcdw', '01f4d9fea277d19d5b04db5c6d695c85ef9a621a36d6d3d45293e33d81b3d910'),
            ('trp', '87ed54eda3ce0001c7a1a7800f92e90318423be4668ea4c953dd6fcb1099f014'),
            ('tras', '1e8eb69ff16b33651e9a32c83907f33d30aef970d4adf883ccf5ede9cfb616c0'),
            ('trrd', 'b26045cfed81db0ab76a35871e65f99c0629c23046c20a3005c25a8f0f2e22db'),
            ('tr2w', 'e0ccc9aa459fae5f18653eade0e471e457f635c868eb46bc25867a57fd3e3c88'),
            ('twr', '55eaaf41499c218af36d4a80528c923d2d2a676061a2d6b94b8216dcba72d976'),
            ('trr', 'b0588514dfc5a4786d8f0a8356f94e1987711bda871d4be617b6a820eae3f697'),
            ('trfc', '09ecdce54591922bec57626200b5f56c85eb972670faa3c16d76ec5d9e724f15'),
            ('trbs', 'b3a3af42888970e95d0c9ec2708283f95bd25e4f06101012020cef0fb7615535'))
        original = rabit.export_document((ROOT / 'bios' / X550).read_bytes())
        for name, expected in examples:
            with self.subTest(timing=name):
                document = copy.deepcopy(original)
                item = field(document, 'memory.timings.' + name)
                item['value'] += 1
                output = rabit.import_document(document, save_mode='rabit')
                self.assertEqual(hashlib.sha256(output).hexdigest(), expected)

    def test_simultaneous_fields_in_one_register_are_all_preserved(self) -> None:
        document = rabit.export_document((ROOT / 'bios' / X550).read_bytes())
        edits = {'memory.timings.trcdr': 2, 'memory.timings.trcdw': 2,
                 'memory.timings.trp': 2, 'memory.timings.tras': 7,
                 'memory.timings.trrd': 4, 'memory.timings.tr2w': 3,
                 'memory.timings.twr': 3, 'memory.timings.tcl': 4,
                 'memory.timings.twl': 3}
        for path, value in edits.items():
            field(document, path)['value'] = value
        refreshed = rabit.export_document(rabit.import_document(document))
        for path, value in edits.items():
            self.assertEqual(field(refreshed, path)['value'], value, path)
        cas = field(refreshed, 'memory.timings.tcl')
        output = rabit.source_bytes(refreshed)
        self.assertEqual((int.from_bytes(output[cas['offset']:cas['offset'] + 4], 'little') >> 4) & 7, 4)

    def test_size_updates_dram_entry_and_config_alias(self) -> None:
        document = rabit.export_document((ROOT / 'bios' / X550).read_bytes())
        field(document, 'memory.size_mb')['value'] = 128
        output = rabit.import_document(document, save_mode='rabit')
        self.assertEqual(int.from_bytes(output[0x21e:0x220], 'little'), 128)
        self.assertEqual(output[0x6d4], 64)
        self.assertEqual(field(rabit.export_document(output), 'memory.size_mb')['value'], 128)
        for invalid in (0, 33, 129, 1024, True, 128.0):
            candidate = copy.deepcopy(document)
            field(candidate, 'memory.size_mb')['value'] = invalid
            with self.subTest(value=invalid), self.assertRaises(BiosError):
                rabit.import_document(candidate)

    def test_memory_script_pointer_and_operand_are_bounded(self) -> None:
        source = (ROOT / 'bios' / X550).read_bytes()
        header = int.from_bytes(source[0x48:0x4a], 'little')
        for start, opcode in ((0xffff, None), (len(source) - 2, 1)):
            data = bytearray(source)
            data[header + 0x4e:header + 0x50] = start.to_bytes(2, 'little')
            if opcode is not None:
                data[start:start + 2] = opcode.to_bytes(2, 'little')
            with self.subTest(start=start), self.assertRaises(BiosError):
                rabit.export_document(bytes(data))

    def test_atom_profiles_and_native_timing_edits(self) -> None:
        source = (ROOT / 'bios/X1800XT.PowerColor.256.051123.rom').read_bytes()
        original = rabit.export_document(source)
        self.assertEqual(sum(f['path'].startswith('memory.profiles.') for f in original['fields']), 28)
        self.assertEqual(field(original, 'memory.size_mb')['value'], 256)
        self.assertEqual(field(original, 'memory.bus_width')['value'], 256)
        refresh = field(original, 'memory.timings.trr')
        self.assertEqual(refresh['value'], 70)
        self.assertFalse(refresh['editable'])
        self.assertEqual(rabit.import_document(original), source)
        examples = (
            ('tcl', 'cbdebf09e8618062f94b9e73d01ee2d64acb4bb366567ccc2c54ed6815e053dd'),
            ('trcdr', 'a651c86b97a718610402c52a044c8a2de04bb7f95f287b59f4b5a9535d3dc307'),
            ('trcdw', '0017f26221e618f6fadffde9cc485a841f9eb8086339b458d2ca86565e760dd2'),
            ('trp', 'b5f14b78bff3ea7a27123e09145fe29235858fb7d458cb7ed228a78d93ce719a'),
            ('trrd', '024c4a2babe7df1a28497471732c86f89dd8b41789bc0a5b6e2cddb616cfa204'),
            ('tr2w', '704c803372593e53a13dfc0d206652bf4c4cbbc5fc544ca0a0d9231d911eb56f'),
            ('trfc', '29bc49429a2b3df86dc44cee31fb6153b3051dd8d18de410c7f849a7c8a53bb7'),
        )
        for key, expected in examples:
            with self.subTest(key=key):
                document = copy.deepcopy(original)
                field(document, 'memory.profiles.2.timings.' + key)['value'] += 1
                output = rabit.import_document(document, save_mode='rabit')
                self.assertEqual(hashlib.sha256(output).hexdigest(), expected)

    def test_every_r9700_timing_matches_native_including_indirect_alias(self) -> None:
        original = rabit.export_document((ROOT / 'bios/R9700.R300.021024.rom').read_bytes())
        examples = (
            ('twl', '9fb8a5e89c7d4c2bd0bfb7aa4cd5a03250459e0aa0d74919b2cc3245bc5a7ccf'),
            ('tcl', '855883a20ec8cb36b4d77fb55cd44d137758a14958e6cd673dc0408f73d22306'),
            ('trcdr', 'e5962179653ad24430c323d13da846dbd8d260e2fc36fb2b7957abd006fb6bdc'),
            ('trcdw', '91e6050f6af67e0a416a8b1661091181a928921e5191b83ef8315f41cc7fc45a'),
            ('trp', '3175b1dcbb73bc6cb5d484481c761f83eda7959d6d9b75b335f2e61b98a08299'),
            ('tras', 'fd6ab77a3f30c0aee55403ed332bbea4f5591ac57e8fbfcc368ebe7f423c7eb1'),
            ('trrd', '904e534dc751b549e74c8cc027cb0e58e0940e677075fc588025f0ad55f0fc80'),
            ('tr2w', 'cb75df241a24f55fe7c6b48f07f0b02f80fd80dbb90c5ab7dade479c161653c6'),
            ('twr', 'c956d90844ba9a96bd41b38f55dae6e1abf6418a41cafa4d1b1e27403f108365'),
            ('trr', '9b8bbf2094b17eea40d45036da13e7d2d5aabd9f11cb9cc442374ac0458ab27a'),
            ('trfc', '1909175218e7bec70916fef6de6aa2511e4935a7725264648e39796fbe9d683d'),
            ('trbs', '2dee1031c95d9c9b314e4f299dfdf55408b49f1e492fa35381816add4faf0338'),
        )
        for key, expected in examples:
            with self.subTest(key=key):
                document = copy.deepcopy(original)
                field(document, 'memory.timings.' + key)['value'] += 1
                output = rabit.import_document(document, save_mode='rabit')
                self.assertEqual(hashlib.sha256(output).hexdigest(), expected)

    def test_unknown_atom_profile_instructions_are_not_editable_timings(self) -> None:
        data = bytearray((ROOT / 'bios/X1800XT.PowerColor.256.051123.rom').read_bytes())
        document = rabit.export_document(bytes(data))
        target = field(document, 'memory.profiles.2.timings.trcdw')['offset'] - 1
        data[target] ^= 1
        document = rabit.export_document(bytes(data))
        self.assertFalse(any(f['path'].startswith('memory.profiles.') for f in document['fields']))

    def test_short_atom_commands_never_expose_operands_past_their_end(self) -> None:
        from radeation_cli.binary import Image
        source = (ROOT / 'bios/X1800XT.PowerColor.256.051123.rom').read_bytes()
        command = Image(source).table('command', 5)
        base = command['offset']
        for length in (16, 17, 29, 32, 33, 526, 529, 530, 537, 538, 539):
            with self.subTest(length=length):
                data = bytearray(source)
                data[base:base + 2] = length.to_bytes(2, 'little')
                document = rabit.export_document(bytes(data))
                fields = {f['path']: f for f in document['fields']}
                for path, required in (('memory.bus_width', 17),
                                       ('memory.timings.trr', 33),
                                       ('memory.size_mb', 539)):
                    self.assertEqual(path in fields, length >= required)
                    if path in fields:
                        item = fields[path]
                        self.assertLessEqual(item['offset'] + item['size'], base + length)
                if length >= 33:
                    expected = 70 if length >= 530 else 59
                    self.assertEqual(fields['memory.timings.trr']['value'], expected)

    def test_refresh_calculation_requires_the_validated_pll_arithmetic(self) -> None:
        from radeation_cli.binary import Image
        source = (ROOT / 'bios/X1800XT.PowerColor.256.051123.rom').read_bytes()
        command = Image(source).table('command', 60)
        base = command['offset']
        operand = source.find(bytes.fromhex('2705408c0a0000'), base, base + command['size']) + 3
        self.assertGreater(operand, base + 3)
        data = bytearray(source)
        data[operand:operand + 4] = (2500).to_bytes(4, 'little')
        refresh = field(rabit.export_document(bytes(data)), 'memory.timings.trr')
        self.assertEqual(refresh['value'], 59)
        self.assertEqual(refresh['name'], 'Initial memory refresh rate')
        self.assertIn('operating interval is unknown', refresh['description'])
        self.assertFalse(refresh['editable'])
