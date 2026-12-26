import hashlib
from pathlib import Path
import re
import struct
import unittest

from radeation_cli import engine, mac
from radeation_cli.binary import BiosError
from radeation_cli.efi_compression import decompress
from radeation_cli.gcn import pci_images

BIOS = Path(__file__).resolve().parents[1] / 'bios'
RAGE = BIOS / 'video__mach64__rage2c_pci_113-38816-100.bin'
RADEON_9100 = BIOS / 'ATI.8500LE.64.Hynix36_020426.rom'
X1800 = BIOS / 'X1800XT.PowerColor.256.051123.rom'
HD3870 = BIOS / 'HD3870.RV670_sapphire.rom'
HD4890 = BIOS / 'ATI Radeon HD 4890__ATI Radeon HD 4890.rom'
HD5870 = BIOS / 'HD5870.Asus.2048.100218.rom'
HD7970 = BIOS / 'HD7970.XFX.3072.120715.rom'
R9_280X = BIOS / 'R9280X.Sapphire.3072.140727.rom'
RX480 = BIOS / 'RX480.MSI.8192.161128_1.rom'
RX580 = BIOS / 'RX580.Asus.8192.170328.rom'
VEGA = BIOS / 'RXVega64.AMD.8192.170320.rom'
RX5700XT = BIOS / 'RX5700XT.Dicasver.8192.230213.rom'


