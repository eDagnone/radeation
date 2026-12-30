from pathlib import Path
import unittest

from radeation_cli.binary import BiosError
from radeation_cli.gcn import encode_field
from radeation_cli.gcn_fields import Fields
from radeation_cli.rabit_features import TV_SUPPORT_KEYS, normalize_features, parse_features


ROOT = Path(__file__).resolve().parents[1]


def word(data, offset, value) -> None:
    data[offset:offset + 2] = value.to_bytes(2, 'little')


def combios() -> bytes:
    data = bytearray(1024)
    data[2] = 2
    data[0x86] = 0x60
    word(data, 0xb2, 0x180)
    word(data, 0xd0, 0x200)
    word(data, 0xb8, 0x220)
    data[0x180:0x18c] = bytes.fromhex('2454560311004e01000f0303')
    data[0x200:0x208] = bytes.fromhex('1112002321320000')
    data[0x220:0x222] = b'\x01\x19'
    data[-22:-2] = b'\xff' * 20
    return bytes(data)


def parse(data, *, atom: bool = False, header=0x80) -> tuple:
    fields = Fields(data)
    tables = []

    def table(name, offset, width) -> None:
        if not offset or offset < 0 or offset + width > data[2] * 512:
            raise BiosError('Table exceeds image')
        tables.append((name, offset, width))
    metadata = parse_features(data, atom=atom, header=header, device_class=10,
                              add=fields.add, table=table)
    return {field['path']: field for field in fields.items}, metadata, tables


def edit(data, edits, *, atom: bool = False, header=0x80) -> bytes:
    fields, metadata, _ = parse(data, atom=atom, header=header)
    output = bytearray(data)
    for path, value in edits.items():
        field = fields[path]
        if not field['editable']:
            raise BiosError('Read-only field')
        if not field.get('minimum', 0) <= value <= field.get('maximum', (1 << field['bits']) - 1):
            raise BiosError('Value outside field range')
        offset, width = field['offset'], field['size']
        output[offset:offset + width] = encode_field(field, value, output[offset:offset + width])[0]
    normalize_features(output, data, metadata, set(edits))
    return bytes(output)


class FeaturesTests(unittest.TestCase):

    def test_combios_toggle_companion_bytes_and_standards(self) -> None:
        data = combios()
        output = edit(data, {'features.tv_enabled': 0, 'features.dvi_enabled': 0,
                             'tv.standard': 8, 'tv.support_reserved': 255,
                             **{f'tv.supported.{key}': 1 for key in TV_SUPPORT_KEYS}})
        self.assertEqual(output[0x189], 0x0d)
        self.assertEqual(output[0x187], 8)
        self.assertEqual(output[0x18a:0x18c], b'\xff\xff')
        self.assertEqual(output[0x200:0x208], bytes.fromhex('1111002300000000'))
        reopened, _, _ = parse(output)
        self.assertEqual(reopened['features.tv_enabled']['value'], 0)
        self.assertEqual(reopened['features.dvi_enabled']['value'], 0)
        restored = edit(output, {'features.tv_enabled': 1, 'features.dvi_enabled': 1})
        self.assertEqual(restored[0x189], data[0x189])
        self.assertEqual(restored[0x200:0x208], bytes.fromhex('1112002301320000'))
        self.assertEqual(restored[0x187], 8)

    def test_vivo_disable_reopens_and_restores_native_pointer_backup(self) -> None:
        data = combios()
        fields, metadata, tables = parse(data)
        disabled = edit(data, {'features.vivo_enabled': 0})
        self.assertEqual(disabled[0xb8:0xba], b'\0\0')
        self.assertEqual(disabled[-22:-18], bytes.fromhex('b8002002'))
        reopened, new_metadata, new_tables = parse(disabled)
        self.assertEqual(reopened['features.vivo_enabled']['value'], 0)
        self.assertTrue(reopened['features.vivo_enabled']['editable'])
        self.assertEqual(new_metadata, metadata)
        self.assertEqual(new_tables, tables)
        self.assertEqual(edit(disabled, {'features.vivo_enabled': 1}), data)

    def test_feature_tables_are_bounded_including_second_standards_byte(self) -> None:
        for pointer_offset, pointer in ((0xb2, 1013), (0xd0, 1017), (0xb8, 1023)):
            data = bytearray(combios())
            word(data, pointer_offset, pointer)
            with self.subTest(pointer_offset=pointer_offset), self.assertRaises(BiosError):
                parse(bytes(data))
        data = bytearray(combios())
        data[0x180:0x183] = b'bad'
        with self.assertRaisesRegex(BiosError, 'signature'):
            parse(bytes(data))

    def test_atom_masks_preserve_other_supported_device_bits(self) -> None:
        data = bytearray(combios())
        word(data, 0xa0, 0x100)
        word(data, 0x100, 0x20)
        word(data, 0x116, 0x140)
        word(data, 0x140, 6)
        data[0x144] = 0x1d
        word(data, 0x108, 0x220)
        word(data, 0x220, 20)
        data[0x222:0x224] = b'\x01\x01'
        data[0x229] = 0x19
        source = bytes(data)
        disabled = edit(source, {'features.tv_enabled': 0, 'features.dvi_enabled': 0}, atom=True)
        self.assertEqual(disabled[0x144], 9)
        enabled = edit(disabled, {'features.tv_enabled': 1, 'features.dvi_enabled': 1}, atom=True)
        self.assertEqual(enabled[0x144], 0x5d)
        self.assertEqual(enabled[:0x144], source[:0x144])
        self.assertEqual(enabled[0x145:], source[0x145:])


