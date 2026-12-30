"""Checks the COMBIOS source code: the assembler, unchanged images, and edits that move parts of an image."""
from concurrent.futures import ProcessPoolExecutor
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest

from radeation_cli.__main__ import main
from radeation_cli.binary import BiosError
from radeation_cli.combios import scripts as combios, x86
from radeation_cli.combios.decompile import decompile
from radeation_cli.combios.source import compile_source, write
from radeation_cli.rabit_integrity import stored_key

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
R9700, SECURE = 'R9700.R300.021024.rom', 'ATI Radeon 9000 PRO__Herc9000pci.bin'

# 1920x1080 at 60 Hz with 32 bits per pixel, as in docs/combios.md.
MODE_ROW = '''  u16 vbe_mode = 0x01d6;
  u16 controls = 0xa037;
  u8 depth = 0x06;  // 32 bpp
  u8 crtc_mode = 0xeb;  // The row in crtc
  u8 last_row = 0x86;
  u8 columns = 0xf0;  // 1920 pixels
  u8 character_height = 0x08;
'''
TIMING_ROW = '''  u8 mode = 0xeb;
  bytes zeros = 00;
  u8 refresh_mask = 0x80;
  bytes zeros = 00 00 00;
  u8 h_total = 0x12;  // 2200 pixels, with h_high_bits
  u8 h_active = 0xef;  // 1920 pixels
  u8 h_sync_start = 0xfa;
  u8 h_sync_width = 0x06;
  u16 v_total = 0x0464;
  u16 v_active = 0x0437;  // 1080 lines
  u16 v_sync_start = 0x043b;
  u8 v_sync_width = 0x05;
  u8 h_high_bits = 0x01;
  u16 pixel_clock = 0x3a02;  // 148.5 MHz
  bytes borders = 00 00 00 00 00 00 00 00 00 00;
'''


def insert(source: str, part: str, before: str, text: str) -> str:
    """Put text before the last line of a part that starts like `before`."""
    start = source.index(f'\n{part} @ ')
    at = source.rindex('\n' + before, start, source.index('\n}\n', start) + 2) + 1
    return source[:at] + text + source[at:]


def round_trip(path: Path) -> str:
    data = path.read_bytes()
    try:
        combios.discover(data)
    except BiosError:
        return ''
    source = write(data)
    if 'raw(' in source:
        return f'{path.name} has bytes without an instruction'
    result, notes = compile_source(source)
    return 'same' if result == data and not notes else f'{path.name} changed'


class SourceTests(unittest.TestCase):
    def test_assembler(self) -> None:
        for raw in ('b83412', '66b878563412', '2e8b440e', '2e8087ff0010', 'f3a4', '0fb7d8', 'c1e804', '8bc3', '38e0', '50', 'cd10'):
            with self.subTest(raw=raw):
                self.assertEqual(x86.assemble(x86.decode(bytes.fromhex(raw), 0))[0].hex(), raw)

    def compile(self, body: str) -> tuple[bytes, list[str]]:
        head = 'size 0x400;\ndata head @ 0 { \n'.replace(' \n', '\n')
        return compile_source(f'{head}  bytes data = 55 aa 02;\n}}\n{body}')

    def test_errors_name_the_line(self) -> None:
        for body, message in (('code a @ 0x20 {\n  ax = &nothing;\n}\n', 'line 6: nothing has the name nothing'),
                              ('code a @ 0x20 {\n  goto nowhere;\n}\n', 'line 6: nothing has the name nowhere'),
                              ('code a @ 0x20 {\n  ax = 1\n}\n', 'line 6: missing semicolon'),
                              ('code a @ 0x20 {\n  ax = bl;\n}\n', 'line 6: no such instruction'),
                              ('code a @ 0x20 {\n  f(1);\n}\n', 'line 6: f is not an instruction'),
                              ('code a @ 0x20 {\n  ax = 2; {b80100}\n}\n', 'line 6: the bytes {b80100} do not match'),
                              ('code a @ 0x20 {\n  return;\n', 'line 5: a has no end'),
                              ('code a {\n  nop();\n}\n', 'line 5: a has to end with a return'),
                              ('data a @ 0x20 {\n  u8 x = 0x100;\n}\n', 'line 6: 0x100 does not fit into 8 bits'),
                              ('data a @ 0x20 {\n  u8 x = 1;\n}\ndata a @ 0x30 {\n}\n', 'line 8: the name a is used twice'),
                              ('data a {\n  u8 x = 1;\n}\n', 'line 5: a needs 1 bytes, and the largest free space has 0')):
            with self.subTest(body=body), self.assertRaisesRegex(BiosError, message.replace('{', r'\{')):
                self.compile(body)


