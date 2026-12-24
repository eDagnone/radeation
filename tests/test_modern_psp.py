"""Bounded PSP PowerPlay discovery on the supplied redundant flash images."""
from pathlib import Path
import struct
import unittest

from radeation_cli.powerplay.modern_psp import discover, _fletcher32

ROOT = Path(__file__).resolve().parents[1]


class PspPowerPlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.images = [(ROOT / 'bios' / name).read_bytes() for name in
                      ('RX7700XT.XFX.12288.230801.rom',
                       'RX9070XT.PowerColor.16384.250813.rom')]

    def repair_directory(self, raw, offset) -> None:
        count = int.from_bytes(raw[offset + 8:offset + 12], 'little')
        struct.pack_into('<I', raw, offset + 4,
                         _fletcher32(raw[offset + 8:offset + 16 + 16 * count]))

    def test_both_physical_copies_are_located_through_slot_directories(self) -> None:
        for data, offsets, version, size in zip(self.images,
                ((0xf4920, 0x1d4920), (0xf4320, 0x1d4320)), (20, 23), (5424, 5812)):
            with self.subTest(version=version):
                entries = discover(data)
                self.assertEqual([entry['offset'] for entry in entries], list(offsets))
                for entry in entries:
                    self.assertEqual((entry['size'], entry['format'], entry['revision']),
                                     (size, version, 0))
                    self.assertEqual(data[entry['packet_offset'] + 16:entry['packet_offset'] + 20], b'$PS1')
                    self.assertEqual(int.from_bytes(data[entry['offset']:entry['offset'] + 2], 'little'), size)

    def test_corrupt_root_or_slot_checksums_do_not_create_candidates(self) -> None:
        data = self.images[0]
        for offset in (0x20004, 0x12000):
            raw = bytearray(data)
            raw[offset] ^= 1
            self.assertEqual([e['offset'] for e in discover(raw)], [0x1d4920])
        raw = bytearray(data)
        raw[0x2004] ^= 1
        raw[0x3004] ^= 1
        self.assertEqual(discover(raw), [])

    def test_address_mode_entry_identity_and_bounds_are_not_guessed(self) -> None:
        data = self.images[0]
        primary = discover(data)[0]
        at = 0x20000 + 16 + primary['entry_index'] * 16
        mutations = ((0, '<I', 0x147), (4, '<I', 0x123),
                     (8, '<Q', (2 << 62) | 0xd4800),
                     (8, '<Q', (3 << 62) | len(data)))
        for relative, fmt, value in mutations:
            with self.subTest(relative=relative, value=value):
                raw = bytearray(data)
                struct.pack_into(fmt, raw, at + relative, value)
                self.repair_directory(raw, 0x20000)
                self.assertEqual([e['offset'] for e in discover(raw)], [0x1d4920])

    def test_payload_signature_revision_and_size_must_fit_the_entry(self) -> None:
        data = self.images[0]
        entry = discover(data)[0]
        for offset, value in ((entry['packet_offset'] + 16, 0),
                              (entry['offset'] + 2, 99), (entry['offset'] + 3, 1),
                              (entry['offset'] + 1, 0xff)):
            with self.subTest(offset=offset):
                raw = bytearray(data)
                raw[offset] = value
                self.assertEqual([e['offset'] for e in discover(raw)], [0x1d4920])

    def test_unreferenced_magic_does_not_become_a_powerplay_table(self) -> None:
        raw = bytearray(self.images[0])
        source = discover(raw)[0]
        raw[0x2004] ^= 1
        raw[0x3004] ^= 1
        raw[0x18000:0x18000 + 0x1800] = raw[source['packet_offset']:source['packet_offset'] + 0x1800]
        self.assertEqual(discover(raw), [])
        self.assertEqual(discover(b'\0' * 512), [])


if __name__ == '__main__':
    unittest.main()