@unittest.skipUnless((ROOT / 'bios/X1800XT.PowerColor.256.051123.rom').exists(),
                     'RaBiT reference ROMs are optional local fixtures')
class NativeFeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = (ROOT / 'bios/X1800XT.PowerColor.256.051123.rom').read_bytes()
        self.header = int.from_bytes(self.data[0x48:0x4a], 'little')

    def test_native_fan_curve_and_fixed_first_temperature(self) -> None:
        fields, _, _ = parse(self.data, atom=True, header=self.header)
        actual = [(fields[f'features.fan.{index}.temperature']['value'],
                   fields[f'features.fan.{index}.duty']['value']) for index in range(8)]
        self.assertEqual(actual, [(0, 23), (55, 27), (65, 32), (75, 36),
                                  (80, 45), (91, 59), (95, 68), (98, 100)])
        self.assertFalse(fields['features.fan.0.temperature']['editable'])
        for index in range(8):
            output = edit(self.data, {f'features.fan.{index}.duty': 50},
                          atom=True, header=self.header)
            offset = 0xe8d8 + index * 20
            self.assertEqual(output[offset], 11)
            self.assertEqual(output[:offset], self.data[:offset])
            self.assertEqual(output[offset + 1:], self.data[offset + 1:])
            self.assertEqual(parse(output, atom=True, header=self.header)[0]
                             [f'features.fan.{index}.duty']['value'], 50)
        for index in range(1, 8):
            path = f'features.fan.{index}.temperature'
            output = edit(self.data, {path: fields[path]['value'] + 1}, atom=True, header=self.header)
            self.assertEqual(output[0xe8e2 + (index - 1) * 20], fields[path]['value'] + 1)

    def test_malformed_fan_table_does_not_decode_arbitrary_bytes(self) -> None:
        for offset, value in ((0xe86c, b'\xff\xff'), (0xe8db, b'\xff')):
            source = bytearray(self.data)
            source[offset:offset + len(value)] = value
            fields, metadata, _ = parse(bytes(source), atom=True, header=self.header)
            self.assertNotIn('fan', metadata)
            self.assertFalse([path for path in fields if path.startswith('features.fan.')])


