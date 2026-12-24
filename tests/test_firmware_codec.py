import hashlib
import json
import random
import unittest

from radeation_cli.project import context
from radeation_cli.project import firmware_codec as codec


class FirmwareCodecTests(unittest.TestCase):
    def test_partial_blocks_and_json(self):
        for length in range(68):
            for data in (bytes(length), b'\xff' * length, bytes(range(length))):
                text = codec.base92(data)
                self.assertEqual(json.dumps(text), '"' + text + '"')
                self.assertEqual(codec.unbase92(text), data)

    def test_reject_invalid_payloads(self):
        packed = codec.pack(bytes(range(256)))
        for bad in ('', 'x', '0!', '0  ', '0~~', packed[:-2], packed + '!!'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                codec.unpack(bad)

    def test_stream_format(self):
        # A changed digest means existing project files can no longer be read.
        for raw, digest in [
            (b'hello world',
             'd16d2fc3ee85c43b7a48f41471d5086617fa432e99bc361aa10f43189af7af5b'),
            (bytes(range(256)) * 10,
             'e3527a0a2b653bebae835777386150973e43abcb75cae3adffc878bfe802250d'),
            (random.Random(123).randbytes(5000) + bytes(3000),
             '598384beea7c8f5180c02f45c45dfa5e9cd70eae00d8841e8f63f793c6929021'),
        ]:
            stream = context.compress(raw)
            self.assertEqual(context.decompress(stream), raw)
            self.assertEqual(hashlib.sha256(stream).hexdigest(), digest)

    def test_edge_sizes(self):
        for raw in (b'', b'x', b'abcd' * 2, bytes(5000), b'\xff' * 5000,
                    random.Random(1).randbytes(5000)):
            stream = context.compress(raw)
            self.assertEqual(context.decompress(stream), raw)
            for bad in (stream[:-1], stream + b'\0'):
                with self.assertRaises(ValueError):
                    context.decompress(bad)
