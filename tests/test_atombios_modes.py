"""Checks the display modes that Radeation adds to ATOMBIOS images, and the emulator that tests them."""
import contextlib
import io
import os
from pathlib import Path
import random
import re
import tempfile
import unittest

from radeation_cli.__main__ import main
from radeation_cli.atombios.compiler import emulator, modes
from radeation_cli.atombios.compiler.source import _Compiler, compile_source, write
from radeation_cli.binary import BiosError, Image
from radeation_cli.combios.compiler import emulator as combios
from radeation_cli.combios.compiler.source import loaded_size
from radeation_cli.rabit_integrity import _Rom, normalize

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
HD5870, X1950, FULL = 'HD5870.Asus.1024.090914.rom', 'X1950Pro.Asus.256.060831.rom', 'HD3850.RV670msi_V112.rom'
# Both kinds of timing tables and display registers, and images with and without free space. The emulator only gets the first three.
IMAGES = HD5870, 'X700.Asus.128.050201.rom', X1950, FULL, 'HD2600XT.RV630_sapphire_agp.rom', 'HD6970.ATI.2048.101124.rom'


class FixtureTests(unittest.TestCase):
    def image(self, name: str) -> bytes:
        path = FIXTURES / name
        if not path.is_file():
            self.skipTest(f'{name} unavailable')
        return path.read_bytes()


def rows(data: bytes) -> tuple[list[dict[str, int]], list[dict[str, int]]]:
    """Return the timings, and the VBE modes that use them."""
    source = modes._Source(data)
    revision = source.values(modes.ROWS, 'revision')[0]
    return source.rows(modes.ROWS, len(modes.TIMINGS[revision])), source.rows(modes.LUT, 3)


class ImageTests(FixtureTests):
    def test_tables(self) -> None:
        for name in IMAGES:
            with self.subTest(name=name):
                data = self.image(name)
                result, notes = modes.add_modes(data, [modes.parse_mode('1920x1080')], [8, 32])
                rom = _Rom(result)
                self.assertEqual(sum(result[:rom.size]) % 256, 0)
                self.assertEqual('grew' in ' '.join(notes), len(result) != len(data))
                self.assertIn(' moved from ', ' '.join(notes))
                (old_timings, old_lut), (timings, lut) = rows(data), rows(result)
                self.assertEqual((len(timings), len(lut)), (len(old_timings) + 1, len(old_lut) + 2))
                timing = next(row for row in timings if row not in old_timings)
                self.assertEqual((timing['h_active'], timing['v_active'], timing['pixel_clock']), (1920, 1080, 14850))
                self.assertEqual([row for row in lut if row not in old_lut],
                                 [dict(vbe_mode=0x1f0 + digit, depth=depth, timing_mode=0xf0) for digit, depth in ((3, 2), (6, 10))])
                self.assertEqual([[row for row in new if row in old] for new, old in ((timings, old_timings), (lut, old_lut))], [old_timings, old_lut])
                write(result)  # It raises an error if the source does not compile to the same bytes.

    def test_tables_move_together(self) -> None:
        """Without enough free space in one piece, the small gaps between the tables become one."""
        data = self.image('ATI Radeon HD 5870 (PCIe) (2010-03-28) (XFX).bin')
        self.assertNotIn('\nfree ', write(data))
        result, _ = modes.add_modes(data, [modes.parse_mode('1920x1080')], [])
        tables = [[table for table in Image(image).tables if table['name'] not in (modes.ROWS, modes.LUT)] for image in (data, result)]
        old, new = ([image[table['offset']:table['offset'] + table['size']] for table in found] for image, found in zip((data, result), tables))
        self.assertEqual(old, new)
        self.assertNotEqual(*([table['offset'] for table in found] for found in tables))
        self.assertEqual(result[loaded_size(data):], data[loaded_size(data):])  # The image for UEFI
        self.assertEqual(len(rows(result)[1]), len(rows(data)[1]) + 4)

    def test_modes_can_follow_later(self) -> None:
        data = self.image(X1950)
        for mode in ('1280x720', '1360x768', '1920x1080'):
            data, _ = modes.add_modes(data, [modes.parse_mode(mode)], [32])
        self.assertEqual([row['vbe_mode'] for row in rows(data)[1]][-3:], [0x1f6, 0x1a6, 0x1fe])

    def test_example_in_the_docs(self) -> None:
        """The manual steps in docs/atombios.md give the same image as add_modes."""
        data = self.image(HD5870)
        timing, row = re.findall(r'(?ms)^   ```c\n(.*?)^   ```', (ROOT / 'docs/atombios.md').read_text())
        source = write(data)
        for name, lines in ((modes.ROWS, timing), (modes.LUT, row)):
            end = source.index('\n}\n', source.index(f'\ntable {name} @ ')) + 1
            source = source[:end] + lines + source[end:]
        for place, count in (('0xa', 0x26), ('0x1e', 0x35)):
            old = f'  si = u16 ds:[si+{place}];\n  si += 4;\n  cx = {count:#x};\n'
            self.assertEqual(source.count(old), 1)
            source = source.replace(old, old.replace(f'{count:#x};', f'{count + 1:#x};'))
        self.assertEqual(compile_source(source)[0], modes.add_modes(data, [modes.parse_mode('1920x1080')], [32])[0])

    def test_limit_of_digital_panels(self) -> None:
        data = self.image(X1950)
        self.assertIn('if (ax <= 0x34bc) goto', write(data))
        result, notes = modes.add_modes(data, [modes.parse_mode('1920x1080')], [32])
        self.assertIn('The limit is now 165 MHz', ' '.join(notes))
        self.assertIn('if (ax <= 0x4074) goto', write(result))
        result, notes = modes.add_modes(data, [modes.parse_mode('1280x720')], [32])
        self.assertNotIn('The limit is now', ' '.join(notes))
        self.assertIn('if (ax <= 0x34bc) goto', write(result))

    def test_impossible_modes(self) -> None:
        data = self.image(HD5870)
        for name, mode, depths, message in ((HD5870, '1280x1024', [], 'already has 1280x1024'), (HD5870, '2048x1536@120', [], 'the card can do 400 MHz'),
                                            (HD5870, '1920x1080', [15, 24], 'no modes with 24 bpp'),
                                            ('HD7970.XFX.3072.120715.rom', '1920x1080', [], 'already makes VBE modes with the native resolution')):
            with self.subTest(name=name, mode=mode), self.assertRaisesRegex(BiosError, message):
                modes.add_modes(self.image(name), [modes.parse_mode(mode)], depths)
        with self.assertRaisesRegex(BiosError, 'no free mode number'):
            modes.add_modes(data, [modes.parse_mode(f'{width}x720') for width in range(1000, 1064, 8)], [32])
        with self.assertRaisesRegex(BiosError, 'between 640x350 and 2048x1536'):
            modes.parse_mode('3840x2160')
        with self.assertRaisesRegex(BiosError, 'color depths are 8, 15, 16, 32'):
            modes.parse_depths('24')

    def test_without_unicorn(self) -> None:
        data, found = self.image(HD5870), combios.Uc
        combios.Uc = None
        try:
            with self.assertRaisesRegex(BiosError, 'pip install unicorn'):
                emulator.compare(data, data)
        finally:
            combios.Uc = found