class IntegratedNativeFeaturesTests(unittest.TestCase):
    def test_native_output_toggles_and_size(self) -> None:
        import hashlib
        from radeation_cli import rabit
        examples = (
            ('X1800XT.PowerColor.256.051123.rom', 'features.tv_enabled', 0, 'ce81915f696d9a1fb7a043b06659f0aea2974b770fa85fdf479f71b6fc910edb'),
            ('X1800XT.PowerColor.256.051123.rom', 'features.dvi_enabled', 0, '90b529d30414bc1eff945b1de1c9471822da7ca18f41e8aca949ffcc58219e02'),
            ('X1800XT.PowerColor.256.051123.rom', 'features.vivo_enabled', 0, 'd77a662956b64ed66959284354571a2a5315fd2172a6a61df12f39549ac06afe'),
            ('X1800XT.PowerColor.256.051123.rom', 'memory.size_mb', 128, '60ae39fa242916abfbd1644a1723541dc286853d7d03f01ede2635a0e62afb01'),
            ('X550.RV370.256.050809.rom', 'features.tv_enabled', 0, '19b816f6c3a58125b2ffb5b965d2fd84c3d2febeb8fb72a0b24bffe14cd4477f'),
            ('X550.RV370.256.050809.rom', 'features.dvi_enabled', 0, '4fe089b51db88a276105ed809c09d6487118fa48b41e7ff6934a9c873a10626b'),
            ('X550.RV370.256.050809.rom', 'tv.support_reserved', 255, '165680b8e6b6e5b64ed58b64e2337a73c47cdecb8bd19f815d97af12323d9da3'),
            ('X550.RV370.256.050809.rom', 'memory.size_mb', 128, 'a81be51fa00a15893513e51014966b632db149894f054808e89ec6ab59a3745f'),
            ('R9700.R300.021024.rom', 'features.tv_enabled', 0, 'dc1d637381cb3582099e53b343388c4a5c08a2df4421a97f04eafa35559f08ae'),
            ('R9700.R300.021024.rom', 'features.dvi_enabled', 0, '1ae7182cb2eb0d71646123a8bcd94aed1b54c5bdf69cd1f85c93ab32dda85535'),
            ('R9700.R300.021024.rom', 'tv.support_reserved', 255, 'c91c1a6cff2da32458ec94dff3255e6ec41f091505c967ab57c703b06ab9629f'),
            ('R9700.R300.021024.rom', 'memory.size_mb', 128, '6d93485f6d0e2d6f62df39ad17e161811da6b217c97cf57735a6a03d3a897ea1'),
        )
        for name, path, value, expected in examples:
            with self.subTest(name=name, path=path):
                document = rabit.export_document((ROOT / 'bios' / name).read_bytes())
                next(f for f in document['fields'] if f['path'] == path)['value'] = value
                if path == 'tv.support_reserved':
                    for item in document['fields']:
                        if item['path'].startswith('tv.supported.'):
                            item['value'] = 1
                output = rabit.import_document(document, save_mode='rabit')
                self.assertEqual(hashlib.sha256(output).hexdigest(), expected)
                reopened = rabit.export_document(output)
                self.assertEqual(next(f for f in reopened['fields'] if f['path'] == path)['value'], value)


