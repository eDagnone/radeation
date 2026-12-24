import json
import lzma
import random
import unittest

from radeation_cli.project import firmware_codec as codec


class FirmwareCodecTests(unittest.TestCase):
    def test_partial_blocks_and_json(self):
        for length in range(68):
            for data in (bytes(length), b'\xff' * length, bytes(range(length))):
                text = codec.base92(data)
                self.assertEqual(json.dumps(text), '"' + text + '"')
                self.assertEqual(codec.unbase92(text), data)

    def test_round_trip(self):
        for raw in (b'', b'x', bytes(5000), random.Random(1).randbytes(5000), bytes(codec.LIMIT)):
            self.assertEqual(codec.unpack(codec.pack(raw)), raw)

    def test_reject_invalid_payloads(self):
        packed = codec.pack(bytes(range(256)))
        stream = codec.unbase92(packed)
        for bad in (None, '', 'x', '0!', '0  ', '0~~', packed[:-2], packed + '!!',
                    codec.base92(stream[:-1]), codec.base92(stream + b'\0'),
                    codec.base92(lzma.compress(bytes(codec.LIMIT + 1)))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                codec.unpack(bad)
        with self.assertRaises(ValueError):
            codec.pack(bytes(codec.LIMIT + 1))


if __name__ == '__main__':
    unittest.main()
