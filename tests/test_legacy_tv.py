from pathlib import Path
import unittest

from radeation_cli import engine
from radeation_cli.legacy_tv import legacy_hardware


BIOS = Path(__file__).resolve().parents[1] / 'bios'


class LegacyHardwareTests(unittest.TestCase):
    def test_8500_capture_and_bounds(self) -> None:
        data = (BIOS / 'ATI Radeon 8500__8500AIW.VBI').read_bytes()
        layout = engine.export_document(data)['bios']
        report = legacy_hardware(data, layout)
        self.assertEqual(report['Tuner'], 'Microtuner MT2032')
        self.assertEqual(report['Video decoder'], 'Rage Theater family')
        self.assertEqual(report['Decoder crystal'], '27 MHz')
        self.assertEqual([report[f'Input {i}'] for i in (0, 2, 4)], ['Tuner', 'Composite', 'S-Video'])
        pointer = layout['header'] + 0x38
        for target in (0, 1, len(data) - 1, 0xffff):
            bad = bytearray(data)
            bad[pointer:pointer + 2] = target.to_bytes(2, 'little')
            self.assertNotIn('Tuner', legacy_hardware(bad, layout))

    def test_internal_dac_without_capture(self) -> None:
        data = (BIOS / 'ATI Radeon 9700 PRO__9700PRO.VBI').read_bytes()
        report = legacy_hardware(data, engine.export_document(data)['bios'])
        self.assertEqual(report['Output encoder'], 'Internal TV DAC')
        self.assertEqual(report['Output clock'], '27 MHz')
        self.assertNotIn('Video decoder', report)

    def test_early_atom_fifth_input(self) -> None:
        data = (BIOS / 'ATI Radeon X1950 XT__X1950XT_sapphire.VBI').read_bytes()
        report = legacy_hardware(data, engine.export_document(data)['bios'])
        self.assertEqual(report['Input 4'], 'S-Video')
        self.assertEqual(report['Tuner'], 'None declared')
        self.assertEqual(report['Output encoder'], 'Built-in encoder')