def image(size: int, code_type: int, program: bytes = b'', device: int = 0x1234) -> bytes:
    """Build a Mac driver image like Apple's: PCI data at 0x20, bytes that add up to zero."""
    data = bytearray(0x40) + program.ljust(size - 0x40, b'\xff')
    data[:2] = b'\x55\xaa'
    if code_type == mac.EFI:
        struct.pack_into('<HIHHH', data, 2, size // 512, 0x0ef1, 11, 0xebc, 0)
        struct.pack_into('<H', data, 0x16, 0x40)
    struct.pack_into('<H', data, 0x18, 0x20)
    struct.pack_into('<4sHHHHB3sHHBBH', data, 0x20, b'PCIR', 0x1002, device, 0, 24, 0, b'\0\0\3', size // 512, 0,
                     code_type, 128, 0)
    if code_type == mac.OPEN_FIRMWARE:
        data[-1] = 0
        data[-1] = -sum(data) & 255
    return bytes(data)


def apple(size: int) -> bytes:
    return image(size, mac.EFI, b'MZ' + 'ATY,EFI'.encode('utf-16le'))


def forth(size: int) -> bytes:
    return image(size, mac.OPEN_FIRMWARE, b'\xf1\x08')


class MacDriverTests(unittest.TestCase):
    def check(self, source: bytes, result: bytes, code_types: list[int]) -> list[dict]:
        images = pci_images(result)
        self.assertEqual([item['code_type'] for item in images], code_types)
        identity = source[images[0]['pcir'] + 4:images[0]['pcir'] + 8]
        for item in images:
            self.assertEqual(result[item['pcir'] + 4:item['pcir'] + 8], identity)
        size = images[0]['size']
        self.assertEqual(sum(result[:size]) % 256, sum(source[:size]) % 256)
        self.assertEqual(engine.export_document(result)['format'], engine.export_document(source)['format'])
        return images

    def test_bundled_driver_is_the_released_one(self) -> None:
        folder = Path(mac.__file__).parent / 'enablegop'
        rom = (folder / 'EnableGop-1.1.rom').read_bytes()
        expected = dict(re.findall(r'`(\S+)` \| `([0-9a-f]{64})`', (folder / 'README.md').read_text()))
        self.assertEqual(hashlib.sha256(rom).hexdigest(), expected['EnableGop-1.1.rom'])
        program = decompress(rom[struct.unpack_from('<H', rom, 0x16)[0]:])
        self.assertEqual(hashlib.sha256(program).hexdigest(), expected['EnableGop.efi'])

    def test_damaged_compressed_data_is_rejected(self) -> None:
        with self.assertRaises(BiosError):
            decompress(struct.pack('<II', 16, 1000) + bytes(range(16)))

    def test_enable_gop_goes_before_the_uefi_driver_and_comes_out_again(self) -> None:
        for path in (RX480, RX580, VEGA, RX5700XT):
            with self.subTest(path.name):
                source = path.read_bytes()
                self.assertEqual(mac.drivers(source), [])
                result = mac.apply(source, mac.ENABLE_GOP)
                images = self.check(source, result, [0, 3, 3])
                # The PC BIOS does not change.
                self.assertEqual(result[:images[0]['size']], source[:images[0]['size']])
                self.assertEqual(result[0x20000:], source[0x20000:])
                self.assertEqual(len(mac.drivers(result)), 1)
                self.assertTrue(mac.has_pc_uefi(result))
                self.assertEqual(mac.apply(result, mac.ENABLE_GOP), result)
                self.assertEqual(mac.apply(result, mac.NONE), source)

    def test_every_generation_takes_a_mac_driver_and_gives_it_back(self) -> None:
        for path, driver in ((RAGE, forth(0x8000)), (RADEON_9100, forth(0xc000)), (X1800, forth(0xa000)),
                             (X1800, apple(0xa000)), (HD3870, apple(0xc000)), (HD7970, apple(0xbc00))):
            with self.subTest(path.name):
                source = path.read_bytes()
                result = mac.apply(source, mac.read_driver(driver))
                images = self.check(source, result, [0, driver[0x34]])
                self.assertEqual(len(result), max(len(source), images[-1]['offset'] + len(driver)))
                if driver[0x34] == mac.OPEN_FIRMWARE:
                    self.assertEqual(sum(result[images[1]['offset']:][:len(driver)]) % 256, 0)
                self.assertEqual(mac.apply(result, mac.NONE)[:len(source)], source)

    def test_memory_controller_code_moves_up_with_its_pointer(self) -> None:
        for path, size in ((HD5870, 0xac00), (HD5870, 0xb000), (HD4890, 0xc000)):
            with self.subTest(path.name, size=size):
                source = path.read_bytes()
                result = mac.apply(source, mac.read_driver(apple(size)))
                self.check(source, result, [0, 3])
                pointer = source.find(b'MCuC') - 8
                before, after = (struct.unpack_from('<I', data, pointer)[0] for data in (source, result))
                self.assertEqual(after, max(before, pci_images(source)[0]['size'] + size))
                self.assertEqual(result[after:].rstrip(b'\xff'), source[before:].rstrip(b'\xff'))
                self.assertEqual(len(result), len(source))

    def test_apple_driver_replaces_the_uefi_driver_only_if_both_do_not_fit(self) -> None:
        source = R9_280X.read_bytes()
        choice = mac.read_driver(apple(0xbc00))
        self.assertTrue(mac.replaces_uefi(source, choice))
        self.check(source, mac.apply(source, choice), [0, 3])
        choice = mac.read_driver(apple(0x1000))
        self.assertFalse(mac.replaces_uefi(source, choice))
        self.check(source, mac.apply(source, choice), [0, 3, 3])
        with self.assertRaisesRegex(BiosError, 'needs 12 KB, but this ROM has 7 KB free'):
            mac.apply(source, mac.ENABLE_GOP)

    def test_a_whole_mac_rom_can_be_the_source_of_the_driver(self) -> None:
        donor = mac.apply(HD7970.read_bytes(), mac.read_driver(apple(0xbc00)))
        self.assertEqual(mac.drivers(donor), ['Apple driver, EFI byte code for 32-bit and 64-bit Macs, 47 KB'])
        choice = mac.read_driver(donor)
        self.assertEqual(mac.other_cards(HD7970.read_bytes(), choice), [])
        self.assertEqual(mac.other_cards(HD3870.read_bytes(), choice), ['1002:6798'])

    def test_unusable_files_are_rejected(self) -> None:
        for data, message in ((b'MZ' + bytes(600), 'EfiRom'), (bytes(600), 'not a ROM file'),
                              (RX580.read_bytes(), 'no Mac driver')):
            with self.subTest(message), self.assertRaisesRegex(BiosError, message):
                mac.read_driver(data)
        with self.assertRaisesRegex(BiosError, 'needs a ROM with a UEFI driver'):
            mac.apply(HD7970.read_bytes(), mac.ENABLE_GOP)
        with self.assertRaisesRegex(BiosError, 'Save the whole 128 KB'):
            mac.apply(HD5870.read_bytes()[:0x10000], mac.read_driver(apple(0x1000)))
        for name in ('RX6700XT.Biostar.12288.210125.rom', 'RX7700XT.XFX.12288.230801.rom', 'HD3450.Asus.512.080905.rom'):
            self.assertTrue(mac.unsupported((BIOS / name).read_bytes()), name)


if __name__ == '__main__':
    unittest.main()
