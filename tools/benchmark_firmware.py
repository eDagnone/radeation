"""From repo root run python -m tools.benchmark_firmware > standard.csv.
Install brotli, pyppmd and zstandard. For the second pass add --extra and
install pyzpaq. All sizes count Base85 characters except project92, which
counts the actual project payload.
"""
import base64
import bz2
import csv
import functools
import itertools
import lzma
import multiprocessing
from pathlib import Path
import re
import sys

from radeation_cli.project import firmware_codec

import brotli
import pyppmd
import zstandard


def varint(n):
    return bytes([(n & 127) | 128]) + varint(n >> 7) if n >= 128 else bytes([n])


def runs(data, mode):
    if mode == 'whole':
        return data
    if mode in ('tail', 'edges'):
        end = len(data.rstrip(data[-1:])) if data[-1] in (0, 255) else len(data)
        start = len(data) - len(data.lstrip(data[:1])) if mode == 'edges' and data[0] in (0, 255) else 0
        spans = [(a, b) for a, b in ((0, min(start, end)), (end, len(data))) if b > a]
    else:
        pattern = rb'\x00{%d,}|\xff{%d,}' % (mode, mode)
        spans = [m.span() for m in re.finditer(pattern, data)]
    header = bytearray(varint(len(spans)))
    body = bytearray()
    pos = 0
    for a, b in spans:
        header += varint(a - pos) + varint(2 * (b - a) + (data[a] == 255))
        body += data[pos:a]
        pos = b
    return bytes(header + body + data[pos:])


def restore(data):
    stream = iter(data)

    def number():
        b = next(stream)
        return b if b < 128 else (b & 127) + 128 * number()

    spans = [(number(), number()) for _ in range(number())]
    result = bytearray()
    for gap, run in spans:
        result.extend(itertools.islice(stream, gap))
        result.extend(bytes([255 * (run & 1)]) * (run >> 1))
    return bytes(result) + bytes(stream)


def codecs():
    if '--extra' in sys.argv:
        import zpaq
        yield 'zpaq', zpaq.compress, zpaq.decompress
        return
    yield 'xz', lzma.compress, lzma.decompress
    for lc, pb in [(3, 2), (3, 0), (2, 0), (0, 0), (1, 0), (3, 1)]:
        options = dict(format=lzma.FORMAT_RAW, filters=[dict(id=lzma.FILTER_LZMA1,
                       dict_size=1 << 22, lc=lc, pb=pb, nice_len=273)])
        yield f'lz{lc}{pb}', functools.partial(lzma.compress, **options), functools.partial(lzma.decompress, **options)
    yield 'bz2', bz2.compress, bz2.decompress
    yield 'brotli', brotli.compress, brotli.decompress
    yield 'zstd', zstandard.ZstdCompressor(level=22).compress, zstandard.ZstdDecompressor().decompress
    for order in (4, 8):
        options = dict(max_order=order, mem_size=16 << 20, variant='I')
        yield f'ppmd{order}', functools.partial(pyppmd.compress, **options), functools.partial(pyppmd.decompress, **options)


def measure(path):
    data = path.read_bytes()
    row = dict(path=str(path), size=len(data))
    if '--extra' not in sys.argv:
        payload = firmware_codec.pack(data)
        assert firmware_codec.unpack(payload) == data
        row['project92'] = len(payload)
    for name, encode, decode in codecs():
        modes = ['whole', 'tail', 'edges', 16, 32, 64, 128, 256, 512, 1024, 4096]
        if name not in ('xz', 'lz30', 'brotli', 'zstd', 'ppmd4'):
            modes = ['whole', 32, 256] if name == 'zpaq' else ['whole']
        cache = {}
        for mode in modes:
            raw = runs(data, mode)
            if raw not in cache:
                packed = base64.b85encode(encode(raw))
                assert decode(base64.b85decode(packed)) == raw
                cache[raw] = len(packed)
            assert (raw if mode == 'whole' else restore(raw)) == data
            row[f'{name}_{mode}'] = cache[raw]
    return row


if __name__ == '__main__':
    paths = sorted((p for p in Path('bios').rglob('*') if p.suffix.lower() in ('.rom', '.bin', '.vbi')),
                   key=lambda p: -p.stat().st_size)
    with multiprocessing.Pool(10) as pool:
        for index, row in enumerate(pool.imap_unordered(measure, paths)):
            if not index:
                writer = csv.DictWriter(sys.stdout, fieldnames=row, lineterminator='\n')
                writer.writeheader()
            writer.writerow(row)
            sys.stdout.flush()
