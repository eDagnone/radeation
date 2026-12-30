"""Checks the display modes that Radeation adds to COMBIOS images, and the emulator that tests them."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest

from radeation_cli.__main__ import main
from radeation_cli.binary import BiosError
from radeation_cli.combios import emulator, modes
from radeation_cli.combios.decompile import decompile
from radeation_cli.combios.source import compile_source, write

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
R9700 = 'R9700.R300.021024.rom'
# Different generations, code for the table size, and free space.
IMAGES = (R9700, 'X550.RV370.256.050809.rom', 'ATI Radeon 7200__64seddr.rom', 'ATI Radeon 7500__7500_ntsc.rom',
          'ATI Radeon VE__ve32ddr.rom', 'ATI Radeon 8500__8500_vivo.bin', 'ATI Radeon 9600 SE__9600SE.bin',
          'ATI Mobility Radeon X600__ThinkPad_T43-R52.bin')


class TimingTests(unittest.TestCase):
    def test_standard_timings_match_the_formula(self) -> None:
        for size in ((1280, 800), (1440, 900), (1680, 1050)):
            self.assertEqual(modes._cvt(*size, 60), modes.STANDARD[*size, 60])
        self.assertEqual(modes._cvt(1920, 1200, 60, reduced=True), modes.STANDARD[1920, 1200, 60])

    def test_calculated_timings(self) -> None:
        for text in ('640x360', '1024x576', '1152x864@75', '1600x900@75', '1920x1200@75', '2040x1536@60'):
            mode = modes.parse_mode(text)
            self.assertAlmostEqual(mode.rate, mode.refresh, delta=.5)
            self.assertLess(mode.width, mode.h_sync_start)
            self.assertLess(mode.h_sync_start + mode.h_sync_width, mode.h_total)
            self.assertLess(mode.v_sync_start + mode.v_sync_width, mode.v_total)
            self.assertFalse((mode.h_total | mode.h_sync_start | mode.h_sync_width) % 8)
        self.assertGreater(modes.timing(1600, 1200, 85).clock, modes.DVI_CLOCK)

    def test_errors(self) -> None:
        for text, message in (('1080p', 'is not a mode'), ('1366x768', 'multiple of 8, such as 1360'), ('2560x1440', 'has to be between'),
                              ('1920x1080@30', 'refresh rate')):
            with self.assertRaisesRegex(BiosError, message):
                modes.parse_mode(text)
        with self.assertRaisesRegex(BiosError, 'color depths are 8, 15'):
            modes.parse_depths('8,30')


class ImageTests(unittest.TestCase):
    def image(self, name: str) -> bytes:
        path = FIXTURES / name
        if not path.is_file():
            self.skipTest(f'{name} unavailable')
        return path.read_bytes()

    def test_tables(self) -> None:
        for name in IMAGES:
            with self.subTest(name=name):
                data = self.image(name)
                result, notes = modes.add_modes(data, [modes.parse_mode('1920x1080')], [8, 32])
                self.assertEqual(sum(result[:result[2] * 512]) % 256, 0)
                self.assertEqual('grew' in ' '.join(notes), len(result) != len(data))
                old, new = ({table['name']: table['fields'] for table in decompile(image)['tables']} for image in (data, result))
                rows = [[field['value'] for field in new['vbe_modes'] if field['name'] == column] for column in ('columns', 'depth')]
                self.assertEqual([row[-2:] for row in rows], [[240, 240], [2, 6]])
                # The BIOS finds the current mode by this byte.
                controls = [field['value'] & 0xff for field in new['vbe_modes'] if field['name'] == 'controls']
                self.assertEqual([controls.count(value) for value in controls[-2:]], [1, 1])
                size = len(old['vbe_modes']) - 1
                self.assertEqual([field['value'] for field in new['vbe_modes'][:size]], [field['value'] for field in old['vbe_modes'][:size]])
                self.assertEqual(compile_source(write(result))[0], result)

    def test_impossible_modes(self) -> None:
        data = self.image(R9700)
        with self.assertRaisesRegex(BiosError, 'already has 1280x1024'):
            modes.add_modes(data, [modes.parse_mode('1280x1024')])
        with self.assertRaisesRegex(BiosError, 'the card can do 400 MHz'):
            modes.add_modes(data, [modes.parse_mode('2040x1536@120')])
        with self.assertRaisesRegex(BiosError, 'no free mode number'):
            modes.add_modes(data, [modes.parse_mode(f'{width}x720') for width in range(1000, 1048, 8)], [8])

    def test_without_unicorn(self) -> None:
        data, found = self.image(R9700), emulator.Uc
        emulator.Uc = None
        try:
            with self.assertRaisesRegex(BiosError, 'pip install unicorn'):
                emulator.compare(data, data)
        finally:
            emulator.Uc = found


@unittest.skipIf(emulator.Uc is None, 'Unicorn required')
class EmulatorTests(ImageTests):
    test_tables = test_impossible_modes = test_without_unicorn = None

    def test_new_modes(self) -> None:
        wanted = [modes.parse_mode('1920x1080'), modes.parse_mode('1600x900@75')]
        for name in IMAGES:
            with self.subTest(name=name):
                data = self.image(name)
                result, _ = modes.add_modes(data, wanted, [8, 32])
                report = modes.check_modes(data, result, wanted)
                self.assertEqual(report.problems, [])
                self.assertEqual(len(report.timings), 4)

    def test_problems_are_found(self) -> None:
        data = self.image(R9700)
        source = write(data)

        def problems(old: str, new: str, text: str = source) -> str:
            self.assertEqual(text.count(old), 1)
            return '\n'.join(emulator.compare(data, compile_source(text.replace(old, new))[0]).problems)

        self.assertIn('Startup writes other register values', problems('pll[SCLK_MORE_CNTL] = 0x00000707;', 'pll[SCLK_MORE_CNTL] = 0x00000700;'))
        stuck = '\nstuck:\n  goto stuck;\n'
        self.assertIn('Several VBE modes crash', problems('code sub_0a6e @ 0x0a6e {\n', 'code sub_0a6e @ 0x0a6e {' + stuck))
        routine = next(line for line in reversed(source[:source.index('// run_pll_script(pll_init)')].splitlines())
                       if line.startswith('code '))
        self.assertIn('Startup fails: it does not end', problems(routine + '\n', routine + stuck))
        # Without the new size of the table, the BIOS does not find the timing.
        result, _ = modes.add_modes(data, [modes.parse_mode('1920x1080')], [8])
        self.assertIn('New VBE mode 0x1d2: the BIOS says', problems('  bx = 0x1d1;\n', '  bx = 0x1c2;\n', write(result)))

    def test_command_line(self) -> None:
        self.image(R9700)
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()):
            rom, original = str(Path(folder, 'new.rom')), str(FIXTURES / R9700)
            self.assertEqual(main(['combios', 'add-mode', original, rom, '1920x1080', '--depths', '32']), 0)
            self.assertIn('1920x1080 at 60.00 Hz, 148.50 MHz, 32 bpp, also on a digital panel', output.getvalue())
            self.assertEqual(main(['combios', 'test', original, rom]), 0)
            self.assertEqual(main(['combios', 'test', rom, original]), 1)
            self.assertIn('VBE modes are missing: 0x1d6', output.getvalue())
            self.assertEqual(main(['combios', 'add-mode', original, rom, '1440x900']), 1)
            self.assertEqual(main(['combios', 'add-mode', original, rom, '1440x900', '--force', '--untested']), 0)


if __name__ == '__main__':
    unittest.main()
