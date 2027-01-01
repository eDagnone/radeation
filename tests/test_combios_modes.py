"""Checks the display modes that Radeation adds to COMBIOS images, and the emulator that tests them."""
import contextlib
import io
import os
from pathlib import Path
import random
import re
import tempfile
import unittest

from radeation_cli.__main__ import main
from radeation_cli.binary import BiosError
from radeation_cli.combios.compiler import emulator, modes
from radeation_cli.combios.compiler.source import Compiler, compile_source, write
from radeation_cli.combios.decompile import decompile
from radeation_cli.compiler import emulator as common
from radeation_cli.compiler.modes import timing
from radeation_cli.compiler.source import loaded_size
from radeation_cli.rabit_integrity import normalize

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
R9700 = 'R9700.R300.021024.rom'
# Different generations, code for the table size, and free space. The emulator only gets the first four, because it is slow.
IMAGES = (R9700, 'ATI Radeon 7200__64seddr.rom', 'ATI Radeon 8500__8500_vivo.bin', 'ATI Mobility Radeon X600__ThinkPad_T43-R52.bin',
          'X550.RV370.256.050809.rom', 'ATI Radeon 7500__7500_ntsc.rom', 'ATI Radeon VE__ve32ddr.rom',
          'ATI Radeon 9600 SE__9600SE.bin')


class TimingTests(unittest.TestCase):
    def test_standard_timings_match_the_formula(self) -> None:
        for text, *timing in (('1280x800', 8350, 1680, 1352, 128, 831, 803, 6, '-+'), ('1680x1050', 14625, 2240, 1784, 176, 1089, 1053, 6, '-+'),
                              ('1920x1200', 15400, 2080, 1968, 32, 1235, 1203, 6, '+-')):
            self.assertEqual(list(vars(modes.parse_mode(text)).values())[3:], timing)

    def test_calculated_timings(self) -> None:
        for text in ('640x360', '1024x576', '1152x864@75', '1600x900@75', '1920x1200@75', '2040x1536@60'):
            mode = modes.parse_mode(text)
            self.assertAlmostEqual(mode.rate, mode.refresh, delta=.5)
            self.assertLess(mode.width, mode.h_sync_start)
            self.assertLess(mode.h_sync_start + mode.h_sync_width, mode.h_total)
            self.assertLess(mode.v_sync_start + mode.v_sync_width, mode.v_total)
            self.assertFalse((mode.h_total | mode.h_sync_start | mode.h_sync_width) % 8)
        self.assertGreater(timing(1600, 1200, 85).clock, modes.DVI_CLOCK)

    def test_errors(self) -> None:
        for text, message in (('1080p', 'is not a mode'), ('1366x768', 'multiple of 8, such as 1360'), ('2560x1440', 'has to be between'),
                              ('1920x1080@30', 'refresh rate')):
            with self.assertRaisesRegex(BiosError, message):
                modes.parse_mode(text)
        with self.assertRaisesRegex(BiosError, 'color depths are 8, 15'):
            modes.parse_depths('8,30')


class FixtureTests(unittest.TestCase):
    def image(self, name: str) -> bytes:
        path = FIXTURES / name
        if not path.is_file():
            self.skipTest(f'{name} unavailable')
        return path.read_bytes()


