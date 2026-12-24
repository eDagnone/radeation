"""Replay original VBE7 saves and exercise the public JSON importer boundaries."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zlib

from radeation_cli import engine, vbe7
from radeation_cli.binary import BiosError
from radeation_qt.document import EditorDocument

DATA = Path(__file__).parent / 'data/vbe7'
ORACLE = json.loads((DATA / 'oracle.json').read_text())


def source(case):
    data = zlib.decompress((DATA / (case['input_sha256'] + '.rom.zlib')).read_bytes())
    assert hashlib.sha256(data).hexdigest() == case['input_sha256']
    return data


def apply_args(document, case) -> None:
    fields = {f['path']: f for f in document['fields']}
    sections = document['powerplay']['sections']
    def pp(section, name, value, index=0) -> None:
        sections[section]['records'][index]['fields'][name]['value'] = value
    for arg in case['args']:
        key, value = arg.split('=', 1)
        if key == 'fan-profile':
            profile = bytes.fromhex(case['profiles'][arg])
            for name, field in sections['fan']['records'][0]['fields'].items():
                offset = field['offset'] - sections['fan']['offset']
                if offset + field['bits'] // 8 <= 16:
                    field['value'] = int.from_bytes(profile[offset:offset + field['bits'] // 8], 'little')
            continue
        if key.startswith('fan-point.'):
            point = int(key.split('.')[1])
            temp, pwm = map(int, value.split(','))
            fan = sections['fan']['records'][0]['fields']
            temperatures = ('TMin', 'TMed', 'THigh', 'TMax')
            temp *= 100
            if point < 4:
                temp = min(temp, fan[temperatures[point]]['value'])
            if point > 1:
                temp = max(temp, fan[temperatures[point - 2]]['value'])
            pp('fan', temperatures[point - 1], temp)
            if point < 4:
                pp('fan', ('PWMMin', 'PWMMed', 'PWMHigh')[point - 1], pwm * 100)
            continue
        value = int(value, 0)
        if key in ('subvendor', 'subsystem'):
            fields['board/' + ('subsystem_vendor' if key == 'subvendor' else 'subsystem_device')]['value'] = value
        elif key in ('vddc', 'vddc-boost'):
            fields[vbe7.PATHS[key == 'vddc-boost']]['value'] = value
        elif key.startswith('voltage.'):
            index = int(key.split('.')[1])
            alias = sections['clocks']['records'][index]['fields']['VDDC']['value']
            fields[vbe7.PATHS[alias - 0xff01]]['value'] = value
        elif key.startswith(('core.', 'memory.')):
            kind, index = key.split('.')
            pp('clocks', 'EngineClock' if kind == 'core' else 'MemoryClock', value * 100, int(index))
        else:
            section, name, scale = {
                'od-core': ('extended_header', 'MaxEngineClock', 100),
                'od-memory': ('extended_header', 'MaxMemoryClock', 100),
                'tdp-limit': ('header', 'TDPODLimit', 1),
                'tdp': ('header', 'TDPLimit', 1),
                'near-tdp': ('header', 'NearTDPLimit', 1),
                'fan-hysteresis': ('fan', 'THyst', 1),
            }[key]
            pp(section, name, value * scale)


class Vbe7ParityTests(unittest.TestCase):
    def test_original_executable_saves(self) -> None:
        for case in ORACLE['cases']:
            with self.subTest(case=case['name']):
                data = source(case)
                document = engine.export_document(data)
                apply_args(document, case)
                output = engine.import_document(document, save_mode='vbe7')
                self.assertEqual(hashlib.sha256(output).hexdigest(), case['output_sha256'])

    def test_lossless_and_old_documents(self) -> None:
        for sha in {c['input_sha256'] for c in ORACLE['cases']}:
            data = source({'input_sha256': sha})
            doc = engine.export_document(data)
            self.assertEqual(engine.import_document(doc), data)
            doc['fields'] = [f for f in doc['fields'] if f['path'] not in vbe7.PATHS]
            self.assertEqual(engine.import_document(doc), data)

    def test_semantic_metadata_and_conflicts(self) -> None:
        case = next(c for c in ORACLE['cases'] if c['name'] == 'hd7770-fresh/voltage-last')
        original = engine.export_document(source(case))
        for key, value in [('offset', 0), ('size', 4), ('value', True), ('value', -1), ('value', 65536)]:
            doc = copy.deepcopy(original)
            field = next(f for f in doc['fields'] if f['path'] == vbe7.PATHS[0])
            field[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(BiosError):
                engine.import_document(doc)
        doc = copy.deepcopy(original)
        apply_args(doc, case)
        raw = next(f for f in doc['fields'] if f['path'].startswith('voltage/objects/') and f['path'].endswith('lut/0/VoltageLevel'))
        raw['value'] += 2
        with self.assertRaisesRegex(BiosError, 'Conflicting'):
            engine.import_document(doc)

    def test_combined_clock_and_voltage_uses_final_boost_activity(self) -> None:
        case = next(c for c in ORACLE['cases'] if c['name'] == 'r9280x-cases/noop')
        original = source(case)
        for clock in (0, 1):
            doc = engine.export_document(original)
            doc['powerplay']['sections']['clocks']['records'][0]['fields']['EngineClock']['value'] = clock
            normal = next(f for f in doc['fields'] if f['path'] == vbe7.PATHS[0])
            normal['value'] = 1201
            output = engine.import_document(doc, save_mode='vbe7')
            shape = vbe7.layout(output)
            self.assertEqual(vbe7.integer(output, shape.objects[16] + 8), 1201)
            self.assertEqual(vbe7.integer(output, shape.objects[17] + 8), 1201)
            # Reactivating the boost clock must preserve the distinct boost voltage.
            doc = engine.export_document(output)
            doc['powerplay']['sections']['clocks']['records'][0]['fields']['EngineClock']['value'] = 105000
            next(f for f in doc['fields'] if f['path'] == vbe7.PATHS[0])['value'] = 1202
            active = engine.import_document(doc)
            self.assertEqual(vbe7.integer(active, shape.objects[16] + 8), 1201)
            self.assertEqual(vbe7.integer(active, shape.objects[17] + 8), 1202)

    def test_dependency_sync_and_preserved_efi_in_lossless(self) -> None:
        case = next(c for c in ORACLE['cases'] if c['name'] == 'r9280x-cases/core-last')
        data = source(case)
        doc = engine.export_document(data)
        apply_args(doc, case)
        output = engine.import_document(doc)
        shape = vbe7.layout(output)
        for record in shape.sections['vddc_sclk_dependency']['records']:
            alias = record['fields']['Voltage']['value']
            if alias in (0xff01, 0xff02):
                maximum = max((r['fields']['EngineClock']['value'] for r in shape.clocks()
                               if r['fields']['VDDC']['value'] == alias), default=0)
                self.assertGreaterEqual(record['fields']['Clock']['value'], maximum)
        self.assertEqual(engine.export_document(output)['pci_images'], doc['pci_images'])
        self.assertEqual(output[doc['pci_images'][0]['size']:], data[doc['pci_images'][0]['size']:])

    def test_controller_and_lookup_key_conflicts(self) -> None:
        case = next(c for c in ORACLE['cases'] if c['name'] == 'hd7770-fresh/voltage-last')
        for suffix in ('regulator_id', 'lut/0/voltage_gpio_reg_val'):
            doc = engine.export_document(source(case))
            apply_args(doc, case)
            field = next(f for f in doc['fields'] if f['path'].startswith('voltage/') and f['path'].endswith(suffix))
            field['value'] += 1
            with self.subTest(suffix=suffix), self.assertRaisesRegex(BiosError, 'Conflicting'):
                engine.import_document(doc)

    def test_bounds_and_unsupported_controller(self) -> None:
        case = next(c for c in ORACLE['cases'] if c['name'] == 'hd7770-fresh/noop')
        data = source(case)
        shape = vbe7.layout(data)
        malformed = bytearray(data)
        # Point a variable-size dependency section into the clock records.
        at = shape.base + 0x36
        malformed[at:at + 2] = (shape.sections['clocks']['offset'] + 2).to_bytes(2, 'little')
        with self.assertRaises(BiosError):
            engine.export_document(bytes(malformed))
        from radeation_cli.binary import Image
        malformed = bytearray(data)
        voltage = Image(data).table('data', 32)['offset']
        malformed[voltage + 8] = 6
        doc = engine.export_document(bytes(malformed))
        self.assertFalse(any(f['path'] in vbe7.PATHS for f in doc['fields']))
        self.assertEqual(engine.import_document(doc), bytes(malformed))
        malformed = bytearray(data)
        malformed[voltage + 6:voltage + 8] = b'\xff\xff'
        with self.assertRaises(BiosError):
            engine.export_document(bytes(malformed))

    def test_compatibility_checksum_uses_legacy_header_length(self) -> None:
        case = next(c for c in ORACLE['cases'] if c['name'] == 'hd7770-fresh/noop')
        data = bytearray(source(case))
        data[2] += 1
        output = engine.import_document(engine.export_document(bytes(data)), save_mode='vbe7')
        self.assertEqual(sum(output[:data[2] * 512]) % 256, 0)
        self.assertEqual(output[0x21], 0x5b)

    def test_real_cli(self) -> None:
        case = next(c for c in ORACLE['cases'] if c['name'] == 'r9280x-cases/core-last')
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            rom, exported, output = [directory / name for name in ('in.rom', 'edit.json', 'out.rom')]
            rom.write_bytes(source(case))
            command = [sys.executable, '-m', 'radeation_cli']
            subprocess.run(command + ['export', str(rom), str(exported)], check=True, capture_output=True)
            document = engine.export_document(source(case))
            apply_args(document, case)
            edited = json.loads(EditorDocument(document).project_bytes())
            project = json.loads(exported.read_text())
            self.assertEqual(edited['original'], project['original'])
            project['diffs'] = edited['diffs']
            exported.write_text(json.dumps(project))
            subprocess.run(command + ['import', str(exported), str(output), '--save-mode', 'vbe7'], check=True, capture_output=True)
            self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(), case['output_sha256'])