@unittest.skipIf(combios.Uc is None, 'Unicorn required')
class EmulatorTests(FixtureTests):
    def test_new_modes(self) -> None:
        wanted = [modes.parse_mode('1920x1080'), modes.parse_mode('1600x900@75')]
        for name in IMAGES[:3]:
            with self.subTest(name=name):
                data = self.image(name)
                result, _ = modes.add_modes(data, wanted, [8, 32])
                report = modes.check_modes(data, result, wanted, [8, 32])
                self.assertEqual(report.problems, [])
                self.assertEqual(len(report.timings), 4)

    def test_crossfire_master(self) -> None:
        """The BIOS talks to a chip on the card, and to the monitor behind it, over two pins that it switches itself."""
        data, wanted = self.image('X1800CrossFire.Sapphire.512.051110.rom'), [modes.parse_mode('1920x1080')]
        result, _ = modes.add_modes(data, wanted, [16])
        report = modes.check_modes(data, result, wanted, [16])
        self.assertEqual(report.problems, [])
        self.assertIn('56 old VBE modes', ' '.join(report.passed))
        self.assertIn('16 bpp, on a digital panel of this size', ' '.join(report.passed))

    def test_newest_images_start(self) -> None:
        for name in ('HD7970.XFX.3072.120715.rom', 'RX480.MSI.8192.161128_1.rom'):
            with self.subTest(name=name):
                data = self.image(name)
                self.assertEqual(emulator.compare(data, data).problems, [])

    def test_problems_are_found(self) -> None:
        data = self.image(X1950)
        wanted = [modes.parse_mode('1920x1080')]
        result, _ = modes.add_modes(data, wanted, [32])
        source, added = write(data), write(result)

        def problems(text: str, start: int, old: str, new: str) -> str:
            at = text.index(old, start)
            changed, _ = compile_source(text[:at] + new + text[at + len(old):])
            return '\n'.join((modes.check_modes(data, changed, wanted, [32]) if text is added else emulator.compare(data, changed)).problems)

        for command, old, new, message in (('ASIC_Init', '  ClockSource();\n', '  REG[0x1234] = 0x1;\n', 'Startup writes other register values'),
                                           ('ASIC_Init', '  ClockSource();\n', 'stuck:\n  delay_ms(0x1);\n  goto stuck;\n', 'Startup fails'),
                                           ('SetPixelClock', '  set_port_ati(0x0);\n', '  REG[0x1234] = 0x1;\n', 'These modes are different')):
            with self.subTest(command=command, new=new):
                self.assertIn(message, problems(source, source.index(f'\ncommand {command} '), old, old + new))
        row = added.rindex('  u16 h_total', 0, added.index('  u8 mode = 0xf0;'))
        for old, new, message in (('h_sync_width = 0x0030', 'h_sync_width = 0x0000', 'the sync pulse is missing'),
                                  ('h_sync_width = 0x0030', 'h_sync_width = 0x0038', 'has h_sync_width 56 instead of 48'),
                                  ('pixel_clock = 0x3a02', 'pixel_clock = 0x2010', 'it runs at 33')):
            with self.subTest(new=new):
                self.assertIn(message, problems(added, row, old, new))

    def test_wrong_image_data_is_found(self) -> None:
        data = self.image(X1950)
        pci = int.from_bytes(data[0x18:0x1a], 'little')
        changed = bytearray(data)
        changed[-2] ^= 1
        self.assertRegex(' '.join(emulator.compare(data, bytes(changed)).problems), 'checksum is wrong')
        changed = bytearray(data)
        changed[pci + 6] ^= 1
        self.assertRegex(' '.join(emulator.compare(data, normalize(bytes(changed))).problems), 'another device ID')
        changed = bytearray(data)
        changed[_Rom(data).crc] ^= 1
        changed[0x21] = changed[0x21] - sum(changed[:_Rom(data).size]) & 255
        self.assertIn('The integrity data does not match the image', emulator.compare(data, bytes(changed)).problems)

    def test_parts_can_move(self) -> None:
        """Move many parts without a change and wipe their old places. A missed address then changes what the BIOS does."""
        class Moving(_Compiler):
            chosen = ()

            def pack(self, moved: list) -> bool:
                return False

            def layout(self) -> list:
                for item in list(self.items):
                    if item.kind == kind == 'data' and item in self.items:
                        self.join(item)
                parts = [item for item in self.items if item.kind == kind and item.address and item.address >= 0x70 and item.name in self.used
                         and not item.name.startswith(('rom_header', 'pci_data', 'atom_header', 'crc_block')) and not self.unnamed(item)]
                random.Random(1).shuffle(parts)
                self.items.sort(key=lambda item: -self.slots.get(item.name, 0))
                space = sum(self.slots[item.name] for item in self.items if item.kind == 'free') // 2
                chosen = []
                for item in parts:
                    if kind in self.reused or 3 <= self.slots[item.name] < space:
                        space -= self.slots[item.name] * (kind not in self.reused)
                        chosen.append(item)
                        self._move(item)
                self.chosen = chosen
                return chosen + [item for item in super().layout() if item not in chosen]

            def place(self, moved: list) -> None:
                super().place([*self.chosen, *(item for item in moved if item not in self.chosen)])

        data = self.image(X1950)
        for kind in ('command', 'table', 'code', 'data'):
            with self.subTest(kind=kind):
                compiler = Moving(write(data))
                result = compiler.compile()
                changed = sum(compiler.placed[item.name] != item.address for item in compiler.chosen)
                self.assertGreaterEqual(changed, 5)
                self.assertEqual(emulator.compare(data, result).problems, [])

    def test_command_line(self) -> None:
        self.image(X1950)
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()):
            rom, original = str(Path(folder, 'new.rom')), str(FIXTURES / X1950)
            self.assertEqual(main(['atombios', 'add-mode', original, rom, '1920x1080', '--depths', '32']), 0)
            self.assertIn('1920x1080 at 60.00 Hz, 148.50 MHz, 32 bpp', output.getvalue())
            self.assertEqual(main(['atombios', 'test', rom, original]), 1)
            self.assertIn('VBE modes are missing: 0x1f6', output.getvalue())
            self.assertEqual(main(['atombios', 'add-mode', original, rom, '1440x900']), 1)
            self.assertEqual(main(['atombios', 'add-mode', original, rom, '1440x900', '--force', '--untested']), 0)


if __name__ == '__main__':
    unittest.main()