class FanCorpusTests(unittest.TestCase):
    """The fan program of each card, in degrees Celsius and percent."""
    CURVES = {
        '6288.rom': (0, 43, 70, 54, 75, 67, 80, 80, 85, 96, 90, 100, 95, 100, 100, 100),
        'ATI Radeon X700__Sapphire_X700_398-500mhz_256mb.VBI':  # The last temperature is lower in the ROM too.
            (0, 33, 51, 33, 56, 33, 61, 33, 66, 33, 71, 33, 86, 74, 62, 100),
        'ATI Radeon X800 GT__powercolor.rom': (0, 54, 65, 67, 70, 80, 75, 96, 80, 100, 85, 100, 90, 100, 100, 100),
        'ATI Radeon X1300 PRO__X1300PRO_MSI.VBI':
            (0, 26, 65, 39, 83, 52, 93, 65, 100, 100, 100, 100, 100, 100, 100, 100),
        'ATI Radeon X1600 PRO__X1600PRO.VBI': (0, 20, 70, 22, 74, 24, 77, 30, 81, 37, 85, 39, 90, 46, 95, 100),
        'ATI Radeon X1800 GTO__X1800GTO_his.VBI':
            (0, 36, 70, 73, 95, 91, 105, 100, 105, 100, 105, 100, 105, 100, 105, 100),
        'ATI Radeon X1950 GT__sapphire_X1950GT.VBI':
            (0, 41, 70, 45, 74, 50, 77, 64, 81, 77, 85, 82, 90, 95, 95, 100),
        'ATI Radeon X1950 XT__X1950XT_sapphire.VBI':
            (0, 27, 70, 32, 80, 36, 88, 50, 91, 55, 94, 59, 97, 68, 100, 100),
    }

    def test_curves_and_edits(self) -> None:
        from radeation_cli.engine import export_document, import_document
        keys = [f'features.fan.{index}.{name}' for index in range(8) for name in ('temperature', 'duty')]
        for name, curve in self.CURVES.items():
            path = ROOT / 'bios' / name
            if not path.exists():
                continue
            with self.subTest(name):
                export = export_document(path.read_bytes())
                before = {field['path']: field['value'] for field in export['fields']}
                self.assertEqual(tuple(before[key] for key in keys), curve)
                edits = {'features.fan.1.temperature': before['features.fan.1.temperature'] - 1,
                         'features.fan.0.duty': before['features.fan.1.duty']}
                output = import_document(dict(export, fields=[
                    dict(field, value=edits.get(field['path'], field['value'])) for field in export['fields']]))
                after = {field['path']: field['value'] for field in export_document(output)['fields']}
                self.assertEqual(after, before | edits)

    def test_x1000_cards_without_powerplay_3_have_the_early_fields(self) -> None:
        # X1650 and X1950 cards with FirmwareInfo 1.4 can have PowerPlay 2.1, or none. The HD 2000 series has 4.1.
        from radeation_cli import rabit
        from radeation_cli.engine import export_document, import_document
        path = ROOT / 'bios/ATI Radeon X1950 Pro__X1950PRO_sapphirepcie.VBI'
        if not path.exists():
            self.skipTest('ROM fixture absent')
        source = path.read_bytes()
        expected = {field['path']: field['value'] for field in export_document(source)['fields']}
        self.assertEqual((expected['boot.sclk'], expected['boot.mclk']), (57500, 69000))
        self.assertIn('features.fan.0.duty', expected)
        self.assertTrue(any(key.startswith('command_constants/') for key in expected))
        header = int.from_bytes(source[0x48:0x4a], 'little')
        entry = int.from_bytes(source[header + 0x20:header + 0x22], 'little') + 4 + 15 * 2
        table = int.from_bytes(source[entry:entry + 2], 'little')
        for offset, value in ((entry, b'\0\0'), (table + 2, b'\2')):
            with self.subTest(value=value):
                data = bytearray(source)
                data[offset:offset + len(value)] = value
                export = export_document(bytes(data))
                self.assertEqual({field['path']: field['value'] for field in export['fields']}, expected)
                output = import_document(dict(export, fields=[
                    dict(field, value=60000) if field['path'] == 'boot.sclk' else field for field in export['fields']]))
                after = {field['path']: field['value'] for field in export_document(output)['fields']}
                self.assertEqual(after, expected | {'boot.sclk': 60000})
        self.assertFalse(rabit.supports((ROOT / 'bios/HD2400.268120.rom').read_bytes()))

    def test_fan_program_must_end_inside_the_pci_image(self) -> None:
        from radeation_cli.engine import export_document
        path = ROOT / 'bios/ATI Radeon X800 GTO__R480_sapphire_gto2limitededition.rom'
        if not path.exists():
            self.skipTest('ROM fixture absent')
        data = bytearray(path.read_bytes())  # The checksum covers padding after the PCI image.
        self.assertIn('features.fan.0.duty', {field['path'] for field in export_document(bytes(data))['fields']})
        data[0xd935:0xd937] = b'\xcc\x08'
        end = data[2] * 512
        data[end - 1] = (data[end - 1] - sum(data[:end])) % 256
        self.assertNotIn('features.fan.0.duty', {field['path'] for field in export_document(bytes(data))['fields']})

    def test_unknown_fan_programs_have_no_fan_fields(self) -> None:
        from radeation_cli.engine import export_document
        lm63, lm64 = 'ATI Radeon X1950 GT__sapphire_X1950GT.VBI', 'ATI Radeon X1950 XT__X1950XT_sapphire.VBI'
        address = bytes.fromhex('02a50198')
        for reason, name, old, new in (
                ('another device', lm63, address, bytes.fromhex('02a501a0')),
                ('a second address', lm63, bytes.fromhex('02a50003022501075237'), bytes.fromhex('02a50130020d00800a02')),
                ('another call', lm63, bytes.fromhex('5237'), bytes.fromhex('5238')),
                ('an unknown opcode', lm63, address, b'\xff' + address[1:]),
                ('no LM64 temperature correction', lm64, bytes.fromhex('02a5001102250110'), bytes.fromhex('02a5001102250100'))):
            path = ROOT / 'bios' / name
            if not path.exists():
                continue
            with self.subTest(reason):
                data = bytearray(path.read_bytes())
                stock = export_document(bytes(data))['fields']
                master = int.from_bytes(data[0x48:0x4a], 'little') + 0x1e
                entry = int.from_bytes(data[master:master + 2], 'little') + 4 + 57 * 2
                at = data.index(old, int.from_bytes(data[entry:entry + 2], 'little'))
                data[at:at + len(old)] = new
                left = export_document(bytes(data))['fields']
                fan = 'features.fan.', 'command_constants/57/'  # The decompiler lists the constants of an unknown program.
                self.assertFalse([field['path'] for field in left if field['path'].startswith(fan[0])])
                self.assertEqual({field['path'] for field in left if not field['path'].startswith(fan)},
                                 {field['path'] for field in stock if not field['path'].startswith(fan)})
