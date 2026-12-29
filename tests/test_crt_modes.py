"""CRT mode tables of Radeon COMBIOS cards."""
import unittest
from pathlib import Path

from radeation_cli.combios import scripts as combios
from radeation_cli import engine
from radeation_cli.binary import BiosError

BIOS = Path(__file__).resolve().parents[1] / 'bios'
# Name, records, lowest and highest pixel clock.
ROMS = (('ATI Radeon 7200__radeon7200_155-155mhz.VBI', 30, 1000, 35000),
        ('ATI.8500LE.64.Hynix36_020426.rom', 29, 1250, 35000),
        ('R9700.R300.021024.rom', 30, 1250, 40000),
        ('ATI Radeon X300 SE__X300SE_371-392mhz.VBI', 25, 1250, 40000),
        ('X550.RV370.256.050809.rom', 30, 1250, 40000),
        ('ATI Radeon X550__ATI Radeon X550.rom', 30, 1250, 40000))
MODE = 'display.modes.15.'  # 1024x768 at 75 Hz


def fields(data: bytes) -> dict[str, dict]:
    return {field['path']: field for field in engine.export_document(data)['fields']}


def edit(data: bytes, values: dict[str, int]) -> bytes:
    document = engine.export_document(data)
    for field in document['fields']:
        field['value'] = values.get(field['path'], field['value'])
    return engine.import_document(document)


class RadeonModeTests(unittest.TestCase):
    def test_edit_each_bios(self) -> None:
        values = {MODE + key: value for key, value in dict(
            h_total=1344, h_sync_start=1048, h_sync_width=136, v_total=806, v_sync_start=771, v_syncwidth=6,
            pixclk=8125, hsync_polarity=1, vsync_polarity=1).items()}
        for name, count, low, high in ROMS:
            with self.subTest(name):
                data = (BIOS / name).read_bytes()
                found = fields(data)
                self.assertEqual(sum(path.endswith('.mode_num') and path.startswith('display.modes.') for path in found), count)
                self.assertEqual([found[MODE + key]['value'] for key in ('h_active', 'v_active', 'h_total', 'v_total', 'pixclk')],
                                 [1024, 768, 1312, 800, 7875])
                self.assertEqual((found[MODE + 'pixclk']['minimum'], found[MODE + 'pixclk']['maximum']), (low, high))
                output = edit(data, values)
                changed = fields(output)
                self.assertEqual({path: changed[path]['value'] for path in values}, values)
                self.assertEqual({path for path in found if found[path]['value'] != changed[path]['value']}, set(values))
                # Saving can replace the integrity digest. The rest returns to the original.
                restored = edit(output, {path: found[path]['value'] for path in values})
                start = engine.export_document(data)['bios']['integrity']
                self.assertEqual((restored[:start], restored[start + 64:]), (data[:start], data[start + 64:]))
                for value in (low - 1, high + 1):
                    with self.assertRaisesRegex(BiosError, MODE + 'pixclk'):
                        edit(data, {MODE + 'pixclk': value})

    def test_edit_keeps_the_native_code_profile(self) -> None:
        for name, profile in (('R9700.R300.021024.rom', 'R300'), ('X550.RV370.256.050809.rom', 'RV370')):
            with self.subTest(name):
                output = edit((BIOS / name).read_bytes(), {MODE + 'v_total': 806})
                self.assertEqual(combios.native_profile(output), profile)

    def test_400x600_record_is_unused(self) -> None:
        data = (BIOS / 'R9700.R300.021024.rom').read_bytes()
        self.assertEqual(fields(data)['display.modes.25.mode_num']['value'], 0xe5)
        with self.assertRaisesRegex(BiosError, 'read-only'):
            edit(data, {'display.modes.25.pixclk': 2100})


if __name__ == '__main__':
    unittest.main()
