"""Behavior checks for the independent PowerPlay reader and value writer."""
import copy
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from radeation_cli.binary import BiosError
from radeation_cli.powerplay import SCHEMA, cli, extract_table, read_document, write_table

ROOT = Path(__file__).resolve().parents[1]


def minimal6() -> bytes:
    data = bytearray(126)
    struct.pack_into('<HBB', data, 0, len(data), 6, 1)
    struct.pack_into('<HHH', data, 9, 88, 92, 110)
    struct.pack_into('<H', data, 19, 88)
    data[88:92] = bytes([1, 1, 0, 0])
    data[92:94] = bytes([1, 16])
    data[94:97] = (92500).to_bytes(3, 'little')
    data[97:100] = (137500).to_bytes(3, 'little')
    data[100:102] = (0xff01).to_bytes(2, 'little')
    data[110:112] = bytes([1, 12])
    data[124:] = b'\xab\xcd'
    return bytes(data)


def minimal7() -> bytes:
    data = bytearray(127)
    struct.pack_into('<HBBBH', data, 0, len(data), 7, 1, 0, 77)
    struct.pack_into('<H', data, 35, 77)
    struct.pack_into('<HH', data, 43, 99, 114)
    data[77:79] = bytes([1, 1])
    data[99:101] = bytes([0, 1])
    data[114:116] = bytes([0, 1])
    struct.pack_into('<I', data, 108, 15000)
    struct.pack_into('<hI', data, 117, -25, 30000)
    return bytes(data)


def references7() -> bytes:
    data = bytearray(minimal7())
    for pointer, records in ((47, bytes([0, 2]) + bytes(16)),
                             (51, bytes([0, 1]) + bytes(23)),
                             (53, bytes([1, 1]) + bytes(4)),
                             (63, bytes(7))):
        struct.pack_into('<H', data, pointer, len(data))
        data.extend(records)
    struct.pack_into('<H', data, 0, len(data))
    return bytes(data)


def references6() -> bytes:
    data = bytearray(minimal6())
    struct.pack_into('<H', data, 44, len(data))
    extended = len(data)
    data.extend(bytes(14))
    struct.pack_into('<H', data, extended, 14)
    struct.pack_into('<H', data, extended + 10, len(data))
    data.extend(bytes([0, 1]) + bytes(6) + bytes([1, 0, 0, 0, 1, 0, 0x80]))
    struct.pack_into('<H', data, extended + 12, len(data))
    data.extend(bytes([0, 1]) + bytes(6) + bytes([1, 0, 0, 0]))
    struct.pack_into('<H', data, 0, len(data))
    return bytes(data)


def minimal_legacy(revision: int = 4, format_id: int | None = None) -> bytes:
    header_size = 37 if revision == 3 else 40 if format_id is None else 46
    state, clock, nonclock = header_size, header_size + 4, header_size + 20
    data = bytearray(nonclock + 12)
    struct.pack_into('<HBB', data, 0, len(data), revision, 1)
    data[5:9] = bytes([1, 4, 16, 12])
    struct.pack_into('<HHH', data, 9, state, clock, nonclock)
    struct.pack_into('<H', data, 19, header_size)
    if header_size >= 40:
        struct.pack_into('<H', data, 38, len(data))
    if format_id is not None:
        struct.pack_into('<H', data, 40, format_id)
    data[clock:clock + 3] = (60000).to_bytes(3, 'little')
    data[clock + 3:clock + 6] = (50000).to_bytes(3, 'little')
    struct.pack_into('<HHH', data, clock + 6, 0xff01, 1150, 0xbeef)
    return bytes(data)


