import json
import unittest
from pathlib import Path

from radeation_cli.atombios.decompile import decompile_rom, render_program
from radeation_cli.atombios.disasm import disassemble_rom
from radeation_cli.binary import BiosError, Image

ROOT = Path(__file__).resolve().parents[1]


class DamagedRomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = (ROOT / 'bios/HD6770.172721.rom').read_bytes()

    def test_inspection_preserves_invalid_entries(self) -> None:
        image = Image(self.data, strict=False)
        self.assertEqual(image.image_size, 65536)
        invalid = {t['index']: t for t in image.invalid_tables if t['kind'] == 'command'}
        self.assertEqual(set(invalid), {17, 19, 20, 21})
        self.assertEqual(invalid[17]['size'], 65535)
        self.assertTrue(any('checksum' in d for d in image.diagnostics))
        self.assertEqual(image.data, self.data)
        self.assertGreater(image.table('data', 15)['size'], 4)
        with self.assertRaisesRegex(BiosError, 'invalid command table 19'):
            image.table('command', 19)
        with self.assertRaises(BiosError):
            Image(self.data)

    def test_decompile_reports_what_is_lost(self) -> None:
        with self.assertRaises(BiosError):
            decompile_rom(self.data)
        program = decompile_rom(self.data, strict=False, resolve_data=True)
        self.assertFalse(program.complete)
        self.assertEqual({t['index'] for t in program.invalid_tables}, {17, 19, 20, 21})
        self.assertGreater(program.coverage['known_bytes'] / program.coverage['command_table_bytes'], 0.96)
        self.assertIn('Decompilation INCOMPLETE', render_program(program))

    def test_code_after_damage_matches_an_intact_sibling(self) -> None:
        damaged, intact = ({t['table']['index']: t for t in disassemble_rom((ROOT / 'bios' / name).read_bytes())['tables']}
                           for name in ('ATI Radeon HD 2400 XT__RV610_asus.rom', 'HD2400.268120.rom'))
        compared = 0
        for index, table in damaged.items():
            sibling = intact.get(index)
            if not sibling or sibling['table']['size'] != table['table']['size']:
                continue
            offsets = {i['offset'] for i in sibling['instructions']}
            for span in table['classified_spans']:
                if span['classification'] == 'resynchronized_code':
                    self.assertLessEqual({i['offset'] for i in span['instructions']}, offsets)
                    compared += len(span['instructions'])
        self.assertGreater(compared, 300)

    def test_legacy_layout_hashes_are_unchanged(self) -> None:
        for path in (ROOT / 'bios/json').glob('*.rom.json'):
            if path.name == 'HD6770.172721.rom.json':
                continue
            with self.subTest(sample=path.name):
                data = (ROOT / 'bios' / path.name[:-5]).read_bytes()
                self.assertEqual(Image(data).layout(), json.loads(path.read_text())['layout'])

    def test_core_header_bounds_remain_fatal(self) -> None:
        for size in (0, 65535):
            data = bytearray(self.data)
            header = int.from_bytes(data[0x48:0x4a], 'little')
            data[header:header + 2] = size.to_bytes(2, 'little')
            with self.subTest(size=size), self.assertRaises(BiosError):
                Image(data, strict=False)
