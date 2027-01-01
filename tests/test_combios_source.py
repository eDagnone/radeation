"""Checks the COMBIOS source code: the assembler, unchanged images, and edits that move parts of an image."""
from concurrent.futures import ProcessPoolExecutor
import contextlib
import io
import os
from pathlib import Path
import re
import tempfile
import unittest

from radeation_cli.__main__ import main
from radeation_cli.binary import BiosError
from radeation_cli import x86
from radeation_cli.combios import scripts as combios
from radeation_cli.combios.compiler.source import compile_source, write
from radeation_cli.compiler.source import Symbol, _read_operand, loaded_size
from radeation_cli.combios.decompile import decompile
from radeation_cli.rabit_integrity import normalize, stored_key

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
    """Write an image as source. `write` compiles it again and raises an error if the bytes are different."""
    data = path.read_bytes()
    try:
        combios.discover(data)
    except BiosError:
        return ''
    source = write(data)
    if re.search(r'raw\(\w+\);$', source, re.MULTILINE):  # Bytes after a script have a comment.
        return f'{path.name} has bytes without an instruction'
    return 'same'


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
                              ('data a {\n  u8 x = 1;\n}\n', 'line 5: a needs 1 bytes, and the largest free space has 0'),
                              ('size bad;\n', 'line 5: '), ('unknown 1;\n', 'line 5: unknown option'),
                              ('code a {\n  jcxz();\n}\n', 'line 6: jcxz needs one label'),
                              ('data a {\n  text x = 0;\n}\n', 'line 6: text needs quotation marks'),
                              ('data a {\n  fill x = 0 * 0x10000000;\n}\n', 'line 6: fill needs a byte and a count'),
                              ('free a {\n  fill x = 0 * 1;\n}\n', 'line 5: free space needs an address'),
                              ('code a {\n  ax = u16 cs:[bx-&a];\n  return;\n}\n', 'line 6: an address can only add'),
                              ('code a {\n  ax = u16 cs:[bx+0x12345];\n  return;\n}\n', 'line 6: 0x12345 does not fit'),
                              ('script pll a @ 0x20 {\n  pll[0] = 1;\n  return;\n}\n', r"line 6: the BIOS would read 'pll\[0\] = 1' as another"),
                              ('script mmio a @ 0x20 {\n  mmio[0] = 1;\n  return;\n}\n', 'line 6: the BIOS would read'),
                              ('script mmio a @ 0x20 {\n  command(0x50, 1);\n  return;\n}\n', 'line 6: the BIOS would read'),
                              ('script mc_records a @ 0x20 {\n  mc[0xff] = 1;\n  return;\n}\n', 'line 6: unknown command'),
                              ('script pll a @ 0x20 {\n  command(1, 2);\n  return;\n}\n', 'line 6: command has a wrong number'),
                              ('script mmio a @ 0x20 {\n  delay(0x10001);\n  return;\n}\n', 'line 6: 0x10001 is too large'),
                              ('script pll_records a @ 0x20 {\n  raw(ff);\n  return;\n}\n', 'line 6: raw bytes can only follow'),
                              ('code a @ 0x20 {\n  cs = ax;\n  return;\n}\n', 'line 6: no such instruction'),
                              ('code a @ 0x20 {\n  movsb(ax);\n  return;\n}\n', 'line 6: no such instruction'),
                              ('code a @ 0x20 {\n  goto 0x10020;\n}\n', 'line 6: 0x10020 is not an address'),
                              ('script pll a @ 0x20 {\n  pll[1] = 1;\n}\n', 'line 5: a has to end with its only return'),
                              ('script pll a @ 0x20 {\n  return;\n  pll[1] = 1;\n  return;\n}\n', 'line 5: a has to end'),
                              ('script pll a @ 0x20 {\n' + '  command(1);\n' * 1000 + '  return;\n}\n', 'line 1005: the BIOS stops')):
            with self.subTest(body=body[:200]), self.assertRaisesRegex(BiosError, message.replace('{', r'\{')):
                self.compile(body)
        for text in ('', 'size 1;\n', 'size 0x200;\n'):
            with self.subTest(text=text), self.assertRaises(BiosError):
                compile_source(text)

    def test_addresses_add_up(self) -> None:
        for text, offset in (('bx+&a', 0), ('bx+&a+2', 2), ('bx+&a + 2 + 0x10 - 1', 0x11), ('2+&a+si', 2)):
            self.assertEqual(_read_operand(f'u16 cs:[{text}]').offset, Symbol('a', offset))

    def test_parts_stay_in_the_loaded_image(self) -> None:
        body = 'free space @ {} {{\n  fill x = 0 * 0x100;\n}}\ndata a {{\n  u8 x = 1;\n}}\n'
        with self.assertRaisesRegex(BiosError, 'line .*: a would be outside the 0x400 bytes that the system loads'):
            compile_source('size 0x800;\ndata head @ 0 {\n  bytes data = 55 aa 02;\n}\n' + body.format('0x500'))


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

    def test_damaged_images_are_refused(self) -> None:
        # The routines around the hole do not decode to anything that compiles to the same bytes.
        with self.assertRaisesRegex(BiosError, 'would not compile to the same bytes'):
            write(self.data[:0x9972] + bytes(800) + self.data[0x9972 + 800:])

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

    def test_only_addresses_follow_a_part_that_moves(self) -> None:
        def edit(old: str, new: str) -> tuple[bytes, list[str]]:
            self.assertEqual(self.source.count(old), 1)
            return compile_source(self.source.replace(old, new))

        head = {name: re.search(rf'(?m)^.* {name} @ .*\n', self.source)[0] for name in ('boot_message', 'sub_b108', 'asic_init_3')}
        at = self.source.index('= "', self.source.index(head['boot_message'])) + 3
        result, notes = compile_source(self.source[:at] + 'X' + self.source[at:])
        self.assertIn('boot_message moved', notes[0])
        self.assertIn('Updated: combios_header, sub_071d', notes[0])
        self.assertEqual(result[0xa070:0xa074], self.data[0xa070:0xa074])  # add sp, 0x80
        result, _ = edit(head['sub_b108'], head['sub_b108'] + '  nop();\n')
        self.assertEqual(x86.decode(result, 0x689).operands, ('ax', 0xb10c))  # Number of a PCI BIOS function
        result, _ = edit(head['asic_init_3'], head['asic_init_3'] + '  delay(1);\n')
        self.assertEqual([x86.decode(result, offset).operands for offset in (0x44e7, 0x45d2)], [('si', 0x484)] * 2)  # BIOS data

    def test_other_segments_keep_their_addresses(self) -> None:
        at = int(re.search(r'table text_modes @ (\w+)', self.source)[1], 0)
        body = ''.join(f'  {line};\n' for line in ('ax = 0xb800', 'ds = ax', f'si = {at:#x}', 'al = u8 ds:[si]', f'dx = {at:#x}', 'bx = dx',
                                                  'al = u8 cs:[bx]', f'si = {at:#x}', 'al = u8 cs:[si]',
                                                  # The segment can come after the number, or after a check of its value.
                                                  f'bx = {at:#x}', 'ax = 0xa000', 'es = ax', 'al = u8 es:[bx]',
                                                  f'di = {at:#x}', 'ax = 0xa000', 'ax |= ax', 'es = ax', 'al = u8 es:[di]'))
        source = write(compile_source(insert(self.source, 'code startup', '  goto code_0666;', body))[0])
        for register in ('si', 'bx', 'di'):
            self.assertEqual(source.count(f'  {register} = {at:#x};\n'), 1, register)
        self.assertIn('  si = &text_modes;\n  al = u8 cs:[si];\n', source)
        _, notes = compile_source(insert(source, 'table text_modes', '}', '  u8 x = 0;\n'))
        self.assertRegex('\n'.join(notes), f'line .*: si = {at:#x}\n(?s:.*)line .*: dx = {at:#x}')

    def test_parts_that_cannot_move(self) -> None:
        with self.assertRaisesRegex(BiosError, 'drivers look for the script ram_reset right after mem_config'):
            compile_source(insert(self.source, 'script ram ram_reset', '  return;', '  wait_memory();\n'))
        shorter = re.sub(r'(?m)(^table mem_config @ (?:.*\n)*?)  u8 memory_size .*\n  u8 address_mapping .*\n', r'\1', self.source, count=1)
        renamed = self.source.replace('ram_reset @', 'other @').replace('&ram_reset', '&other')
        for source in (shorter, insert(renamed, 'script ram other', '  return;', '  wait_memory();\n')):
            with self.assertRaisesRegex(BiosError, 'mem_config, but it does not start at'):
                compile_source(source)
        with self.assertRaisesRegex(BiosError, 'delay_size is 6, but the code of this BIOS reads 4'):
            compile_source(self.source.replace('delay_size 4;', 'delay_size 6;') + '\ndata added {\n  u8 x = 0;\n}\n')
        with self.assertRaisesRegex(BiosError, 'tv_crtc_0 .*cannot move, because nothing refers to tv_crtc_1'):
            compile_source(insert(self.source, 'table tv_crtc_0', '}', '  u8 x = 0;\n'))

    def test_the_stack_is_not_free_space(self) -> None:
        name = 'ATI Radeon 7200__vivo_ntsc_ret.rom'
        if not (FIXTURES / name).is_file():
            self.skipTest(f'{name} unavailable')
        self.assertIn('sp = &padding_ae1a+0x18c;', write((FIXTURES / name).read_bytes()))

    def test_addresses_in_the_code(self) -> None:
        # A comparison with the end of a table refers to this table, not to what comes next.
        for text in ('if (si == &dac) goto', 'if (si >= &dac+0x9) goto', 'if (si == &text_modes+0xf) goto', 'bp = &boot_message;',
                     'si = &vga_parameter_offsets+', 'sp = &stack+0x208;', 'u16 ss:[bp] = &color_depth+0x2;'):
            self.assertIn(text, self.source)
        # The code reads one byte after this script, so both move together.
        self.assertRegex(self.source, r'script ram ram_reset @ (?s:.*?)\n  return;\nL_\w+:\n  raw\(\w\w\);')

    def test_free_space_ends_with_the_smaller_size(self) -> None:
        data = bytearray(self.data)
        data[2] = 0x64
        data[-0x800:] = b'\xff' * 0x800
        data = normalize(bytes(data))
        self.assertEqual((loaded_size(self.data), loaded_size(data)), (len(self.data), 0xc800))
        source = write(data)
        self.assertEqual(compile_source(source)[0], data)
        for start, size in re.findall(r'(?m)^free \w+ @ (\w+) \{\n  fill unused = \w+ \* (\w+);', source):
            self.assertLessEqual(int(start, 0) + int(size, 0), 0xc800)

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