class PowerPlayParserTests(unittest.TestCase):
    def test_legacy_fixed_records_and_format_discriminator(self) -> None:
        for revision, asic, expected in [(3, None, False), (4, None, False),
                                         (5, 3, False), (5, 6, True)]:
            with self.subTest(revision=revision, asic=asic):
                raw = minimal_legacy(revision, asic)
                doc = read_document(raw)
                clock = doc['sections']['clocks']['records'][0]['fields']
                self.assertEqual(clock['EngineClock']['value'], 60000)
                self.assertEqual(clock['MemoryClock']['value'], 50000)
                self.assertEqual(clock['VDDC']['value'], 0xff01)
                self.assertEqual('VDDCI' in clock, expected)
                self.assertEqual(write_table(raw, doc), raw)
                offset = clock['EngineClock']['offset']
                clock['EngineClock']['value'] = 65000
                edited = write_table(raw, doc)
                self.assertEqual(edited[:offset], raw[:offset])
                self.assertEqual(edited[offset + 3:], raw[offset + 3:])
                self.assertEqual(read_document(edited)['sections']['clocks']['records'][0]['fields']['EngineClock']['value'], 65000)
        raw = minimal_legacy(5, 255)
        doc = read_document(raw)
        self.assertFalse(doc['sections']['clocks']['decoded'])
        self.assertEqual(write_table(raw, doc), raw)
        doc['sections']['header']['records'][0]['fields']['FormatID']['value'] = 6
        with self.assertRaisesRegex(BiosError, 'Structural'):
            write_table(raw, doc)

    def test_legacy_corrupt_lengths_offsets_and_references(self) -> None:
        raw = minimal_legacy()
        for offset, value in [(5, 2), (6, 1), (7, 0), (8, 0), (9, 1),
                              (11, 1), (13, 1), (40, 1), (41, 1), (38, 254)]:
            data = bytearray(raw)
            data[offset] = value
            with self.subTest(offset=offset), self.assertRaises(BiosError):
                read_document(bytes(data))
        doc = read_document(raw)
        doc['sections']['states']['records'][0]['fields']['ClockInfoIndex0']['value'] = 1
        with self.assertRaisesRegex(BiosError, 'missing'):
            write_table(raw, doc)

    def test_legacy_cli_uses_python(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            source, document, output = (directory / name for name in ('input.bin', 'input.json', 'output.bin'))
            source.write_bytes(minimal_legacy())
            writes = []
            with patch('subprocess.run') as run:
                self.assertEqual(cli(['read', str(source), str(document)], lambda *args: writes.append(args)), 0)
                run.assert_not_called()
            doc = json.loads(writes[0][1])
            self.assertEqual(doc['format'], SCHEMA)
            document.write_text(json.dumps(doc))
            with patch('subprocess.run') as run:
                self.assertEqual(cli(['write', str(source), str(document), str(output)], lambda *args: writes.append(args)), 0)
                run.assert_not_called()
            self.assertEqual(writes[-1][1], source.read_bytes())

    def test_voltage_and_multimedia_reference_edits_are_bounded(self) -> None:
        raw = references7()
        for section, field, invalid in [('mclk_dependency', 'VddcInd', 2),
                                        ('mm_dependency', 'VddcInd', 2),
                                        ('vce_states', 'VCEClockIndex', 1),
                                        ('vce_states', 'SCLKIndex', 1),
                                        ('vce_states', 'MCLKIndex', 1),
                                        ('gpio', 'VRHotTriggeredSclkDpmIndex', 1)]:
            doc = read_document(raw)
            doc['sections'][section]['records'][0]['fields'][field]['value'] = invalid
            with self.subTest(section=section, field=field), self.assertRaisesRegex(BiosError, 'missing'):
                write_table(raw, doc)
        for section in ('mclk_dependency', 'mm_dependency'):
            doc = read_document(raw)
            doc['sections'][section]['records'][0]['fields']['VddcInd']['value'] = 1
            output = write_table(raw, doc)
            self.assertEqual(read_document(output)['sections'][section]['records'][0]['fields']['VddcInd']['value'], 1)
        doc = read_document(raw)
        doc['sections']['sclk_dependency']['records'][0]['fields']['VddInd']['value'] = 1
        with self.assertRaisesRegex(BiosError, 'unsupported'):
            write_table(raw, doc)
        raw = minimal7()
        doc = read_document(raw)
        doc['sections']['mclk_dependency']['records'][0]['fields']['VddcInd']['value'] = 1
        with self.assertRaisesRegex(BiosError, 'not decoded'):
            write_table(raw, doc)

    def test_pplib_multimedia_references_preserve_packed_memory_state(self) -> None:
        raw = references6()
        self.assertEqual(write_table(raw, read_document(raw)), raw)
        for section, field, invalid in [('vce_limits', 'VCEClockInfoIndex', 1),
                                        ('vce_states', 'VCEClockInfoIndex', 1),
                                        ('vce_states', 'ClockInfoIndex', 0x81),
                                        ('uvd_limits', 'UVDClockInfoIndex', 1)]:
            doc = read_document(raw)
            doc['sections'][section]['records'][0]['fields'][field]['value'] = invalid
            with self.subTest(section=section, field=field), self.assertRaisesRegex(BiosError, 'missing'):
                write_table(raw, doc)
        doc = read_document(raw)
        doc['sections']['vce_states']['records'][0]['fields']['ClockInfoIndex']['value'] = 0x40
        with self.assertRaisesRegex(BiosError, 'P-state bits'):
            write_table(raw, doc)

    def test_evv_discriminator_edits_are_rejected(self) -> None:
        raw = minimal6()
        doc = read_document(raw)
        doc['sections']['header']['records'][0]['fields']['PlatformCaps']['value'] ^= 1 << 23
        with self.assertRaisesRegex(BiosError, 'EVV discriminator'):
            write_table(raw, doc)
        doc = read_document(raw)
        doc['sections']['header']['records'][0]['fields']['PlatformCaps']['value'] ^= 1 << 1
        output = write_table(raw, doc)
        self.assertEqual(read_document(output)['sections']['header']['records'][0]['fields']['PlatformCaps']['value'], 2)

    def test_format7_dependencies_signed_values_and_references(self) -> None:
        raw = minimal7()
        doc = read_document(raw)
        fields = doc['sections']['sclk_dependency']['records'][0]['fields']
        self.assertEqual(fields['VddcOffset']['value'], -25)
        self.assertEqual(fields['Sclk']['value'], 30000)
        self.assertEqual(write_table(raw, doc), raw)
        fields['VddcOffset']['value'] = -50
        output = write_table(raw, doc)
        self.assertEqual(int.from_bytes(output[117:119], 'little', signed=True), -50)
        self.assertEqual(output[:117], raw[:117])
        self.assertEqual(output[119:], raw[119:])
        for offset, value in [(35, 1), (77, 1), (78, 255), (79, 1), (100, 255), (115, 255)]:
            damaged = bytearray(raw)
            damaged[offset] = value
            if damaged == raw:
                continue
            with self.subTest(offset=offset), self.assertRaises(BiosError):
                read_document(bytes(damaged))

    def test_state_clock_nonclock_raw_values_and_unknown_bytes(self) -> None:
        raw = minimal6()
        doc = read_document(raw)
        self.assertEqual(doc['format'], SCHEMA)
        self.assertEqual(bytes.fromhex(doc['table']['raw_hex']), raw)
        clock = doc['sections']['clocks']['records'][0]['fields']
        self.assertEqual(clock['EngineClock'], {'offset': 94, 'bits': 24, 'value': 92500, 'unit': '10kHz'})
        self.assertEqual(clock['VDDC']['value'], 0xff01)
        self.assertEqual(doc['sections']['states']['count'], 1)
        self.assertEqual(doc['sections']['nonclock']['entry_size'], 12)
        self.assertEqual(write_table(raw, doc), raw)

    def test_fixed_width_edit_preserves_unknown_bytes(self) -> None:
        raw = minimal6()
        doc = read_document(raw)
        doc['sections']['clocks']['records'][0]['fields']['EngineClock']['value'] = 100000
        result = write_table(raw, doc)
        self.assertEqual(result[:94], raw[:94])
        self.assertEqual(result[97:], raw[97:])
        self.assertEqual(int.from_bytes(result[94:97], 'little'), 100000)
        self.assertEqual(result[-2:], b'\xab\xcd')

    def test_source_metadata_layout_and_structural_edits_rejected(self) -> None:
        raw = minimal6()
        for mutate in (
            lambda d: d['source'].update(sha256='0' * 64),
            lambda d: d['table'].update(raw_hex=''),
            lambda d: d['sections']['clocks']['records'][0]['fields']['EngineClock'].update(offset=0),
            lambda d: d['sections']['states']['records'][0]['fields']['NumDPMLevels'].update(value=2),
            lambda d: d['sections']['header']['records'][0]['fields']['StateArrayOffset'].update(value=89),
            lambda d: d['sections']['clocks']['records'].append(copy.deepcopy(d['sections']['clocks']['records'][0])),
        ):
            with self.subTest(mutate=mutate):
                doc = read_document(raw)
                mutate(doc)
                with self.assertRaises(BiosError):
                    write_table(raw, doc)

    def test_invalid_value_width_type_and_references_rejected(self) -> None:
        raw = minimal6()
        for value in [-1, 1 << 24, True, 1.2, '100000']:
            doc = read_document(raw)
            doc['sections']['clocks']['records'][0]['fields']['EngineClock']['value'] = value
            with self.subTest(value=value), self.assertRaises(BiosError):
                write_table(raw, doc)
        doc = read_document(raw)
        doc['sections']['states']['records'][0]['fields']['ClockInfoIndex0']['value'] = 1
        with self.assertRaisesRegex(BiosError, 'missing clock'):
            write_table(raw, doc)

    def test_truncation_counts_offsets_and_revision(self) -> None:
        raw = minimal6()
        for data in [raw[:1], raw[:3], raw[:-1]]:
            with self.subTest(length=len(data)), self.assertRaises(BiosError):
                read_document(data)
        for index, patch in [(9, b'\xff\xff'), (11, b'\x01\x00'), (19, b'\x24\x00'),
                             (88, b'\xff'), (89, b'\xff'), (90, b'\x01'),
                             (91, b'\x01'), (92, b'\xff'), (93, b'\x00'), (110, b'\xff')]:
            data = bytearray(raw)
            data[index:index + len(patch)] = patch
            with self.subTest(index=index, patch=patch), self.assertRaises(BiosError):
                read_document(bytes(data))
        data = bytearray(raw)
        data[3] = 2
        with self.assertRaisesRegex(BiosError, '6.2'):
            read_document(bytes(data))

    def test_unknown_clock_layout_retains_records(self) -> None:
        data = bytearray(minimal6())
        data[93] = 8
        doc = read_document(bytes(data))
        self.assertFalse(doc['sections']['clocks']['decoded'])
        self.assertEqual(doc['sections']['clocks']['records'][0]['raw_hex'], data[94:102].hex())

    def test_unknown_fan_revision_retains_bytes(self) -> None:
        data = bytearray(minimal6())
        struct.pack_into('<H', data, 42, 124)
        doc = read_document(bytes(data))
        self.assertFalse(doc['sections']['fan']['decoded'])
        self.assertEqual(doc['sections']['fan']['revision'], 0xab)
        self.assertEqual(doc['sections']['fan']['raw_hex'], 'abcd')
        self.assertEqual(write_table(bytes(data), doc), bytes(data))

    def test_malformed_documents_raise_readable_errors(self) -> None:
        for document in [None, [], {}, {'format': SCHEMA, 'sections': []}, {'format': SCHEMA, 'sections': {'header': []}}]:
            with self.subTest(document=document), self.assertRaises(BiosError):
                write_table(minimal6(), document)


class PowerPlayFixtureTests(unittest.TestCase):
    def test_hd6970_edits_preserve_all_unrelated_bytes(self) -> None:
        for filename in ('HD6970.ATI.2048.101124.rom', 'HD6970.Powercolor.2048.110110.rom'):
            with self.subTest(sample=filename):
                source = (ROOT / 'bios' / filename).read_bytes()
                raw, _ = extract_table(source)
                doc = read_document(source)
                changed = set()
                for section, name in [('clocks', 'EngineClock'), ('clocks', 'VDDCI'),
                                      ('vddc_sclk_dependency', 'Clock'),
                                      ('vddci_mclk_dependency', 'Voltage'),
                                      ('vddc_mclk_dependency', 'Voltage'),
                                      ('cac_leakage', 'LeakageValue'), ('header', 'TDPLimit')]:
                    field = doc['sections'][section]['records'][0]['fields'][name]
                    field['value'] += 1
                    changed.update(range(field['offset'], field['offset'] + field['bits'] // 8))
                result = write_table(source, doc)
                self.assertEqual(len(result), len(raw))
                self.assertNotEqual(result, raw)
                self.assertEqual(bytes(b for i, b in enumerate(result) if i not in changed),
                                 bytes(b for i, b in enumerate(raw) if i not in changed))
                reread = read_document(result)
                for section in doc['sections']:
                    self.assertEqual([r['fields'] for r in reread['sections'][section]['records']],
                                     [r['fields'] for r in doc['sections'][section]['records']])

    def test_legacy_roms_preserve_clocks_voltages_and_states(self) -> None:
        cases = [('HD3450.Dell.256.081105.rom', 4, 10, 4, False),
                 ('HD3450.Asus.512.080905.rom', 4, 10, 4, False),
                 ('HD5870.Asus.1024.090914.rom', 5, 7, 5, True),
                 ('HD5870.Asus.2048.100218.rom', 5, 6, 5, True),
                 ('HD6970.ATI.2048.101124.rom', 5, 4, 4, True),
                 ('HD6970.Powercolor.2048.110110.rom', 5, 5, 4, True)]
        for name, revision, clocks, states, has_vddci in cases:
            with self.subTest(sample=name):
                raw = (ROOT / 'bios' / name).read_bytes()
                doc = read_document(raw)
                self.assertEqual(doc['table']['format_revision'], revision)
                self.assertEqual(doc['sections']['clocks']['count'], clocks)
                self.assertEqual(doc['sections']['states']['count'], states)
                first = doc['sections']['clocks']['records'][0]['fields']
                self.assertEqual('VDDCI' in first, has_vddci)
                expected_clock = 88000 if 'HD6970' in name else 85000 if has_vddci else 60000
                self.assertEqual(first['EngineClock']['value'], expected_clock)
                self.assertEqual(write_table(raw, doc), extract_table(raw)[0])
                self.assertTrue(all(section.get('decoded', True) for section in doc['sections'].values()))

    def test_available_gcn_samples_read_and_roundtrip(self) -> None:
        samples = [*(ROOT / 'bios' / name for name in ('R9380X.Asus.4096.151105.rom', 'RX580.Asus.8192.170328.rom', 'RX480.MSI.8192.161128_1.rom', 'R9280X.Sapphire.3072.140727.rom', 'HD7970.XFX.3072.120715.rom')), *(ROOT / 'bios' / name for name in ('HD7770.Asus.2048.130410.rom', 'R7260X.Asus.2048.140611.rom', 'R9290X.Asus.4096.140805.rom', 'R9285.Gigabyte.2048.F4.rom', 'HD7870.Sapphire.2048.original.rom'))]
        if not samples:
            self.skipTest('GCN BIOS coverage samples are not available')
        for sample in samples:
            with self.subTest(sample=sample.name):
                data = sample.read_bytes()
                document = read_document(data)
                self.assertEqual(write_table(data, document), extract_table(data)[0])
                self.assertTrue(all(section.get('decoded', True) for section in document['sections'].values()))

    def test_review_reproductions_reject_voltage_index_and_evv_layout_changes(self) -> None:
        for name, section, field, value in [
                ('bios/R9285.Gigabyte.2048.F4.rom', 'mclk_dependency', 'VddcInd', 255),
                ('bios/HD7970.XFX.3072.120715.rom', 'header', 'PlatformCaps', None)]:
            path = ROOT / name
            if not path.exists():
                continue
            raw = path.read_bytes()
            doc = read_document(raw)
            entry = doc['sections'][section]['records'][0]['fields'][field]
            entry['value'] = value if value is not None else entry['value'] ^ (1 << 23)
            with self.subTest(sample=name), self.assertRaises(BiosError):
                write_table(raw, doc)

    def test_known_si_ci_and_tonga_values(self) -> None:
        cases = [('bios/HD7970.XFX.3072.120715.rom', 'clocks', 'EngineClock', 92500),
                 ('bios/R9290X.Asus.4096.140805.rom', 'clocks', 'EngineClock', 105000),
                 ('bios/R9290X.Asus.4096.140805.rom', 'powertune', 'TDP', 208),
                 ('bios/R9285.Gigabyte.2048.F4.rom', 'powertune', 'TDP', 150)]
        for name, section, field, expected in cases:
            if not (ROOT / name).exists():
                continue
            with self.subTest(sample=name):
                document = read_document((ROOT / name).read_bytes())
                self.assertEqual(document['sections'][section]['records'][0]['fields'][field]['value'], expected)


if __name__ == '__main__':
    unittest.main()
