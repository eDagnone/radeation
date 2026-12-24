import random
import struct
import os
import unittest
from pathlib import Path

from radeation_cli.binary import BiosError
from radeation_cli.rabit_integrity import _des, _Rom, _rotate_checksum, _sha0, normalize


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
CAPTURES = Path(os.environ.get('RADEATION_RABIT_CAPTURES', ROOT / 'tools/external/rabit/runtime'))
SAMPLES = ('X1800XT.PowerColor.256.051123.rom', 'X550.RV370.256.050809.rom', 'R9700.R300.021024.rom')


class CryptoTests(unittest.TestCase):
    def test_rotate_checksum_matches_native_byte_loop(self) -> None:
        generator = random.Random(0)
        for length in (*range(260), 511, 512, 513, 4095, 53248, 65536):
            for data in (generator.randbytes(length), bytes(length // 2) + b'\xff' * (length - length // 2)):
                expected = 0
                for byte in data:
                    expected = ((expected << 1 | expected >> 31) & 0xffffffff) ^ byte
                with self.subTest(length=length):
                    self.assertEqual(_rotate_checksum(data), expected)

    def test_sha0_published_vectors(self) -> None:
        for message, expected in (
                (b'', 'f96cea198ad1dd5617ac084a3d92c6107708c0ef'),
                (b'abc', '0164b8a914cd2a5e74c4f7ff082c4d97f1edf880')):
            words = struct.unpack('<5I', _sha0(message))
            self.assertEqual(struct.pack('>5I', *words).hex(), expected)

    def test_des_known_answer(self) -> None:
        key = bytes.fromhex('133457799bbcdff1')
        clear = bytes.fromhex('0123456789abcdef')
        encrypted = bytes.fromhex('85e813540f0ab405')
        self.assertEqual(_des(clear, key), encrypted)
        self.assertEqual(_des(encrypted, key, False), clear)


@unittest.skipUnless(all((FIXTURES / name).exists() for name in SAMPLES),
                     'RaBiT eval BIOS fixtures are absent')
class IntegrityTests(unittest.TestCase):
    def test_original_secure_digests(self) -> None:
        for name, expected in (
                (SAMPLES[0], 'ceb4fdce0390f055c170a5fbf4fba9a1'),
                (SAMPLES[2], '1ad97cebd7bfd917835e0cea088b621b')):
            with self.subTest(name=name):
                rom = _Rom((FIXTURES / name).read_bytes())
                self.assertTrue(rom.secure())
                self.assertEqual(rom.digest().hex(), expected)
                self.assertEqual(_des(rom.check(rom.crc + 12, 16),
                                      bytes.fromhex('07450889ab45972c'), False),
                                 rom.digest())

    def test_idempotence_and_preserved_trailing_bytes(self) -> None:
        for name in SAMPLES:
            with self.subTest(name=name):
                source = (FIXTURES / name).read_bytes() + b'preserve trailing bytes'
                result = normalize(source)
                self.assertEqual(normalize(result), result)
                self.assertEqual(result[-23:], b'preserve trailing bytes')
                self.assertEqual(len(result), len(source))

    def test_edit_uses_source_key_and_updates_digest(self) -> None:
        source = (FIXTURES / SAMPLES[0]).read_bytes()
        changed = bytearray(source)
        changed[0xae0e:0xae12] = (60100).to_bytes(4, 'little')
        with self.assertRaisesRegex(BiosError, 'digest does not match'):
            normalize(bytes(changed))
        result = normalize(bytes(changed), source)
        self.assertEqual(result[0xae0e:0xae12], (60100).to_bytes(4, 'little'))
        self.assertNotEqual(result[0x261:0x271], source[0x261:0x271])
        self.assertEqual(normalize(result), result)

    def test_invalid_source_digest_is_rejected(self) -> None:
        source = bytearray((FIXTURES / SAMPLES[2]).read_bytes())
        source[0x1a5] ^= 1
        with self.assertRaisesRegex(BiosError, 'digest does not match'):
            normalize(bytes(source))

    def test_truncated_and_unterminated_scripts_are_rejected(self) -> None:
        source = (FIXTURES / SAMPLES[2]).read_bytes()
        for pointer, payload in ((0xc, b'\x01\x00'), (0x46, b'\x80\x80')):
            with self.subTest(pointer=pointer):
                changed = bytearray(source)
                changed[0x118 + pointer:0x11a + pointer] = (len(source) - 2).to_bytes(2, 'little')
                changed[-2:] = payload
                with self.assertRaisesRegex(BiosError, 'outside the declared ROM'):
                    normalize(bytes(changed), source)

    def test_matches_original_rabit_saved_images(self) -> None:
        for name, capture, clock_offset in (
                (SAMPLES[0], 'x1800-noop.rom', None),
                (SAMPLES[1], '39119-noop.rom', 0xa86),
                (SAMPLES[2], '7921-noop.rom', 0x8d8)):
            with self.subTest(name=name):
                path = CAPTURES / capture
                if not path.exists():
                    self.skipTest('Original RaBiT save captures are absent')
                source = (FIXTURES / name).read_bytes()
                expected = path.read_bytes()
                changed = bytearray(source)
                if clock_offset is not None:
                    changed[clock_offset:clock_offset + 2] = expected[clock_offset:clock_offset + 2]
                self.assertEqual(normalize(bytes(changed), source), expected)

    def test_truncated_rom_is_rejected(self) -> None:
        source = (FIXTURES / SAMPLES[0]).read_bytes()
        with self.assertRaisesRegex(BiosError, 'size exceeds'):
            normalize(source[:-1])


if __name__ == '__main__':
    unittest.main()
