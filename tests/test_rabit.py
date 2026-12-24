import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from radeation_cli import engine, rabit
from radeation_cli.binary import BiosError

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
SAMPLES = ('X550.RV370.256.050809.rom', 'R9700.R300.021024.rom', 'X1800XT.PowerColor.256.051123.rom')


def combios() -> bytes:
    data = bytearray(32768)

    def word(offset, value) -> None:
        data[offset:offset + 2] = value.to_bytes(2, 'little')

    data[:3] = b'\x55\xaa\x40'
    data[0x30:0x3a] = b' 761295520'
    word(0x18, 0x180)
    word(0x48, 0x100)
    data[0x180:0x184] = b'PCIR'
    word(0x184, 0x1002)
    word(0x186, 0x4e45)
    word(0x18a, 24)
    word(0x190, 64)
    data[0x195] = 0x80
    data[0x100:0x102] = b'\x08\xa0'
    data[0x106] = 96
    word(0x10e, 0x200)
    word(0x130, 0x280)
    word(0x132, 0x300)
    word(0x146, 0x400)
    data[0x280] = 10
    word(0x288, 25000)
    word(0x28a, 40000)
    word(0x28e, 2700)
    data[0x300:0x303] = b'$TV'
    data[0x307] = 0xa1
    data[0x30a] = 3
    data[0x400:0x410] = bytes.fromhex('0a04253b030d02000000120200000000')
    return bytes(data)


def field(document, path):
    return next(item for item in document['fields'] if item['path'] == path)


