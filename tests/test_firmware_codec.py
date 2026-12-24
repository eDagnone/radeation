import contextlib
import hashlib
import io
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from radeation_cli.project import context, native
from radeation_cli.project import firmware_codec as codec


def python_kernel():
    """Run the codec without the compiled kernel."""
    return mock.patch.object(native, 'load', return_value=None)


def outcome(stream):
    try:
        return context.decompress(stream)
    except ValueError as error:
        return str(error)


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
            if len(raw) < 5000:  # The Python kernel takes seconds for the last one.
                with python_kernel():
                    self.assertEqual(context.compress(raw), stream)
                    self.assertEqual(context.decompress(stream), raw)

    def test_kernels_agree_on_damaged_streams(self):
        rng = random.Random(7)
        raw = rng.randbytes(60) * 3 + bytes(200) + b'ATOMBIOS' * 9
        stream = context.compress(raw)
        damaged = [stream[:rng.randrange(8, len(stream))] for _ in range(10)]
        for _ in range(30):
            bad = bytearray(stream)
            bad[rng.randrange(4, len(bad))] ^= rng.randrange(1, 256)
            damaged.append(bytes(bad))
        damaged += [rng.randrange(3000).to_bytes(4, 'big') + rng.randbytes(40) for _ in range(20)]
        damaged += [(3000).to_bytes(4, 'big') + bytes([fill]) * 60 for fill in (0, 127, 128, 255)]
        compiled = [outcome(stream) for stream in damaged]
        self.assertIn('Truncated firmware payload', compiled)
        self.assertIn('Invalid firmware payload ending', compiled)
        with python_kernel():
            self.assertEqual([outcome(stream) for stream in damaged], compiled)

    def test_edge_sizes(self):
        for raw in (b'', b'x', b'abcd' * 2, bytes(5000), b'\xff' * 5000,
                    random.Random(1).randbytes(5000)):
            stream = context.compress(raw)
            self.assertEqual(context.decompress(stream), raw)
            for bad in (stream[:-1], stream + b'\0'):
                with self.assertRaises(ValueError):
                    context.decompress(bad)


class NativeKernelTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        self.load = native.load.__wrapped__  # Without the per-process cache.
        if not native.shutil.which('cc'):
            self.skipTest('needs a C compiler')

    def environment(self, **values):
        return mock.patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.cache), **values})

    def test_compiles_once_and_replaces_damage(self):
        with self.environment():
            self.assertIsNotNone(self.load())
            library, = (self.cache / 'radeation').iterdir()
            with mock.patch.object(native.subprocess, 'run', side_effect=AssertionError):
                self.assertIsNotNone(self.load())
        # A new path, since dlopen reuses a library that is already loaded.
        other = self.cache / 'other'
        damaged = other / 'radeation' / library.name
        damaged.parent.mkdir(parents=True)
        damaged.write_bytes(b'damaged')
        with self.environment(XDG_CACHE_HOME=str(other)):
            self.assertIsNotNone(self.load())
        self.assertGreater(damaged.stat().st_size, 1000)

    def test_works_without_a_cache_directory(self):
        blocked = self.cache / 'file'
        blocked.write_bytes(b'')
        with self.environment(XDG_CACHE_HOME=str(blocked)):
            self.assertIsNotNone(self.load())

    def test_reports_a_missing_or_broken_compiler(self):
        compiler = self.cache / 'cc'
        for script in (None, '#!/bin/sh\nexit 1\n', '#!/bin/sh\nexit 0\n'):
            if script:
                compiler.write_text(script)
                compiler.chmod(0o755)
            with self.subTest(script=script), self.environment(PATH=str(self.cache)), \
                    contextlib.redirect_stderr(io.StringIO()) as output:
                self.assertIsNone(self.load())
                self.assertIn('No working C compiler', output.getvalue())


if __name__ == '__main__':
    unittest.main()
