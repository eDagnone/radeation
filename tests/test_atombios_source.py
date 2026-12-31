"""Checks the ATOMBIOS source code: the bytecode, unchanged images, and edits that move parts of an image."""
from concurrent.futures import ProcessPoolExecutor
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest

from radeation_cli.__main__ import main
from radeation_cli.atombios.compiler import bytecode
from radeation_cli.atombios.compiler.source import _Compiler, compile_source, write
from radeation_cli.atombios.disasm import decode_instruction, disassemble_table
from radeation_cli.binary import BiosError, Image
from radeation_cli.combios.compiler.source import Symbol
from radeation_cli.rabit_integrity import _Rom, normalize, stored_key

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
HD5870, X700, SECURE = 'HD5870.Asus.1024.090914.rom', 'X700.Asus.128.050201.rom', 'HD6970.ATI.2048.101124.rom'
DAMAGED = 'ATI Radeon HD 2400 XT__RV610_asus.rom'
START = '''  u16 size = sizeof({name});
  u8 format = 0x01;
  u8 revision = 0x01;
  u8 workspace = 0x04;
  u8 parameters = 0x00;
'''


def command(name: str, body: str, address: str = '') -> str:
    return f'command {name} {address}{{\n{START.format(name=name)}{body}}}\n'


def after(source: str, part: str, before: str, text: str) -> str:
    """Put text after the first line of a part that starts like `before`."""
    at = source.index('\n' + before, source.index(f'\n{part} @ ')) + 1
    at = source.index('\n', at) + 1
    return source[:at] + text + source[at:]


def round_trip(path: Path) -> str:
    """Write an image as source. `write` compiles it again and raises an error if the bytes are different."""
    data = path.read_bytes()
    try:
        Image(data, strict=False)
    except BiosError:
        return ''
    try:
        write(data)
    except BiosError as error:
        return f'{path.name}: {error}'
    return 'same'


def tables(data: bytes) -> dict[str, bytes]:
    image = Image(data)
    return {(table['kind'], table['index']): bytes(data[table['offset']:table['offset'] + table['size']]) for table in image.tables}


class SourceTests(unittest.TestCase):
    def test_statements(self) -> None:
        for text in ('REG[0x1524] = 0x12345678;', 'REG[0x1524].b3 = 0x92;', 'PS[0x01].w1 = WS[0x40].w0;', 'WS[0x42].w0 += 0x2;', 'WS[0x40] = ID[0x1c];',
                     'PLL[0x10].b0 |= 0x1;', 'MC[0x20] &= PS[0x00];', 'FB[0x00] ^= WS[0x01];', 'WS[0x40] <<= 0x4;', 'REG[0x01].w2 >>= 0x8;',
                     'clear(PS[0x03]);', 'mul(WS[0x00], 0xfa);', 'div(WS[0x00], PS[0x01]);', 'shl(WS[0x00], WS[0x01]);', 'shr(WS[0x00], 0x3);',
                     'REG[0x10] = (REG[0x10] & 0xffff) | WS[0x00];', 'compare(PS[0x00], 0x1);', 'test(PS[0x00].b1, 0x1);',
                     'delay_us(0xc8);', 'delay_ms(0x1);', 'set_port_ati(0x0);', 'set_port_pci(0x0);', 'set_data_block(0xff);', 'nop();', 'return;'):
            with self.subTest(text=text):
                raw = b''.join(part.data for part in bytecode.compile_statement(text.rstrip(';'), 'a', b'', 0, []))
                decoded = decode_instruction(bytes(6) + raw, 6)
                self.assertEqual(decoded['size'], len(raw))
                self.assertEqual(bytecode.statement(decoded, lambda *_: None, str), [text])

    def test_errors_name_the_line(self) -> None:
        # The first statement of the table is in line 11.
        for body, message in (('  REG[0x10] = 1\n', 'line 11: missing semicolon'),
                              ('  REG[0x10] = 0x100000000;\n', 'line 11: 0x100000000 does not fit into 32 bits'),
                              ('  REG[0x10].b0 = 0x100;\n', 'line 11: 0x100 does not fit into 8 bits'),
                              ('  PS[0x100] = 1;\n', 'line 11: 0x100 does not fit into 8 bits'),
                              ('  REG[0x10].b4 = 1;\n', 'line 11: .* is not a location'),
                              ('  REG[0x10].b0 = PS[0x00];\n', 'line 11: .* have different sizes'),
                              ('  ID[0x10] = 1;\n', r'line 11: ID\[0x10\] is read-only'),
                              ('  div32(REG[0x10], 2);\n', 'line 11: div32 can only change PS and WS'),
                              ('  mul(PS[0x00]);\n', 'line 11: mul has a wrong number of operands'),
                              ('  delay_us();\n', 'line 11: delay_us has a wrong number of arguments'),
                              ('  delay_us(0x100);\n', 'line 11: 0x100 does not fit into 8 bits'),
                              ('  REG[0x10] = (REG[0x11] & 1) | 2;\n', 'line 11: both sides of a masked write'),
                              ('  if (PS[0x00]) goto a;\n', "line 11: unknown condition"),
                              ('  case 0x1: goto a;\n', 'line 11: case has to follow a switch'),
                              ('  wait(1);\n', "line 11: unknown statement 'wait"),
                              ('  Nothing();\n', 'line 11: Nothing is not in command_directory'),
                              ('  goto nowhere;\n  return;\n', 'line 11: nothing has the name nowhere'),
                              ('  return; {5a}\n', r'line 11: the bytes \{5a\} do not match'),
                              ('  WS[0x01] = 0x0;\n  return;\n', r'line 11: the table has a workspace of only 4 bytes, and WS\[0x01\] needs 8')):
            with self.subTest(body=body), self.assertRaisesRegex(BiosError, message):
                compile_source('size 0x400;\ndata head @ 0 {\n  bytes data = 55 aa 02;\n}\n' + command('a', body, '@ 0x20 '))
        for text, message in (('', 'the source has no size'), ('size 1;\n', 'is not a valid size'), ('unknown 1;\n', 'unknown option'),
                              ('size 0x400;\ncommand a @ 0x20 {\n  return;\n}\n', 'line 2: a has to start with its size')):
            with self.subTest(text=text), self.assertRaisesRegex(BiosError, message):
                compile_source(text)


