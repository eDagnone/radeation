"""Run production imports and compare their payloads with the original RadEdit core."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from radeation_cli import engine, rabit, combios, combios_decompile
from radeation_cli.binary import BiosError
from radeation_cli.combios_controls import REFRESH
from test_rabit import combios as base_combios, field

ROOT = Path(__file__).resolve().parents[1]
CORPUS = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
SOURCE = ROOT / 'tools/external/radedit/radedit11d-src'


def fixture() -> bytes:
    data = bytearray(base_combios())
    data[0x186:0x188] = (0x5144).to_bytes(2, 'little')
    data[0x100] = 4
    data[0x280] = 8
    data[0x401] = 12
    data[0x40b:0x40d] = b'\x22\x22'
    data[0x114:0x116] = (0x350).to_bytes(2, 'little')
    data[0x358:0x35c] = b'SDS1'
    data[0x500:0x514] = bytes.fromhex('b90e00eb00bd0010b90800eb00bd0020b91000eb')
    data[0x520:0x533] = bytes.fromhex('32ff8adcbe003080fb107400be003180fb0e7402')
    data[0x3000] = 65
    data[0x3011] = 0
    data[0x540:0x560] = bytes.fromhex('5583ec208bec c646e000 c646e104 c646e204 c646e308 c646e400 8cd28bfd b301')
    return bytes(data)


class ControlTests(unittest.TestCase):
    def test_timing_controls_require_a_supported_legacy_device(self) -> None:
        for device in (0x4e44, 0x5b60, 0x4150, 0x4e48, 0xffff):
            data = bytearray(base_combios())
            data[0x186:0x188] = device.to_bytes(2, 'little')
            doc = rabit.export_document(bytes(data))
            with self.subTest(device=hex(device)):
                self.assertFalse(any(f['path'].startswith('radedit.') for f in doc['fields']))
        data = bytearray(base_combios())
        data[0x40b] = 3
        with self.assertRaisesRegex(BiosError, 'divider configuration'):
            rabit.export_document(bytes(data))
        data = bytearray(fixture())
        data[0x401] = 0
        doc = rabit.export_document(bytes(data))
        self.assertFalse(field(doc, 'boot.mclk')['editable'])
        self.assertFalse(any(f['path'].startswith('radedit.') for f in doc['fields']))

    def test_timing_changes_recompute_clocks_with_gui_slider_rounding(self) -> None:
        data = bytearray(fixture())
        data[0x288:0x28a] = (15950).to_bytes(2, 'little')
        data[0x28a:0x28c] = (18050).to_bytes(2, 'little')
        for key, value, feedback in (('radedit.ddr_div', 1, 35), ('radedit.cas', 3, 71)):
            doc = rabit.export_document(bytes(data))
            field(doc, key)['value'] = value
            edited = rabit.import_document(doc)
            self.assertEqual(edited[0x402], feedback)
            reopened = rabit.export_document(edited)
            self.assertEqual(field(reopened, 'boot.mclk')['value'], 16000)
            self.assertEqual(field(reopened, 'boot.sclk')['value'], 18100)
            field(reopened, 'boot.mclk')['value'] = 16100
            self.assertEqual(field(rabit.export_document(rabit.import_document(reopened)), 'boot.mclk')['value'], 16100)
        data[0x288:0x28a] = (65535).to_bytes(2, 'little')
        doc = rabit.export_document(bytes(data))
        field(doc, 'radedit.cas')['value'] = 3
        with self.assertRaisesRegex(BiosError, 'metadata range'):
            rabit.import_document(doc)

    def test_early_headers_noop_and_clock_write(self) -> None:
        for revision in (4, 7, 8):
            data = bytearray(fixture())
            data[0x100] = revision
            data[0x280] = 8 if revision == 4 else 10
            data = bytes(data)
            doc = engine.export_document(data)
            self.assertEqual(engine.import_document(doc), data)
            field(doc, 'boot.sclk')['value'] = 40500
            edited = engine.import_document(doc)
            self.assertEqual(edited[0x403], 180)
            self.assertEqual(int.from_bytes(edited[0x28a:0x28c], 'little'), 40500)
            self.assertEqual(sum(edited[:edited[2] * 512]) % 256, 0)

    def test_font_bytes_and_alternate_sync(self) -> None:
        data = fixture()
        for name, size in (('8x8', 2048), ('8x16', 4096)):
            doc = rabit.export_document(data)
            item = field(doc, 'display.font.' + name)
            raw = bytearray.fromhex(item['value'])
            raw[65 * (size // 256)] = 0x7e
            item['value'] = raw.hex()
            edited = rabit.import_document(doc)
            self.assertEqual(edited[item['offset']:item['offset'] + size], raw)
            if name == '8x16':
                self.assertEqual(edited[0x3001:0x3011], raw[65 * 16:66 * 16])
            self.assertEqual(rabit.import_document(rabit.export_document(edited)), edited)

    def test_every_refresh_choice_and_high_bit_replacement(self) -> None:
        for index, (resolution, values, _) in enumerate(REFRESH):
            for value in values:
                data = bytearray(fixture())
                data[0x549 + index * 4] |= 0x80
                doc = rabit.export_document(bytes(data))
                field(doc, 'display.refresh.' + resolution)['value'] = value
                self.assertEqual(rabit.import_document(doc)[0x549 + index * 4], value)

    def test_invalid_values_and_forged_aliases(self) -> None:
        for path, value in (('display.font.8x8', 'zz'), ('display.font.8x16', 'ff'),
                            ('display.font.8x8', 123), ('radedit.cas', 4),
                            ('radedit.ddr_div', 0), ('display.refresh.800x600', 32),
                            ('boot.sclk', 65535), ('boot.mclk', 0)):
            doc = rabit.export_document(fixture())
            field(doc, path)['value'] = value
            with self.subTest(path=path, value=value), self.assertRaises(BiosError):
                rabit.import_document(doc)
        doc = rabit.export_document(fixture())
        field(doc, 'radedit.cas')['aliases'][0]['offset'] += 1
        with self.assertRaises(BiosError):
            rabit.import_document(doc)

    def test_overlaps_bounds_and_ambiguous_discovery(self) -> None:
        for pointer in (0, 0x100, 0x200, 0x280, 0x400, 0x500, 0x2000, 0x7fff):
            data = bytearray(fixture())
            data[0x506:0x508] = pointer.to_bytes(2, 'little')
            with self.subTest(pointer=pointer), self.assertRaises(BiosError):
                rabit.export_document(bytes(data))
        for origin, length in ((0x500, 20), (0x540, 32)):
            data = bytearray(fixture())
            data[0x600:0x600 + length] = data[origin:origin + length]
            with self.assertRaisesRegex(BiosError, 'Ambiguous'):
                rabit.export_document(bytes(data))
        data = bytearray(fixture())
        data[0x525:0x527] = (0x7ff8).to_bytes(2, 'little')
        data[0x7ff8] = 65
        with self.assertRaises(BiosError):
            rabit.export_document(bytes(data))

    def test_timing_aliases_and_clock_conflicts(self) -> None:
        for path, value, expected in (('radedit.cas', 3, 0x23), ('radedit.ddr_div', 1, 0x12)):
            doc = rabit.export_document(fixture())
            field(doc, path)['value'] = value
            edited = rabit.import_document(doc)
            self.assertEqual(edited[0x40b:0x40d], bytes([expected, expected]))
        doc = rabit.export_document(fixture())
        field(doc, 'radedit.cas')['value'] = 3
        field(doc, 'boot.sclk')['value'] = 40500
        with self.assertRaisesRegex(BiosError, 'separate imports'):
            rabit.import_document(doc)

    def test_cli_export_edit_import_and_decompile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source, document, output = (Path(tmp) / name for name in ('source.rom', 'edit.json', 'result.rom'))
            source.write_bytes(fixture())
            def run(*arguments):
                result = subprocess.run([sys.executable, '-m', 'radeation_cli', *map(str, arguments)],
                                        cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout
            run('export', source, document)
            doc = json.loads(document.read_text())
            field(doc, 'display.refresh.640x480')['value'] = 16
            field(doc, 'features.crt_enabled')['value'] = 1
            document.write_text(json.dumps(doc))
            run('import', document, output)
            self.assertEqual(output.read_bytes()[0x549], 16)
            lifted = json.loads(run('combios', 'decompile', output, '--json'))
            self.assertEqual(next(f['value'] for f in lifted['controls'] if f['path'] == 'display.refresh.640x480'), 16)

    def test_pll_truncation_and_refresh_structure(self) -> None:
        data = bytearray(fixture())
        data[0x146:0x148] = (0x7fff).to_bytes(2, 'little')
        data[0x7fff] = 0x0a
        with self.assertRaises(BiosError):
            rabit.export_document(bytes(data))
        data = bytearray(fixture())
        data[0x54c] = data[0x548]
        with self.assertRaisesRegex(BiosError, 'overlap'):
            rabit.export_document(bytes(data))
        data = bytearray(fixture())
        data[0x525:0x527] = (0x2001).to_bytes(2, 'little')
        data[0x2001] = 65
        with self.assertRaisesRegex(BiosError, 'overlap'):
            rabit.export_document(bytes(data))

    def test_decompiler_reveals_controls_without_claiming_old_native_effects(self) -> None:
        result = combios_decompile.decompile(fixture())
        paths = {f['path'] for f in result['controls']}
        self.assertIn('display.font.8x16', paths)
        self.assertIn('radedit.cas', paths)
        self.assertIn('features.crt_enabled', paths)
        self.assertTrue(all(not script['registers'] for script in result['scripts']))
        self.assertIn('display.refresh.640x480', combios_decompile.format_decompilation(result))


@unittest.skipUnless(SOURCE.is_dir() and shutil.which('clang++') and CORPUS.is_dir(),
                     'Optional RadEdit source, clang++ and BIOS corpus are required')
class RadEditOracleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        (ROOT / '.audit').mkdir(exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(prefix='radedit-oracle-', dir=ROOT / '.audit')
        cls.scratch = Path(cls.temp.name)
        subprocess.run([sys.executable, str(ROOT / 'tests/radedit_oracle/build.py'),
                        str(SOURCE), str(cls.scratch)], check=True, capture_output=True)
        cls.probe = cls.scratch / 'probe'
        cls.samples = []
        for path in sorted(CORPUS.iterdir()):
            if not path.is_file() or not 16384 <= path.stat().st_size <= 65536:
                continue
            completed = subprocess.run([str(cls.probe), str(path)], capture_output=True, text=True)
            try:
                info = json.loads(completed.stdout)
            except ValueError:
                continue
            if info['check']:
                continue
            try:
                doc = rabit.export_document(path.read_bytes())
            except BiosError:
                continue
            cls.samples.append((path, doc, info))
        if not cls.samples:
            raise unittest.SkipTest('No shared early Radeon BIOS corpus samples')

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp.cleanup()

    def oracle(self, path, operation, value):
        output = self.scratch / 'output.rom'
        subprocess.run([str(self.probe), str(path), operation, str(value), str(output)],
                       check=True, capture_output=True)
        return output.read_bytes()

    def test_editor_and_standalone_decompile_have_no_editable_bit_overlap(self) -> None:
        for path, doc, _ in self.samples:
            result = combios_decompile.decompile(path.read_bytes())
            for name, fields in (('editor', doc['fields']),
                                 ('decompile', result['controls'] + result['parameters'] + result['operands'])):
                occupied = {}
                for item in fields:
                    if not item.get('editable', True):
                        continue
                    for target in (item, *item.get('aliases', []),
                                   *(dict(offset=a['offset'], size=16) for a in item.get('glyph_aliases', []))):
                        start = target['offset'] * 8 + target.get('low', 0)
                        for bit in range(start, start + target.get('bits', target['size'] * 8)):
                            self.assertFalse(bit in occupied, (path.name, name, item['path'], occupied.get(bit)))
                            occupied[bit] = item['path']

    def test_all_controls_against_original_core(self) -> None:
        comparisons = 0
        for path, original, info in self.samples:
            data = path.read_bytes()
            self.assertEqual(rabit.import_document(original), data)
            fields = {f['path']: f for f in original['fields']}
            cases = [('features.crt_enabled', 'crt', 0), ('features.crt_enabled', 'crt', 1)]
            for key, operation, values in (('radedit.cas', 'cas', (1, 2, 3)),
                                           ('radedit.ddr_div', 'ddr', (1, 2))):
                cases.extend((key, operation, value) for value in values)
            for index, (resolution, values, _) in enumerate(REFRESH):
                cases.extend(('display.refresh.' + resolution, 'refresh' + str(index), value) for value in values)
            for key, operation, value in cases:
                if key not in fields or not fields[key]['editable'] or value == fields[key]['value']:
                    continue
                doc = copy.deepcopy(original)
                field(doc, key)['value'] = value
                with self.subTest(file=path.name, operation=operation, value=value):
                    edited = rabit.import_document(doc)
                    oracle = self.oracle(path, operation, value)
                    offsets = [i for i, (a, b) in enumerate(zip(data, oracle)) if a != b]
                    self.assertTrue(offsets)
                    self.assertEqual(bytes(edited[i] for i in offsets), bytes(oracle[i] for i in offsets))
                    integrity = original['bios']['integrity']
                    size = original['bios']['pci_images'][0]['size']
                    self.assertEqual(edited[:integrity] + edited[integrity + 64:size],
                                     oracle[:integrity] + oracle[integrity + 64:size])
                    self.assertEqual(edited[size:], data[size:])
                    if key.startswith('radedit.'):
                        reopened = rabit.export_document(edited)
                        field(reopened, 'boot.mclk')['value'] += 100
                        rabit.import_document(reopened)
                    self.assertEqual(sum(edited[:edited[2] * 512]) % 256, 0)
                    comparisons += 1
            for name, operation in (('8x8', 'font8'), ('8x16', 'font16')):
                key = 'display.font.' + name
                if key not in fields:
                    continue
                glyph = original['bios']['radedit']['alternates'][0]['glyph'] if original['bios']['radedit']['alternates'] else 65
                index = glyph * (8 if name == '8x8' else 16)
                doc = copy.deepcopy(original)
                raw = bytearray.fromhex(field(doc, key)['value'])
                raw[index] ^= 1
                field(doc, key)['value'] = raw.hex()
                edited = rabit.import_document(doc)
                oracle = self.oracle(path, operation, index)
                for offset, (before, after) in enumerate(zip(data, oracle)):
                    if before != after:
                        self.assertEqual(edited[offset], after, (path.name, operation, offset))
                integrity = original['bios']['integrity']
                size = original['bios']['pci_images'][0]['size']
                self.assertEqual(edited[:integrity] + edited[integrity + 64:size],
                                 oracle[:integrity] + oracle[integrity + 64:size])
                comparisons += 1
        self.assertGreater(comparisons, 20)

    def test_fingerprints_only_exclude_fixed_control_payloads(self) -> None:
        for path, doc, _ in self.samples:
            source = path.read_bytes()
            if combios.native_profile(source) is None:
                continue
            controls = doc['bios']['radedit']
            changed = bytearray(source)
            changed[controls['refresh'] + 9] ^= 1
            self.assertEqual(combios.native_profile(changed), combios.native_profile(source))
            changed[controls['refresh']] ^= 1
            self.assertIsNone(combios.native_profile(changed))
            changed = bytearray(source)
            changed[0x7489] ^= 1
            font_code = controls['native_regions'][0][0]
            changed[font_code + 6:font_code + 8] = (0x7489).to_bytes(2, 'little')
            self.assertIsNone(combios.native_profile(changed))

    def test_trailing_bytes_and_prior_json_migration(self) -> None:
        for path, doc, _ in self.samples:
            source = path.read_bytes()
            legacy = rabit.export_document(source, _radedit_controls=False)
            self.assertEqual(rabit.import_document(legacy), source)
            field(legacy, 'pci.subsystem_id')['offset'] += 1
            with self.assertRaises(BiosError):
                rabit.import_document(legacy)
            size = source[2] * 512
            if len(source) > size:
                edited_doc = copy.deepcopy(doc)
                field(edited_doc, 'boot.sclk')['value'] += 50
                edited = rabit.import_document(edited_doc)
                self.assertEqual(edited[size:], source[size:])
                self.assertEqual(sum(edited[:size]) % 256, 0)

    def test_new_clock_models_match_radedit_quantization(self) -> None:
        tested = 0
        for path, original, info in self.samples:
            control = original['bios']['clock_control']
            if not control or control.get('model') != 'radedit':
                continue
            for key, operation, offset in (('sclk', 'core', info['gpu']), ('mclk', 'memory', info['ram'])):
                clock = original['bios']['clock']
                source = path.read_bytes()
                reference = int.from_bytes(source[clock + 14:clock + 16], 'little')
                divider = source[control['ref_fb']]
                boundary = reference * 40 // divider - 40
                current = field(original, 'boot.' + key)['value']
                deltas = (-100, 50, 500, boundary - current - 1, boundary - current, boundary - current + 1)
                for delta in deltas:
                    doc = copy.deepcopy(original)
                    value = field(doc, 'boot.' + key)['value'] + delta
                    field(doc, 'boot.' + key)['value'] = value
                    with self.subTest(file=path.name, clock=key, delta=delta):
                        edited = rabit.import_document(doc)
                        oracle = self.oracle(path, operation, value)
                        self.assertEqual(edited[offset], oracle[offset])
                        metadata = field(doc, 'boot.' + key)['offset']
                        self.assertEqual(edited[metadata:metadata + 2], oracle[metadata:metadata + 2])
                        self.assertEqual(sum(edited[:edited[2] * 512]) % 256, 0)
                        tested += 1
        self.assertGreaterEqual(tested, 6)