@unittest.skipUnless((FIXTURES / R9700).is_file(), 'COMBIOS ROM fixtures unavailable')
class CorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = (FIXTURES / R9700).read_bytes()
        cls.source = write(cls.data)

    def test_unchanged_images_stay_the_same(self) -> None:
        with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            results = [result for result in pool.map(round_trip, sorted(filter(Path.is_file, FIXTURES.iterdir()))) if result]
        self.assertEqual(set(results), {'same'})

    def test_new_display_mode(self) -> None:
        source = insert(self.source, 'data mode_list', '  bytes data = ff ff;', '  bytes data = d6 01;\n')
        source = insert(source, 'table vbe_modes', '  u16 end = 0xffff;', MODE_ROW)
        source = insert(source, 'table crtc', '}', TIMING_ROW)
        for register in ('bx', 'dx'):
            self.assertEqual(source.count(f'  {register} = 0x1c2;\n'), 1)
            source = source.replace(f'  {register} = 0x1c2;\n', f'  {register} = 0x1d1;\n')
        result, notes = compile_source(source)
        self.assertEqual((len(result), sum(result) % 256), (len(self.data), 0))
        moved = {note.split()[0] for note in notes if ' moved from ' in note}
        self.assertEqual(moved, {'crtc', 'mode_list', 'vbe_modes'})

        old, new = ({table['name']: table for table in decompile(data)['tables']} for data in (self.data, result))
        self.assertEqual(old.keys(), new.keys())
        for name, added in (('vbe_modes', 7), ('crtc', None)):
            before, after = ([(field['name'], field['value']) for field in tables[name]['fields']] for tables in (old, new))
            size = len(before) - (name == 'vbe_modes')  # The last field marks the end.
            self.assertEqual(after[:size], before[:size])
            self.assertGreater(len(after), len(before))
            if added:
                self.assertEqual(dict(after[size:size + added])['vbe_mode'], 0x1d6)
        self.assertEqual(compile_source(write(result))[0], result)

    def test_longer_routine(self) -> None:
        source = self.source.replace('code sub_0a6e @ 0x0a6e {\n', 'code sub_0a6e @ 0x0a6e {\n  nop();\n')
        result, notes = compile_source(source)
        self.assertIn('sub_0a6e moved from 0x0a6e', notes[0])
        jump = x86.decode(result, 0xa6e)
        self.assertEqual((jump.name, result[jump.target]), ('jmp', 0x90))

    def test_new_routine(self) -> None:
        source = self.source.replace('code sub_0a6e @ 0x0a6e {\n', 'code added {\n  nop();\n  goto sub_0a6e;\n}\n\ncode sub_0a6e @ 0x0a6e {\n')
        result, notes = compile_source(source)
        self.assertIn('added is new, at ', notes[0])
        self.assertEqual(x86.decode(result, int(notes[0].split()[4], 16) + 1).target, 0xa6e)

    def test_integrity_data(self) -> None:
        path = FIXTURES / SECURE
        if not path.is_file():
            self.skipTest(f'{SECURE} unavailable')
        data = path.read_bytes()
        source = write(data)
        start = source.index('\nfree ')
        at = source.index('  fill unused = 0x', start)
        line = source[at:source.index('\n', at)]
        size = int(line.split('* ')[1].rstrip(';'), 0)
        changed = source.replace(line, f'  bytes data = 5a;\n{line.split("*")[0]}* {size - 1:#x};', 1)
        result, _ = compile_source(changed)
        self.assertNotEqual(result, data)
        self.assertEqual(stored_key(result), stored_key(data))
        self.assertIsNotNone(stored_key(data))

    def test_command_line(self) -> None:
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(io.StringIO()) as errors:
            text, rom = Path(folder, 'bios.txt'), Path(folder, 'new.rom')
            self.assertEqual(main(['combios', 'source', str(FIXTURES / R9700), str(text)]), 0)
            self.assertEqual(main(['combios', 'compile', str(text), str(rom)]), 0)
            self.assertEqual(rom.read_bytes(), self.data)
            self.assertEqual(main(['combios', 'compile', str(text), str(rom)]), 1)
            self.assertEqual(main(['combios', 'compile', str(text), str(rom), '--force']), 0)
            self.assertEqual(main(['combios', 'compile', str(text), str(text), '--force']), 1)
            self.assertEqual(text.read_text(), self.source)
            self.assertIn('must be different files', errors.getvalue())


if __name__ == '__main__':
    unittest.main()