class RabitTests(unittest.TestCase):
    def test_combios_dispatch_and_lossless_noop(self) -> None:
        data = combios()
        document = engine.export_document(data)
        self.assertEqual(document['format'], rabit.SCHEMA)
        self.assertEqual(document['bios']['kind'], 'COMBIOS')
        self.assertEqual(field(document, 'boot.sclk')['value'], 40000)
        self.assertEqual(field(document, 'tv.standard')['value'], 1)
        self.assertEqual(engine.import_document(document), data)

    def test_source_metadata_and_complete_field_set_are_required(self) -> None:
        original = rabit.export_document(combios())
        for edit in ('hash', 'metadata', 'unknown', 'duplicate', 'missing', 'extra'):
            document = copy.deepcopy(original)
            if edit == 'hash':
                document['source']['sha256'] = '0' * 64
            elif edit == 'metadata':
                field(document, 'boot.sclk')['offset'] += 1
            elif edit == 'unknown':
                document['fields'][0]['path'] = 'unknown'
            elif edit == 'duplicate':
                document['fields'][0] = copy.deepcopy(document['fields'][1])
            elif edit == 'missing':
                document['fields'].pop()
            else:
                document['forged'] = True
            with self.subTest(edit=edit), self.assertRaises(BiosError):
                rabit.import_document(document)

    def test_scalar_edits_preserve_unrelated_bytes_and_tv_high_nibble(self) -> None:
        data = combios()
        document = rabit.export_document(data)
        field(document, 'boot.sclk')['value'] = 40500
        field(document, 'tv.standard')['value'] = 2
        output = engine.import_document(document)
        self.assertEqual(int.from_bytes(output[0x28a:0x28c], 'little'), 40500)
        self.assertEqual(output[0x403], 60)
        self.assertEqual(output[0x307], 0xa2)
        changes = {index for index, (left, right) in enumerate(zip(data, output)) if left != right}
        self.assertLessEqual(changes, set(range(0x200, 0x240)) | {0x28a, 0x28b, 0x307, 0x403})
        self.assertEqual(sum(output) & 255, 0)
        self.assertEqual(engine.import_document(engine.export_document(output)), output)

    def test_lossless_clock_edits_update_only_the_changed_pll(self) -> None:
        data = combios()
        for path, value, offset in (('boot.sclk', 40500, 0x403),
                                    ('boot.mclk', 25650, 0x402)):
            document = rabit.export_document(data)
            field(document, path)['value'] = value
            output = engine.import_document(document)
            self.assertNotEqual(output[offset], data[offset])
            other = 0x402 if offset == 0x403 else 0x403
            self.assertEqual(output[other], data[other])
            self.assertEqual(field(engine.export_document(output), path)['value'], value)
        document = rabit.export_document(data)
        field(document, 'tv.standard')['value'] = 2
        output = engine.import_document(document)
        self.assertEqual(output[0x400:0x410], data[0x400:0x410])
        self.assertEqual(output[0x288:0x28c], data[0x288:0x28c])

    def test_readonly_and_invalid_scalar_edits(self) -> None:
        original = rabit.export_document(combios())
        for path, values in (('pci.device_id', (1,)), ('pci.vendor_id', (1,)),
                             ('boot.sclk', (-1, 65536, True, 2.5)),
                             ('tv.standard', (-1, 16, True))):
            for value in values:
                document = copy.deepcopy(original)
                field(document, path)['value'] = value
                with self.subTest(path=path, value=value), self.assertRaises(BiosError):
                    rabit.import_document(document)

    def test_bounded_combios_pointers_and_revisions(self) -> None:
        for offset, payload in ((0x106, b'\x20'), (0x130, b'\xff\x7f'),
                                (0x132, b'\xff\x7f'), (0x280, b'\x09'),
                                (0x300, b'bad'), (0x10e, b'\x80\x02'),
                                (0x190, b'\x41\x00')):
            data = bytearray(combios())
            data[offset:offset + len(payload)] = payload
            with self.subTest(offset=offset), self.assertRaises(BiosError):
                engine.export_document(bytes(data))

    def test_timestamp_and_unrelated_save_mode_rejected(self) -> None:
        document = rabit.export_document(combios())
        with self.assertRaises(BiosError):
            rabit.import_document(document, save_mode='atombios')
        with self.assertRaises(BiosError):
            rabit.import_document(document, timestamp=object())

    def test_unknown_combios_device_keeps_clock_controls_readonly(self) -> None:
        data = bytearray(combios())
        data[0x186:0x188] = b'\x34\x12'
        document = engine.export_document(bytes(data))
        self.assertFalse(field(document, 'boot.sclk')['editable'])
        self.assertFalse(field(document, 'boot.mclk')['editable'])
        self.assertEqual(engine.import_document(document), bytes(data))
        with self.assertRaisesRegex(BiosError, 'verified COMBIOS'):
            engine.import_document(document, save_mode='rabit')

    def test_lossless_preserves_trailing_bytes_and_rabit_rejects_them(self) -> None:
        data = combios() + b'preserve padding'
        document = engine.export_document(data)
        self.assertEqual(engine.import_document(document), data)
        field(document, 'tv.standard')['value'] = 2
        self.assertTrue(engine.import_document(document).endswith(b'preserve padding'))
        with self.assertRaisesRegex(BiosError, 'trailing bytes'):
            engine.import_document(document, save_mode='rabit')

    def test_early_atom_vesa_and_pre_vesa_exports(self) -> None:
        for name in ('X1800XT.PowerColor.256.051123.rom', 'ATI Radeon X1600 PRO__X1600PRO.VBI',
                     'ATI Radeon X1300 PRO__X1300PRO_DELL.VBI'):
            with self.subTest(name=name):
                raw = (ROOT / 'bios' / name).read_bytes()
                doc = rabit.export_document(raw)
                old = dict(doc, fields=[f for f in doc['fields'] if not f['path'].startswith('displays/')])
                self.assertEqual(rabit.import_document(old), raw)
                key = 'displays/vesa_30/refresh_rate'
                rate = field(doc, key)
                rate['value'] += 1
                result = rabit.import_document(doc)
                self.assertEqual(field(rabit.export_document(result), key)['value'], rate['value'])

    def test_inspect_layout_matches_export(self) -> None:
        for data in (combios(), *((FIXTURES / name).read_bytes() for name in SAMPLES
                                  if (FIXTURES / name).exists())):
            self.assertEqual(rabit.inspect_layout(data), rabit.export_document(data)['bios'])

    def test_reordered_metadata_imports_without_upgrades(self) -> None:
        # The editor removes and restores constraints, which moves them to the end.
        document = rabit.export_document(combios())
        for item in document['fields']:
            item['name'] = item.pop('name')
        field(document, 'boot.sclk')['value'] = 40500
        before = copy.deepcopy(document)
        with patch.object(rabit, '_upgrade_document', side_effect=AssertionError):
            output = rabit.import_document(document)
        self.assertEqual(document, before)
        self.assertEqual(field(rabit.export_document(output), 'boot.sclk')['value'], 40500)

    def test_cli_inspects_and_roundtrips_combios(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'input.rom'
            document = Path(directory) / 'bios.json'
            output = Path(directory) / 'output.rom'
            source.write_bytes(combios())
            inspect = subprocess.run([str(ROOT / 'radeation-cli'), 'inspect', str(source)],
                                     capture_output=True, text=True)
            self.assertEqual(inspect.returncode, 0, inspect.stderr)
            self.assertEqual(json.loads(inspect.stdout)['kind'], 'COMBIOS')
            for args in (('export', source, document), ('import', document, output)):
                run = subprocess.run([str(ROOT / 'radeation-cli'), *map(str, args)],
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(output.read_bytes(), source.read_bytes())


class RabitIdentityTests(unittest.TestCase):
    SAMPLES = (
        ('X550.RV370.256.050809.rom', 'COMBIOS', 0x5b63, 0x2028, 0x17af),
        ('R9700.R300.021024.rom', 'COMBIOS', 0x4e45, 2, 0x1002),
        ('X1800XT.PowerColor.256.051123.rom', 'ATOM', 0x7100, 0x0b12, 0x1002))

    def test_device_tab_fields_use_bounded_uint16_values(self) -> None:
        for name, kind, device, subsystem, vendor in self.SAMPLES:
            data = (ROOT / 'bios' / name).read_bytes()
            document = rabit.export_document(data)
            header = document['bios']['header']
            for path, value, offset in (
                    ('pci.device_id', device, document['bios']['pci_images'][0]['pcir'] + 6),
                    ('pci.subsystem_id', subsystem, 0x78 if kind == 'ATOM' else header + 0x1e),
                    ('pci.subsystem_vendor_id', vendor, header + (0x18 if kind == 'ATOM' else 0x1c))):
                item = field(document, path)
                with self.subTest(name=name, path=path):
                    self.assertEqual((item['value'], item['offset'], item['size'], item['bits']),
                                     (value, offset, 2, 16))
                    self.assertTrue(item['editable'])
                    for invalid in (-1, 65536, True, 1.5, '1234'):
                        candidate = copy.deepcopy(document)
                        field(candidate, path)['value'] = invalid
                        with self.assertRaises(BiosError):
                            rabit.import_document(candidate)
                    if path != 'pci.device_id':
                        candidate = copy.deepcopy(document)
                        field(candidate, path)['value'] = 0
                        with self.assertRaisesRegex(BiosError, '1..65535'):
                            rabit.import_document(candidate)
            self.assertEqual(rabit.import_document(document), data)

    def test_subsystem_edits_update_only_matching_identity_aliases(self) -> None:
        data = bytearray(combios())
        data[0x11e:0x120] = b'\x28\x20'
        data[0x76:0x78] = b'\x28\x20'
        data[0x78:0x7a] = b'\x11\x11'
        document = rabit.export_document(bytes(data))
        field(document, 'pci.subsystem_id')['value'] = 0x1234
        output = rabit.import_document(document)
        self.assertEqual(output[0x11e:0x120], b'\x34\x12')
        self.assertEqual(output[0x76:0x78], b'\x34\x12')
        self.assertEqual(output[0x78:0x7a], b'\x11\x11')

    def test_device_edits_preserve_asic_class_and_high_byte(self) -> None:
        for value in (0x7100, 0x4144, 0x4e48, 0xffff, 0):
            document = rabit.export_document((ROOT / 'bios' / self.SAMPLES[1][0]).read_bytes())
            field(document, 'pci.device_id')['value'] = value
            with self.subTest(value=value), self.assertRaisesRegex(BiosError, 'same ASIC class'):
                rabit.import_document(document)

    def test_subsystem_and_vendor_collisions_follow_native_device_tab_order(self) -> None:
        document = rabit.export_document((ROOT / 'bios' / self.SAMPLES[1][0]).read_bytes())
        field(document, 'pci.subsystem_id')['value'] = 0x1002
        native_source = rabit.import_document(document, save_mode='rabit')
        self.assertEqual(hashlib.sha256(native_source).hexdigest(),
                         '9f093f54a7cbe843874241dd0928a9a4495be081127cbca01cd6cb3be5344f4e')
        source = rabit.import_document(document)
        document = rabit.export_document(source)
        field(document, 'pci.subsystem_id')['value'] = 0x1234
        field(document, 'pci.subsystem_vendor_id')['value'] = 0x4321
        output = rabit.import_document(document)
        refreshed = rabit.export_document(output)
        self.assertEqual(field(refreshed, 'pci.subsystem_id')['value'], 0x1234)
        self.assertEqual(field(refreshed, 'pci.subsystem_vendor_id')['value'], 0x4321)
        self.assertEqual(field(refreshed, 'pci.vendor_id')['value'], 0x4321)
        self.assertEqual(output[0x76:0x7a], b'\x34\x12\x34\x12')
        document = rabit.export_document(native_source)
        field(document, 'pci.subsystem_id')['value'] = 0x1234
        field(document, 'pci.subsystem_vendor_id')['value'] = 0x4321
        output = rabit.import_document(document, save_mode='rabit')
        self.assertEqual(hashlib.sha256(output).hexdigest(),
                         '67aed8675894cb9b6c4cadd7709617a0ba81db0a31a334282b99e565159656a8')

    def test_r9700_device_edits_preserve_clock_layout_within_asic_class(self) -> None:
        document = rabit.export_document((ROOT / 'bios' / self.SAMPLES[1][0]).read_bytes())
        field(document, 'pci.device_id')['value'] = 0x4e54
        output = rabit.import_document(document)
        refreshed = rabit.export_document(output)
        self.assertEqual(field(refreshed, 'pci.device_id')['value'], 0x4e54)
        self.assertEqual(refreshed['bios'], document['bios'])
        self.assertEqual(output[0x74] & 3, 0)

    def test_identity_edits_match_native_device_tab_saves(self) -> None:
        examples = (
            (0, {'pci.subsystem_id': 0x1234},
             '039a047134de80a06d253c9c11482b4953b30492751556f361603f5dd3940c90'),
            (0, {'pci.subsystem_vendor_id': 0x1002},
             'f800fe99da267f7fd43e9fbe6f86f739e3b7b2fcce4ce5ce72cf3e7b7933b4db'),
            (0, {'pci.device_id': 0x5b62},
             'd32b385ba292abf2bd72f72dc3464739694e6eb95c9ac607a61154675aefb166'),
            (0, {'pci.device_id': 0x5b62, 'pci.subsystem_id': 0x1234,
                 'pci.subsystem_vendor_id': 0x4321},
             'df684b72077982c80445de10332a5d86c06c6615a37a37de8c2856cda82331f7'),
            (1, {'pci.device_id': 0x4e44, 'pci.subsystem_id': 0x1234},
             '9bf6ef57be09ca14ec94cb387f39e79fe74dca813cd668d63b68c830c08068a0'),
            (1, {'pci.subsystem_vendor_id': 0x1234},
             '4b7146757698e059b2c7de695329f885b57476c4667233fe64d7097741654d39'),
            (2, {'pci.device_id': 0x7101, 'pci.subsystem_id': 0x1234},
             '7c8306fe2f76b94307216d113738167518927a92fe034bcf432c3bb3f41edf10'))
        for sample, edits, digest in examples:
            data = (ROOT / 'bios' / self.SAMPLES[sample][0]).read_bytes()
            document = rabit.export_document(data)
            for path, value in edits.items():
                field(document, path)['value'] = value
            with self.subTest(sample=sample, edits=edits):
                output = rabit.import_document(document, save_mode='rabit')
                self.assertEqual(hashlib.sha256(output).hexdigest(), digest)
                self.assertEqual(sum(output) & 255, 0)
                refreshed = rabit.export_document(output)
                for path, value in edits.items():
                    self.assertEqual(field(refreshed, path)['value'], value)
                self.assertEqual(rabit.import_document(refreshed), output)


@unittest.skipUnless(all((FIXTURES / name).exists() for name in SAMPLES),
                     'RaBiT reference ROMs are optional local fixtures')
class RabitReferenceTests(unittest.TestCase):
    def test_reference_clocks_and_noop(self) -> None:
        for name, kind, sclk, mclk in (('X550.RV370.256.050809.rom', 'COMBIOS', 40000, 25000),
                                       ('R9700.R300.021024.rom', 'COMBIOS', 27675, 27000),
                                       (SAMPLES[2], 'ATOM', 60000, 70000)):
            with self.subTest(name=name):
                data = (FIXTURES / name).read_bytes()
                document = engine.export_document(data)
                self.assertEqual(document['bios']['kind'], kind)
                self.assertEqual(field(document, 'boot.sclk')['value'], sclk)
                self.assertEqual(field(document, 'boot.mclk')['value'], mclk)
                self.assertEqual(engine.import_document(document), data)

    def test_x1800_powerplay_indices_and_voltages(self) -> None:
        document = engine.export_document((FIXTURES / SAMPLES[2]).read_bytes())
        self.assertEqual(field(document, 'powerplay.0.voltage_index')['value'], 16)
        self.assertEqual(field(document, 'powerplay.1.voltage_index')['value'], 20)
        self.assertEqual(field(document, 'powerplay.0.voltage_mv')['value'], 1250)
        self.assertEqual(field(document, 'powerplay.1.voltage_mv')['value'], 1350)
        self.assertFalse(any('boot' in item['path'] and 'voltage' in item['path']
                             for item in document['fields']))
        for value in (24, 255, -1, True):
            candidate = copy.deepcopy(document)
            field(candidate, 'powerplay.0.voltage_index')['value'] = value
            with self.subTest(value=value), self.assertRaises(BiosError):
                rabit.import_document(candidate)

    def test_x1800_voltage_index_edit_recomputes_derived_voltage(self) -> None:
        document = engine.export_document((FIXTURES / SAMPLES[2]).read_bytes())
        field(document, 'powerplay.0.voltage_index')['value'] = 17
        output = engine.import_document(document)
        refreshed = engine.export_document(output)
        self.assertEqual(field(refreshed, 'powerplay.0.voltage_index')['value'], 17)
        self.assertEqual(field(refreshed, 'powerplay.0.voltage_mv')['value'], 1275)
        self.assertEqual(sum(output) & 255, 0)

    def test_x1800_rabit_save_matches_native_gui_bytes(self) -> None:
        data = (FIXTURES / SAMPLES[2]).read_bytes()
        for sclk, mclk, digest in (
                (60000, 70000, 'b046ed9b36a196889165d1cf4cc0aa28aee8ad506a6eda13f1f6be1f13881bc0'),
                (60500, 70000, '9a2f242ebdda318b6691b8e516f4238fc54c13e997ae1cc4f91797932947a314'),
                (60500, 70500, '0356f49821ce16e67f6502b3001b4c698b21ba6126f94ae5d3d0803320cd7c87')):
            document = engine.export_document(data)
            field(document, 'boot.sclk')['value'] = sclk
            field(document, 'boot.mclk')['value'] = mclk
            with self.subTest(sclk=sclk, mclk=mclk):
                output = engine.import_document(document, save_mode='rabit')
                self.assertEqual(hashlib.sha256(output).hexdigest(), digest)

    def test_combios_rabit_saves_match_native_gui_bytes(self) -> None:
        examples = (
            ('X550.RV370.256.050809.rom', None, None, 'e239a9a636e10e490a5eb4ef2bfaf8f067a0ccbf99d8ab9b867500e8c4d554da'),
            ('X550.RV370.256.050809.rom', 40500, None, '832c73fea3626ab9c6e6a58501a4712f348f7c2466b9a98f7d0266fa93f49d7d'),
            ('X550.RV370.256.050809.rom', 40500, 25650, '2ed6c7974651a32c0f506d98d6bc8b12085dc9d4c8f1ecf58ec7a56671f96808'),
            ('R9700.R300.021024.rom', None, None, '6d93485f6d0e2d6f62df39ad17e161811da6b217c97cf57735a6a03d3a897ea1'),
            ('R9700.R300.021024.rom', 28350, None, '10227be6e86eceb7225122f3ae339d33c121eee535a4c7e62ee4cd99a239c839'),
            ('R9700.R300.021024.rom', 28350, 27700, '84f1d0b75667a11e463f425ade0b2486836588edb9520b3b0cacff8621f3bc57'))
        for name, sclk, mclk, digest in examples:
            document = engine.export_document((FIXTURES / name).read_bytes())
            if sclk is not None:
                field(document, 'boot.sclk')['value'] = sclk
            if mclk is not None:
                field(document, 'boot.mclk')['value'] = mclk
            with self.subTest(name=name, sclk=sclk, mclk=mclk):
                output = engine.import_document(document, save_mode='rabit')
                self.assertEqual(hashlib.sha256(output).hexdigest(), digest)

    def test_powerplay_and_tv_edits_match_native_gui_bytes(self) -> None:
        for name, edits, digest in (
                (SAMPLES[2], {'powerplay.0.sclk': 60500, 'powerplay.0.mclk': 70500},
                 '459d0b049ef35fd51f2be93b151831efa3b68fdaa5f8ab7c52c0348e7d59f654'),
                (SAMPLES[2], {'powerplay.0.voltage_index': 17},
                 '5f6bedc1cb7f0634460510d641d4b49ff09a162ec7a5059530016334e13b65d2'),
                (SAMPLES[2], {'powerplay.1.voltage_index': 19},
                 'c743a71d030217bb925e6d17e4c4cae757822846c8f2b125b4f2af5d12ad78d7'),
                ('R9700.R300.021024.rom', {'tv.standard': 0},
                 '262568349e466ca5cbead3b8bab3880643e7ab7afab493e12cdc41674a0f7e30')):
            document = engine.export_document((FIXTURES / name).read_bytes())
            for path, value in edits.items():
                field(document, path)['value'] = value
            with self.subTest(name=name, edits=edits):
                output = engine.import_document(document, save_mode='rabit')
                self.assertEqual(hashlib.sha256(output).hexdigest(), digest)

    def test_x1800_powerplay_bounds(self) -> None:
        original = (FIXTURES / SAMPLES[2]).read_bytes()
        document = rabit.export_document(original)
        pp = next(table for table in document['bios']['tables'] if table['name'] == 'PowerPlayInfo')
        for relative, value in ((8, 20), (9, 255)):
            data = bytearray(original)
            data[pp['offset'] + relative] = value
            with self.subTest(relative=relative), self.assertRaises(BiosError):
                rabit.export_document(bytes(data))

    def test_rabit_clock_rounding_rejects_overflow(self) -> None:
        original = engine.export_document((FIXTURES / SAMPLES[2]).read_bytes())
        for path in ('boot.sclk', 'powerplay.0.sclk'):
            document = copy.deepcopy(original)
            field(document, path)['value'] = 0xffffffff
            with self.subTest(path=path), self.assertRaisesRegex(BiosError, 'storage width'):
                engine.import_document(document, save_mode='rabit')