class ImageTests(FixtureTests):
    def test_tables(self) -> None:
        for name in IMAGES:
            with self.subTest(name=name):
                data = self.image(name)
                result, notes = modes.add_modes(data, [modes.parse_mode('1920x1080')], [8, 32])
                self.assertEqual(sum(result[:result[2] * 512]) % 256, 0)
                self.assertEqual('grew' in ' '.join(notes), len(result) != len(data))
                self.assertIn(' moved from ', ' '.join(notes))
                old, new = ({table['name']: table['fields'] for table in decompile(image)['tables']} for image in (data, result))
                rows = [[field['value'] for field in new['vbe_modes'] if field['name'] == column] for column in ('columns', 'depth')]
                self.assertEqual([row[-2:] for row in rows], [[240, 240], [2, 6]])
                # The BIOS finds the current mode by this byte.
                controls = [field['value'] & 0xff for field in new['vbe_modes'] if field['name'] == 'controls']
                self.assertEqual([controls.count(value) for value in controls[-2:]], [1, 1])
                size = len(old['vbe_modes']) - 1
                self.assertEqual([field['value'] for field in new['vbe_modes'][:size]], [field['value'] for field in old['vbe_modes'][:size]])
                write(result)  # It raises an error if the source does not compile to the same bytes.

    def test_modes_can_follow_later(self) -> None:
        data = self.image(R9700)
        for mode in ('1280x720', '1360x768', '1920x1080'):  # The third time, a table gets the address 0xd04, which is a register too.
            data, _ = modes.add_modes(data, [modes.parse_mode(mode)], [16, 32] if mode == '1280x720' else [24])
        data, _ = modes.add_modes(self.image('ATI Radeon 7200__64seddr.rom'), [modes.parse_mode('1280x720')], [32])
        modes.add_modes(data, [modes.parse_mode('1360x768')], [24])  # The list of modes now follows another one.

    def test_listed_modes_keep_their_number(self) -> None:
        data = bytearray(self.image(R9700))
        at = int(re.search(r'data mode_list @ (\w+)', write(data))[1], 0)
        data[at:at + 2] = b'\xd6\x01'
        _, notes = modes.add_modes(normalize(bytes(data)), [modes.parse_mode('1920x1080')], [32])
        self.assertIn('0x1e6', notes[0])

    def test_growth_ends_at_64_kb(self) -> None:
        data = bytearray(self.image(R9700))
        used, pci = int(re.search(r'free \w+ @ (\w+)', write(data))[1], 0), int.from_bytes(data[0x18:0x1a], 'little')
        data = data[:used] + random.Random(1).randbytes(0xf800 - used)
        data[2] = data[pci + 16] = 0x7c
        result, notes = modes.add_modes(normalize(bytes(data)), [modes.parse_mode('1920x1080')], [32])
        self.assertEqual((len(result), loaded_size(result)), (0x10000, 0x10000))
        self.assertIn('grew to 64 KB', notes[-1])

    def test_impossible_modes(self) -> None:
        data = self.image(R9700)
        with self.assertRaisesRegex(BiosError, 'already has 1280x1024'):
            modes.add_modes(data, [modes.parse_mode('1280x1024')])
        with self.assertRaisesRegex(BiosError, 'the card can do 400 MHz'):
            modes.add_modes(data, [modes.parse_mode('2040x1536@120')])
        with self.assertRaisesRegex(BiosError, 'no free mode number'):
            modes.add_modes(data, [modes.parse_mode(f'{width}x720') for width in range(1000, 1048, 8)], [8])

    def test_without_unicorn(self) -> None:
        data, found = self.image(R9700), common.Uc
        common.Uc = None
        try:
            with self.assertRaisesRegex(BiosError, 'pip install unicorn'):
                emulator.compare(data, data)
        finally:
            common.Uc = found


