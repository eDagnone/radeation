"""Timing labels across exporters preserve source paths and encoded values."""
from pathlib import Path
import unittest

from radeation_cli import gcn, modern, rabit

ROOT = Path(__file__).resolve().parents[1]


class MemoryTimingNamesTests(unittest.TestCase):
    def export(self, exporter, filename) -> tuple:
        data = (ROOT / 'bios' / filename).read_bytes()
        return data, exporter.export_document(data)

    def test_rabit_standard_symbols_and_native_encoding_roundtrip(self) -> None:
        for filename, prefix in (
            ('X550.RV370.256.050809.rom', 'memory.timings.'),
            ('R9700.R300.021024.rom', 'memory.timings.'),
            ('X1800XT.PowerColor.256.051123.rom', 'memory.profiles.0.timings.'),
        ):
            with self.subTest(filename=filename):
                data, document = self.export(rabit, filename)
                fields = {f['path']: f for f in document['fields']}
                for key, label in {'tcl': 'tCL', 'trcdr': 'tRCDRD',
                                   'trcdw': 'tRCDWR', 'trp': 'tRP',
                                   'trrd': 'tRRD', 'trfc': 'tRFC'}.items():
                    self.assertEqual(fields[prefix + key]['name'], label)
                if prefix == 'memory.timings.':
                    self.assertEqual(fields[prefix + 'tras']['name'], 'tRAS')
                    self.assertEqual(fields[prefix + 'trr']['name'], 'Refresh interval (tREFI)')
                self.assertEqual(rabit.import_document(document), data)

    def test_gcn_register_and_mode_register_timing_labels(self) -> None:
        data, document = self.export(gcn, 'RX580.Asus.8192.170328.rom')
        fields = document['fields']
        for suffix, label in {'/trcdr': 'tRCDRD', '/trcdw': 'tRCDWR',
                              '/trfc': 'tRFC', '/tcl': 'tCL',
                              '/faw': 'tFAW', '/gddr5_mr0/WR': 'tWR'}.items():
            selected = [f for f in fields if f['path'].endswith(suffix)]
            self.assertTrue(selected, suffix)
            self.assertEqual({f['name'] for f in selected}, {label})
        self.assertEqual(gcn.import_document(document), data)

    def test_modern_hbm_timing_symbols_preserve_bank_suffixes(self) -> None:
        _, document = self.export(modern, 'RXVega64.AMD.8192.170320.rom')
        fields = document['fields']
        for key, label in {'CL': 'tCL', 'RAS': 'tRAS', 'RCDRD': 'tRCDRD',
                           'RCDWR': 'tRCDWR', 'RCAb': 'tRCab', 'RCPb': 'tRCpb',
                           'RPAb': 'tRPab', 'RPPb': 'tRPpb', 'RFCPB': 'tRFCpb',
                           'RDRDDD': 'RDRDDD', 'REF': 'REF'}.items():
            selected = [f for f in fields if f['path'].endswith('/hbm2/' + key)]
            self.assertTrue(selected, key)
            self.assertEqual({f['name'] for f in selected}, {label})

    def test_gcn_timing_formulas_distinguish_cycle_counts_and_encodings(self) -> None:
        for filename in ('HD7970.XFX.3072.120715.rom', 'RX580.Asus.8192.170328.rom'):
            with self.subTest(filename=filename):
                data, document = self.export(gcn, filename)
                fields = document['fields']
                for suffix in ('/trcdw', '/trcdr', '/trrd', '/trc', '/tnopw', '/tnopr', '/tccdl'):
                    selected = [f for f in fields if f['path'].endswith(suffix)]
                    self.assertTrue(selected, suffix)
                    for field in selected:
                        description = field['description']
                        self.assertIn('time_seconds = value / command_clock_Hz.', description)
                        self.assertIn('Conversion assumes', description)
                        self.assertIn('616184b07bcae346f67c5d71d263e315d4b6b422', description)
                        if suffix in ('/tnopw', '/tnopr'):
                            self.assertIn('Extra delay component', description)
                for suffix in ('/tcl', '/trfc', '/gddr5_mr0/WR', '/gddr5_mr0/CLmrs_lo'):
                    selected = [f for f in fields if f['path'].endswith(suffix)]
                    self.assertTrue(selected, suffix)
                    for field in selected:
                        self.assertIn('time_seconds = decoded_cycles / command_clock_Hz.', field['description'])
                        self.assertIn('does not establish the encoding-to-cycle mapping', field['description'])
                        self.assertNotIn('time_seconds = value /', field['description'])
                        if suffix.endswith('/CLmrs_lo'):
                            self.assertIn('sibling fields', field['description'])
                self.assertEqual(gcn.import_document(document), data)

    def test_gddr6_mode_timings_and_vendor_controls(self) -> None:
        _, document = self.export(modern, 'RX5700XT.Dicasver.8192.230213.rom')
        fields = document['fields']
        for key, label in {'RAS': 'tRAS', 'WL': 'tWL', 'CRCWL': 'tCRCWL',
                           'CRCRL': 'tCRCRL', 'RDRspDelay': 'RDRspDelay',
                           'tRC_S': 'tRC_S', 'tRC_L': 'tRC_L'}.items():
            selected = [f for f in fields if f['path'].endswith('/gddr6/' + key)]
            self.assertTrue(selected, key)
            self.assertEqual({f['name'] for f in selected}, {label})
