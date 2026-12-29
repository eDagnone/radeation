"""Checks what the COMBIOS decompiler recovers from the x86 code of an image, and the tables around it."""
from collections import Counter
import json
import os
from pathlib import Path
import random
import unittest

try:
    from unicorn import UC_ARCH_X86, UC_MODE_16, Uc
    from unicorn.x86_const import UC_X86_REG_CS, UC_X86_REG_CX, UC_X86_REG_SP, UC_X86_REG_SS
except ModuleNotFoundError:
    Uc = None

from radeation_cli import combios, combios_decompile, combios_library, x86
from radeation_cli.binary import BiosError
from radeation_cli.combios_native import Native

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
R9700, X550 = 'R9700.R300.021024.rom', 'X550.RV370.256.050809.rom'
T2 = 'ATI Mobility FireGL T2__ThinkPad_1RUJ31US.bin'


class X86Tests(unittest.TestCase):
    def test_decoder(self) -> None:
        for raw, expected in (('b83412', 'mov ax, 0x1234'), ('66b878563412', 'mov eax, 0x12345678'),
                              ('2e8b440e', 'mov ax, word cs:[si+0xe]'), ('2e8087ff0010', 'add byte cs:[bx+0xff], 0x10'),
                              ('6681e2ffffff00', 'and edx, 0xffffff'), ('e8fdff', 'call 0x0000'), ('75fe', 'jne 0x0000'),
                              ('f3a4', 'rep movsb ds'), ('0fb7d8', 'movzx bx, ax'), ('c1e804', 'shr ax, 0x4')):
            with self.subTest(raw=raw):
                code = x86.decode(bytes.fromhex(raw), 0)
                self.assertEqual((code.end, x86.assembly(code)), (len(raw) // 2, expected))

    def test_truncated_and_unknown_instructions(self) -> None:
        for raw in ('', 'b8', '66b87856', '0fff', '2e'):
            self.assertIsNone(x86.decode(bytes.fromhex(raw), 0), raw)


class CorpusTests(unittest.TestCase):
    """Slow work on the images is done once."""
    images: dict[str, bytes]

    @classmethod
    def setUpClass(cls) -> None:
        cls.images = {}
        for path in sorted(filter(Path.is_file, FIXTURES.iterdir())) if FIXTURES.is_dir() else ():
            data = path.read_bytes()
            try:
                combios.discover(data)
            except BiosError:
                continue
            cls.images[path.name] = data
        if not {R9700, X550} <= set(cls.images):
            raise unittest.SkipTest('COMBIOS ROM fixtures unavailable')

    def image(self, name: str) -> bytes:
        if name not in self.images:
            self.skipTest(f'{name} unavailable')
        return self.images[name]

    def test_every_image_is_decompiled(self) -> None:
        for name, data in self.images.items():
            with self.subTest(name=name):
                result = combios_decompile.decompile(data)
                json.dumps(result)
                self.assertTrue(all(script['terminated'] for script in result['scripts']))
                texts = [item['text'] for script in result['scripts'] for item in script['statements']]
                self.assertFalse([text for text in texts if 'unknown' in text or text.startswith('delay(')])
                self.assertTrue(result['startup'])
                if not any('NOPs' in line for line in result['diagnostics']):  # Read from memory after startup.
                    self.assertLessEqual({'asic_init_1', 'pll_init'}, {step['script'] for step in result['startup']})
                self.assertFalse([line for line in result['diagnostics']
                                  if 'no verified profile' not in line and 'NOPs' not in line])
                # The regions cover the file without gaps or overlaps.
                at, sizes = 0, Counter()
                for region in result['coverage']:
                    self.assertEqual(region['offset'], at)
                    at = region['end']
                    sizes[region['kind']] += region['end'] - region['offset']
                self.assertEqual(at, len(data))
                self.assertLess(sizes['unknown'] / len(data), 0.03)

    def test_startup_order(self) -> None:
        result = combios_decompile.decompile(self.image(R9700))
        self.assertEqual([step['script'] for step in result['startup'] if not step['optional']],
                         ['asic_init_1', 'pll_init', 'asic_init_2', 'asic_init_4', 'ram_reset', 'asic_init_3', 'dyn_clk_1'])
        self.assertEqual([step['then'] for step in result['startup'] if step['then']],
                         ['pll[PLL_PWRMGT_CNTL] = (pll[PLL_PWRMGT_CNTL] & 0x0fffffff) | 0xe0000000;'])
        text = combios_decompile.format_decompilation(result)
        self.assertIn('pit_delay(0x2e9a); /* 5 ms */', text)

    def test_native_listing(self) -> None:
        data = self.image(X550)
        for result in (combios_decompile.decompile(data, native_code=True), combios.disassemble(data, native_code=True)):
            routines = {routine['name']: routine for routine in result['native']}
            self.assertLessEqual({'int10', 'int10_set_mode', 'vbe_get_mode_information', 'vbe_ddc'}, set(routines))
            for item in routines['int10_set_mode']['statements']:
                self.assertEqual(data[item['offset']:item['offset'] + item['size']].hex(), item['raw'])
        self.assertNotIn('native', combios_decompile.decompile(data))

    def test_tables_that_only_code_points_to(self) -> None:
        tables = {table['name']: {field['name']: field['value'] for field in table['fields']}
                  for table in combios_decompile.decompile(self.image(X550))['tables']}
        self.assertEqual(tables['vbe_info']['signature'], 'VESA')
        self.assertEqual(tables['vbe_strings']['vendor_name'], 'ATI Technologies Inc.')
        self.assertEqual((tables['vbe_mode_info']['width'], tables['vbe_mode_info']['height']), (1024, 768))
        self.assertLessEqual({'tv_modes_0', 'tv_modes_1', 'tv_timing_0', 'i2c_lines', 'dos_mode_state'}, set(tables))

    def test_panel_library(self) -> None:
        library = combios_decompile.decompile(self.image(T2))['library']
        panels = [table['fields'][1]['value'].strip() for table in library['tables'] if table['name'][6:].isdigit()]
        self.assertEqual(panels, ['Samsung LTN150P1-L02', '1600x1200', 'SXGA+ Single (85MHz)', '1024x768', 'QXGA 1AQX10N'])
        sets = library['script_sets']
        self.assertEqual([(entry['id'], entry['core_clock'], entry['memory_clock']) for entry in sets[:2]],
                         [(1, 32000, 21000), (2, 32000, 20200)])
        for entry in sets:
            names = {script['name'] for script in entry['scripts']}
            self.assertLessEqual({'asic_init_1', 'pll_init', 'ram_reset', 'mem_clk_pll_0612', 'mem_clk_pll_0683'}, names)
            self.assertTrue(all(script['terminated'] for script in entry['scripts']))
        self.assertIsNone(combios_decompile.decompile(self.image(X550))['library'])

    @unittest.skipIf(Uc is None, 'Unicorn required')
    def test_script_sets_are_installed_like_the_bios_does_it(self) -> None:
        checked = 0
        for name, data in self.images.items():
            native = Native(data)
            if data[0x10000:0x10004] != combios_library.SIGNATURE or not (how := combios_library._find_copy(native)):
                continue
            check = native.data.find(b'\x66\x81\x3c8ATI')
            start = native.data.rfind(b'\xb8\x00\xd0', 0, check)  # mov ax, D000h
            stop = combios_library.COPIED_SET.search(native.data, check).end()
            if call := combios_library.RELOCATED.match(native.data, stop):
                stop = call.end()
            cpu = Uc(UC_ARCH_X86, UC_MODE_16)
            cpu.mem_map(0, 0x100000)
            for entry in combios_decompile.decompile(data)['library']['script_sets']:
                cpu.mem_write(0xc0000, native.data)
                cpu.mem_write(0xd0000, data[0x10000:0x20000])
                for register, value in ((UC_X86_REG_CS, 0xc000), (UC_X86_REG_SS, 0x1000), (UC_X86_REG_SP, 0x8000),
                                        (UC_X86_REG_CX, entry['id'])):
                    cpu.reg_write(register, value)
                cpu.emu_start(0xc0000 + start, 0xc0000 + stop, count=100000)
                with self.subTest(name=name, number=entry['id']):
                    expected = combios_library._install(native, data[entry['offset']:entry['end']], how)
                    self.assertEqual(bytes(cpu.mem_read(0xc0000, len(native.data))), expected)
                    checked += 1
        if not checked:
            self.skipTest('ThinkPad fixtures unavailable')

    def test_damaged_images_give_a_result_or_an_error(self) -> None:
        source = random.Random(1)
        for name in filter(self.images.get, (R9700, T2)):
            for number in range(8):
                data = bytearray(self.images[name])
                for _ in range(4 ** (number // 2)):
                    data[source.randrange(0x50, len(data))] = source.randrange(256)
                if number % 2:
                    del data[source.randrange(0x1000, len(data)):]
                with self.subTest(name=name, number=number):
                    try:
                        combios_decompile.format_decompilation(combios_decompile.decompile(data, native_code=True))
                    except BiosError:
                        pass


if __name__ == '__main__':
    unittest.main()