@unittest.skipIf(common.Uc is None, 'Unicorn required')
class EmulatorTests(FixtureTests):
    def test_new_modes(self) -> None:
        wanted = [modes.parse_mode('1920x1080'), modes.parse_mode('1600x900@75')]
        for name in IMAGES[:4]:
            with self.subTest(name=name):
                data = self.image(name)
                result, _ = modes.add_modes(data, wanted, [8, 32])
                report = modes.check_modes(data, result, wanted, [8, 32])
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
        self.assertIn('These modes no longer work: 0x6a', problems('L_516b:\n  ah ^= ah;\n', 'L_516b:\n  ah = 1;\n'))
        self.assertIn('These modes are different: 0x6a', problems('L_516b:\n', 'L_516b:\n  u16 es:[di+0x10] <<= 1;\n'))  # The answer only
        self.assertIn('leaves other data in the screen memory', problems('  if (ch & 0x80) goto L_5256;\n', '  goto L_5256;\n'))
        for text in ('01.00 changed', '01.00' + 'x' * 240):
            self.assertRegex(problems('01.00\\u0000', text + '\\u0000'), 'The VBE .* texts are different|longer than the 512 bytes')
        port = re.search(r'  al = 5;\n(?:  .*\n){0,3}?  out\(dx, al\);  // u8 port\[0x3c2\].*\n|  dx = 0x3c2;\n  al = 5;\n', source)
        self.assertIn('Startup writes other register values', problems(port[0], port[0].replace('al = 5', 'al = 7')))

    def test_wrong_image_data_is_found(self) -> None:
        data = self.image(R9700)
        pci = int.from_bytes(data[0x18:0x1a], 'little')
        for at, value, message in ((len(data) - 2, data[-2] ^ 1, 'checksum is wrong'), (0, 0, 'does not start with 55 AA'),
                                   (2, 0x80, 'has 0x10000 bytes, but the file'), (pci, 0, 'PCI data structure is missing'),
                                   (pci + 16, 0x60, 'The checksum is wrong.*sizes in rom_header and pci_data are different')):
            changed = bytearray(data)
            changed[at] = value
            self.assertRegex(' '.join(emulator.compare(data, bytes(changed)).problems), message)
        for at, value, message in ((pci + 10, 0, 'another device ID, class, length or code type'), (pci + 6, data[pci + 6] ^ 1, 'another device ID'),
                                   (pci + 20, 3, 'code type')):
            changed = bytearray(data)
            changed[at] = value
            self.assertRegex(' '.join(emulator.compare(data, normalize(bytes(changed))).problems), message)
        self.assertIn('does not start', emulator.compare(data, b'\x55\xaa').problems[0])
        changed = bytearray(normalize(data))
        self.assertEqual(emulator.compare(data, bytes(changed)).problems, [])
        crc = int.from_bytes(data[(header := int.from_bytes(data[0x48:0x4a], 'little')) + 14:header + 16], 'little')
        changed[crc] ^= 1
        changed[-1] = changed[-1] - sum(changed) & 255
        self.assertEqual(emulator.compare(data, bytes(changed)).problems, ['The integrity data does not match the image'])

    def test_wrong_new_modes_are_found(self) -> None:
        data, wanted = self.image(R9700), [modes.parse_mode('1920x1080')]
        source = write(modes.add_modes(data, wanted, [32])[0])
        row, timing = source.index('u16 vbe_mode = 0x01d6;'), source.index('u8 mode = 0xeb;')
        for start, old, new, message in ((timing, 'h_sync_width = 0x06', 'h_sync_width = 0', 'the sync pulse is missing'),
                                         (timing, 'h_sync_width = 0x06', 'h_sync_width = 0x07', 'has h_sync_width 56 instead of 48'),
                                         (timing, 'v_sync_width = 0x05', 'v_sync_width = 0x85', r'has polarity \+- instead of \+\+'),
                                         (timing, 'pixel_clock = 0x3a02', 'pixel_clock = 0x2010', 'it runs at 33'),
                                         (row, 'depth = 0x06', 'depth = 0x02', '1920x1080 with 32 bpp is missing'),
                                         (0, 'L_516b:\n', 'L_516b:\n  u16 es:[di+0x10] <<= 1;\n', 'bytes for programs, but 1920 pixels'),
                                         (0, 'L_516b:\n', 'L_516b:\n  u32 es:[di+0x28] = 0;\n', 'mode 0x1d6: the BIOS gives a wrong address'),
                                         (0, 'L_516b:\n', 'L_516b:\n  u8 es:[di+0x20] = 0;\n', 'mode 0x1d6: the BIOS describes other colors')):
            with self.subTest(new=new):
                at = source.index(old, start)
                changed, _ = compile_source(source[:at] + new + source[at + len(old):])
                self.assertRegex(' '.join(modes.check_modes(data, changed, wanted, [32]).problems), message)

    def test_refused_modes_are_not_counted(self) -> None:
        data = self.image('X550.RV370.256.050809.rom')
        report = emulator.compare(data, data)
        self.assertEqual(report.problems, [])
        self.assertIn('0x109, 0x10a, 0x130', report.unchecked[0])
        self.assertTrue(report.passed[-1].startswith('53 old VBE modes'))

    def test_parts_can_move(self) -> None:
        """Move many parts without a change and wipe their old places. A missed address then changes what the BIOS does."""
        class Moving(Compiler):
            def layout(self) -> list:
                fixed = [int.from_bytes(data[at:at + 2], 'little') for at in (0x18, 0x48, 0x118)]
                parts = [item for item in self.items if (item.kind == 'code') == code and item.kind != 'free' and item.address >= 0x70
                         and 3 <= self.slots[item.name] < 0x1800 and not item.name.startswith(('unused', 'ram_reset', 'mem_config'))
                         and not self.unnamed(item)
                         and not any(item.address <= at < item.address + self.slots[item.name] for at in fixed)]
                random.Random(1).shuffle(parts)
                space = sum(self.slots[item.name] for item in self.items if item.kind == 'free') * 3 // 4
                self.chosen = []
                for item in parts:
                    if self.slots[item.name] < space:
                        space -= self.slots[item.name]
                        self.chosen.append(item)
                        self._move(item)
                return self.chosen + super().layout()

            def place(self, moved: list) -> None:
                super().place(self.chosen + moved)

        data = self.image(R9700)
        for code in (True, False):
            with self.subTest(code=code):
                compiler = Moving(write(data))
                result = compiler.compile()
                self.assertGreater(len(compiler.chosen), 20)
                self.assertEqual(emulator.compare(data, result).problems, [])

    def test_command_line(self) -> None:
        self.image(R9700)
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()):
            rom, original = str(Path(folder, 'new.rom')), str(FIXTURES / R9700)
            self.assertEqual(main(['combios', 'add-mode', original, rom, '1920x1080', '--depths', '32']), 0)
            self.assertIn('1920x1080 at 60.00 Hz, 148.50 MHz, 32 bpp, also on a digital panel', output.getvalue())
            self.assertEqual(main(['combios', 'test', rom, original]), 1)
            self.assertIn('VBE modes are missing: 0x1d6', output.getvalue())
            self.assertEqual(main(['combios', 'add-mode', original, rom, '1440x900']), 1)
            self.assertEqual(main(['combios', 'add-mode', original, rom, '1440x900', '--force', '--untested']), 0)


if __name__ == '__main__':
    unittest.main()
