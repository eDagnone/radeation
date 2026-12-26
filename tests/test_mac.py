import hashlib
from pathlib import Path
import struct
import unittest

from radeation_cli import engine, mac
from radeation_cli.binary import BiosError
from radeation_cli.gcn import pci_images

BIOS = Path(__file__).resolve().parents[1] / 'bios'


def rom(name: str) -> bytes:
    return (BIOS / name).read_bytes()


def driver(size: int, code_type: int = 3) -> bytes:
    """Build a Mac driver image like Apple's, with bytes that add up to zero."""
    data = bytearray(size)
    data[:2] = b'\x55\xaa'
    data[0x18] = 0x1c
    struct.pack_into('<4sHHHHB3sHHBB', data, 0x1c, b'PCIR', 0x1002, 0x1234, 0, 24, 0, b'\0\0\3', size // 512, 0,
                     code_type, 128)
    data[-1] = -sum(data) & 255
    return bytes(data)


class MacDriverTests(unittest.TestCase):
    def add(self, source: bytes, choice: str, code_types: list[int]) -> bytes:
        result = mac.apply(source, choice)
        images = pci_images(result)
        self.assertEqual([image['code_type'] for image in images], code_types)
        size = images[0]['size']
        self.assertEqual(sum(result[:size]) % 256, sum(source[:size]) % 256)
        self.assertEqual(engine.export_document(result)['format'], engine.export_document(source)['format'])
        return result

    def test_enable_gop(self) -> None:
        added = (Path(mac.__file__).parent / 'enablegop/EnableGop-1.1.rom').read_bytes()
        self.assertEqual(hashlib.sha256(added).hexdigest(),
                         'c20a17eb82e120bb3fbffc93dc6786412f104d10a62e83fddd686851d015ec93')
        for name in ('RX480.MSI.8192.161128_1.rom', 'RX580.Asus.8192.170328.rom', 'RXVega64.AMD.8192.170320.rom',
                     'RX5700XT.Dicasver.8192.230213.rom'):
            with self.subTest(name):
                source = rom(name)
                result = self.add(source, mac.ENABLE_GOP, [0, 3, 3])
                size = pci_images(source)[0]['size']
                self.assertEqual(result[:size], source[:size])
                self.assertEqual(mac.apply(result, mac.ENABLE_GOP), result)
                self.assertEqual(mac.apply(result, mac.NONE), source)

    def test_driver_of_a_mac_rom_in_every_generation(self) -> None:
        for name, size, code_type in (
                ('video__mach64__rage2c_pci_113-38816-100.bin', 0x8000, 1),
                ('video__mach64__ragepro_pci_113-41901-104.bin', 0x8000, 1),
                ('ATI.8500LE.64.Hynix36_020426.rom', 0xc000, 1), ('X1800XT.PowerColor.256.051123.rom', 0xa000, 1),
                ('HD3870.RV670_sapphire.rom', 0xc000, 3), ('HD7970.XFX.3072.120715.rom', 0xbc00, 3)):
            with self.subTest(name):
                source = rom(name)
                result = self.add(source, mac.read_driver(driver(size, code_type)), [0, code_type])
                self.assertEqual(sum(mac.drivers(result)[0]) % 256, 0)
                self.assertEqual(mac.read_driver(result), mac.read_driver(mac.drivers(result)[0]))
                self.assertEqual(mac.apply(result, mac.NONE)[:len(source)], source)

    def test_rage_128(self) -> None:
        source = rom('video__ati_rage128__Rage128progl_zerostate.VBI')
        result = self.add(source, mac.read_driver(driver(0x8000, 1)), [0, 1])
        self.assertEqual(engine.import_document(engine.export_document(result)), result)

    def test_memory_controller_code_moves_up(self) -> None:
        for name, size in (('HD5870.Asus.2048.100218.rom', 0xb000),
                           ('ATI Radeon HD 4890__ATI Radeon HD 4890.rom', 0xc000)):
            with self.subTest(name):
                source = rom(name)
                result = self.add(source, mac.read_driver(driver(size)), [0, 3])
                pointer = source.find(b'MCuC') - 8
                before, after = (struct.unpack_from('<I', data, pointer)[0] for data in (source, result))
                self.assertGreater(after, before)
                self.assertEqual(result[after:].rstrip(b'\xff'), source[before:].rstrip(b'\xff'))
        with self.assertRaisesRegex(BiosError, 'Save the whole 128 KB'):
            mac.apply(rom('HD5870.Asus.2048.100218.rom')[:0x10000], mac.read_driver(driver(0x1000)))

    def test_uefi_driver_is_replaced_only_for_lack_of_space(self) -> None:
        source = rom('R9280X.Sapphire.3072.140727.rom')
        self.add(source, mac.read_driver(driver(0xbc00)), [0, 3])
        self.add(source, mac.read_driver(driver(0x1000)), [0, 3, 3])
        with self.assertRaisesRegex(BiosError, 'needs 12 KB, but this ROM has 7 KB free'):
            mac.apply(source, mac.ENABLE_GOP)

    def test_unusable_files_are_rejected(self) -> None:
        with self.assertRaisesRegex(BiosError, 'no Mac driver'):
            mac.read_driver(rom('RX580.Asus.8192.170328.rom'))
        with self.assertRaisesRegex(BiosError, 'needs a ROM with a UEFI driver'):
            mac.apply(rom('HD7970.XFX.3072.120715.rom'), mac.ENABLE_GOP)
        self.assertTrue(mac.unsupported(rom('RX6700XT.Biostar.12288.210125.rom')))


if __name__ == '__main__':
    unittest.main()