@unittest.skipUnless((FIXTURES / HD5870).is_file(), 'ATOMBIOS ROM fixtures unavailable')
class CorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = (FIXTURES / HD5870).read_bytes()
        cls.source = write(cls.data)

    def edit(self, old: str, new: str) -> tuple[bytes, list[str]]:
        self.assertEqual(self.source.count(old), 1, old)
        return compile_source(self.source.replace(old, new))

    def test_unchanged_images_stay_the_same(self) -> None:
        with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            results = {result for result in pool.map(round_trip, sorted(filter(Path.is_file, FIXTURES.iterdir()))) if result}
        # The dump of one card is damaged.
        self.assertEqual({result for result in results if not result.startswith(DAMAGED)}, {'same'})

    def test_same_size(self) -> None:
        """An edit that needs no space only changes the operand and the checksums."""
        result, notes = self.edit('  WS[0x41].b0 = 0x10;\nL_cabe:\n', '  WS[0x41].b0 = 0x20;\nL_cabe:\n')
        self.assertEqual(notes, [])
        rom = _Rom(self.data)
        changed = [at for at, (old, new) in enumerate(zip(self.data, result)) if old != new]
        self.assertEqual([at for at in changed if at != 0x21 and not rom.crc <= at < rom.crc + 28], [0xcabd])
        self.assertEqual(sum(result[:rom.size]) % 256, 0)
        self.assertEqual((stored_key(result), normalize(result)), (stored_key(self.data), result))
        self.assertIsNotNone(stored_key(self.data))

    def test_longer_command(self) -> None:
        source = after(self.source, 'command SetMemoryClock', '  set_port_ati(0x0);', '  delay_us(0x1);\n')
        result, notes = compile_source(source)
        self.assertIn('SetMemoryClock moved from 0xcaa2', notes[0])
        self.assertIn('command_directory', notes[0])
        old, new = tables(self.data), tables(result)
        before, table = old.pop(('command', 11)), new.pop(('command', 11))
        self.assertEqual(old, new)
        # The table calculates the addresses of its own data, which is two bytes further now.
        first, second = (disassemble_table(raw)['instructions'] for raw in (before, table))
        self.assertEqual(len(second), len(first) + 1)
        added = [[i['operands'][1]['value'] for i in items if i['name'] == 'ADD' and i['operands'][0]['value'] == 0x42 and i['operands'][1]['value'] > 0x100]
                 for items in (first, second)]
        self.assertEqual(added[1], [value + 2 for value in added[0]])
        for value in added[0]:
            self.assertEqual(before[value:value + 32], table[value + 2:value + 34])

    def test_new_command(self) -> None:
        source = self.source.replace('u16 SetDCEClock = 0x0000;', 'u16 SetDCEClock = &SetDCEClock;')
        source = after(source, 'command SetMemoryClock', '  set_port_ati(0x0);', '  SetDCEClock();\n') + '\n' + command(
            'SetDCEClock', '  switch (PS[0x00].b0);\n    case 0x1: goto one;\n    case 0x2: goto two;\n  end_switch;\n  return;\n'
            'one:\n  REG[0x10] = 0x1;\n  return;\ntwo:\n  set_data_block(FirmwareInfo);\n  WS[0x00] = ID[0x08];\n  return;\n')
        result, notes = compile_source(source)
        self.assertTrue(any(note.startswith('SetDCEClock is new, at ') for note in notes), notes)
        raw = tables(result)['command', 46]
        self.assertEqual(int.from_bytes(raw[:2], 'little'), len(raw))
        report = disassemble_table(raw)
        self.assertEqual(report['errors'], [])
        switch = report['instructions'][0]
        self.assertEqual([case['value'] for case in switch['cases']], [1, 2])
        # The calls use the number of the table.
        self.assertIn(b'\x52\x2e', tables(result)['command', 11])
        self.assertEqual(compile_source(write(result))[0], result)

    def test_longer_table(self) -> None:
        """A longer data table moves. Its size and the directory follow, and everything else stays."""
        source = after(self.source, 'table GPIO_Pin_LUT', '  u8 revision', '  bytes data = 00 00 00 00;\n')
        result, notes = compile_source(source)
        self.assertIn('GPIO_Pin_LUT moved from 0xae9c', notes[0])
        old, new = tables(self.data), tables(result)
        key = 'data', 12
        self.assertEqual(int.from_bytes(new[key][:2], 'little'), len(old[key]) + 4)
        self.assertEqual(new.pop(key)[8:], old.pop(key)[4:])
        self.assertEqual(old, new)

    def test_neighbors_move_together(self) -> None:
        """The code reads from one part into the next one, such as a palette. So data keeps its order and has no gaps when it moves."""
        compiler = _Compiler(after(self.source, 'data padding_2d3b', '  bytes data', '  bytes data = 00 00;\n'))
        compiler.compile()
        self.assertRegex(compiler.notes[0], '^unknown_2d07 moved from 0x2d07 ')
        first, second, third = (compiler.address(Symbol(name)) for name in ('unknown_2d07', 'padding_2d3b', 'unknown_2d43'))
        self.assertEqual((second - first, third - first), (0x2d3b - 0x2d07, 0x2d43 - 0x2d07 + 2))

    def test_commands_are_checked(self) -> None:
        for new, message in (('  goto &0x10;\n', 'unknown statement'), ('  bytes data = ff;\n', r'line \d+: SetMemoryClock: '),
                             ('  Missing();\n', 'Missing is not in command_directory')):
            with self.subTest(new=new), self.assertRaisesRegex(BiosError, message):
                compile_source(after(self.source, 'command SetMemoryClock', '  set_port_ati(0x0);', new))

    def test_addresses_in_the_code(self) -> None:
        for text in ('u16 boot_message = &boot_message;', 'u32 vendor_name = &text_0128;', '  si = &atom_header+0x20;\n', '  set_data_block(FirmwareInfo);\n',
                     '  WS[0x42].w0 += &L_cc65-&SetMemoryClock;\n', '  u16 SetMemoryClock = &SetMemoryClock;\n'):
            self.assertIn(text, self.source)

    def test_numbers_that_look_like_addresses(self) -> None:
        """Places in a table in memory, and the cursor positions of the BIOS data area, stay numbers."""
        for name, text in (('HD7870.Sapphire.2048.original.rom', 'lea(bx, u16 ds:[si+0x14c]);'), ('X1900XT.Sapphire.512.060331.rom', 'di = 0x450;')):
            with self.subTest(name=name):
                if not (FIXTURES / name).is_file():
                    self.skipTest(f'{name} unavailable')
                self.assertIn(text, write((FIXTURES / name).read_bytes()))

    def test_absolute_address(self) -> None:
        """One known command table compares its data pointer with an address in the image."""
        path = FIXTURES / 'HD3870X2.R680sapphire.rom'
        if not path.is_file():
            self.skipTest(f'{path.name} unavailable')
        source = write(path.read_bytes())
        self.assertRegex(source, r'WS\[0x42\]\.w0 \S+ &L_\w+\) goto')

    def test_unknown_digest_key(self) -> None:
        path = FIXTURES / SECURE
        if not path.is_file():
            self.skipTest(f'{SECURE} unavailable')
        data = path.read_bytes()
        source = write(data)
        self.assertNotIn('\nintegrity_key ', source)
        result, notes = compile_source(after(source, 'command ASIC_Init', '  u8 parameters', '  nop();\n'))
        self.assertIn('does not know how to update the digest', ' '.join(notes))
        self.assertEqual(sum(result[:_Rom(result).size]) % 256, 0)

    def test_command_line(self) -> None:
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(io.StringIO()) as errors:
            text, rom = Path(folder, 'bios.txt'), Path(folder, 'new.rom')
            self.assertEqual(main(['atombios', 'source', str(FIXTURES / HD5870), str(text)]), 0)
            self.assertEqual(main(['atombios', 'compile', str(text), str(rom)]), 0)
            self.assertEqual(rom.read_bytes(), self.data)
            self.assertEqual(main(['atombios', 'compile', str(text), str(rom)]), 1)
            self.assertEqual(main(['atombios', 'compile', str(text), str(rom), '--force']), 0)
            self.assertEqual(main(['atombios', 'compile', str(text), str(text), '--force']), 1)
            self.assertEqual(text.read_text(), self.source)
            self.assertIn('must be different files', errors.getvalue())
            old = next(FIXTURES.glob('R9700*'), None)
            if old:
                self.assertEqual(main(['atombios', 'source', str(old), str(Path(folder, 'other.txt'))]), 1)
                self.assertFalse(Path(folder, 'other.txt').exists())


if __name__ == '__main__':
    unittest.main()
