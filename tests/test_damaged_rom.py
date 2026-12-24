import json
import unittest
from pathlib import Path

from radeation_cli.binary import BiosError, Image
from radeation_cli.atom_disasm import disassemble_rom
from radeation_cli.atom_decompile import decompile_rom
from radeation_cli.powerplay import read_document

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

    def test_core_directory_bounds_remain_fatal(self) -> None:
        data = bytearray(self.data)
        header = int.from_bytes(data[0x48:0x4a], 'little')
        data[header + 30:header + 32] = (65534).to_bytes(2, 'little')
        data[65534:65536] = (16).to_bytes(2, 'little')
        with self.assertRaises(BiosError):
            Image(data, strict=False)

    def test_powerplay_and_intact_command_can_be_inspected(self) -> None:
        self.assertEqual(read_document(self.data)['table']['format_revision'], 5)
        report = disassemble_rom(self.data, 7)
        self.assertTrue(report['diagnostics'])
        self.assertEqual(report['tables'][0]['errors'], [])

    def test_invalid_command_is_not_absent(self) -> None:
        with self.assertRaisesRegex(BiosError, 'invalid command table 19'):
            disassemble_rom(self.data, 19)
        with self.assertRaises(BiosError):
            decompile_rom(self.data)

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
