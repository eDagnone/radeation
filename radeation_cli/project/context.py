"""Lossless context-mixing codec for firmware images.

Each byte is coded one bit at a time. Several contexts each estimate the next
bit, a gated logistic mixer combines them, and adaptive maps correct the result:

    logit(p) = ln(p / (1 - p))        p = logistic(sum(w[i] * logit(p[i])))
    w[i] += rate * logit(p[i]) * (bit - p)

An arithmetic coder then spends -log2(p) bits. Long repeats, such as padding,
take one yes/no decision per byte instead. Encoder and decoder run the same
integer arithmetic, so streams do not depend on the platform.

context.c holds the same algorithm and normally does the work. _run() below is the
reference and the fallback without a C compiler, about 200 times slower.

Background: https://mattmahoney.net/dc/dce.html (sections 3.2 and 4).
Stream: big-endian 32-bit output length, then the arithmetic code. Any change to
the constants, contexts or update rules changes the format.
"""
import math
import mmap
from array import array
from ctypes import c_int32, c_ubyte

from . import native

LIMIT = 16 << 20
CONTEXTS = 7
INPUTS = 2 * CONTEXTS + 2
CLIP = 2815  # Logits are fixed point with 8 fractional bits.
ROWS = 4096  # Weight rows per mixer.
STEPS = 24  # Interpolation points per correction curve.
MIN_REPEAT = 4
LONG_REPEAT = 24
COUNT_LIMIT = 30
FRESH = 0x80000100  # Probability one half, empty history, no observations.


def _table(values):
    return (c_int32 * len(values))(*values)


LOGIT = _table([round(256 * math.log((i + .5) / (4095.5 - i))) for i in range(4096)])
LOGISTIC = _table([round(65536 / (1 + math.exp(-i / 256))) for i in range(-CLIP, CLIP + 1)])
RATE = _table([655360 // (10 * n + 13) for n in range(COUNT_LIMIT + 1)])


def _clip(x):
    return -CLIP if x < -CLIP else CLIP if x > CLIP else x


def _hash(h):
    h = (h * 0x9E3779B1) & 0xffffffff
    h ^= h >> 15
    h = (h * 0x85EBCA6B) & 0xffffffff
    return h ^ (h >> 13)


def _dot(x, weights):
    total = sum([a * (b >> 4) for a, b in zip(x, weights)])
    return _clip(((total + 0x80000000 & 0xffffffff) - 0x80000000) >> 12)  # Wraps at 32 bits.


def _run(raw, coded, reading, bits):
    """Fill coded from raw, or raw from coded. Return the coded length."""
    mask = (1 << bits) - 1
    logit, logistic, rate = list(LOGIT), list(LOGISTIC), list(RATE)
    # Per context: buckets of 16 cells. Cell 0 is the bucket's tag, the others hold
    # a 16-bit probability, 8-bit recent history and 8-bit count.
    cells = array('I', [0]) * (CONTEXTS * 16 << bits)
    fresh = array('I', [FRESH] * 15)
    # Per context: probability of a one after each recent bit history. A leading
    # one marks the history's length.
    history = [0] * 256
    for h in range(1, 256):
        n, ones = h.bit_length() - 1, bin(h).count('1') - 1
        history[h] = 65536 * (10 * ones + 4) // (10 * n + 8)
    history = [history[:] for _ in range(CONTEXTS)]
    weights = [[8000] * INPUTS for _ in range(3 * ROWS)]
    curve = [logistic[_clip((j - STEPS // 2) * 256) + CLIP] for j in range(STEPS)]
    corrections = [curve[:] for _ in range(2 * 4096)]
    repeat = [65536 - 32768 // (i + 2) for i in range(64)]
    long_repeat = [65000] * 64
    links = [-1] * (1 << 18)
    low, high, value, offset = 0, 0xffffffff, 0, 0
    if reading:
        for i in range(4):
            value = value << 8 | coded[i]
    recent = 0  # Last four bytes, newest lowest.
    source = length = 0  # Position and length of the current repeat.

    def code(bit, p):
        """Code one bit with probability p / 65536 of being one. Return the bit."""
        nonlocal low, high, value, offset
        middle = low + (((high - low) * p) >> 16)
        if reading:
            bit = int(value <= middle)
        if bit:
            high = middle
        else:
            low = middle + 1
        while (low ^ high) >> 24 == 0:
            if reading:
                if offset + 4 >= len(coded):
                    raise ValueError('Truncated firmware payload')
                value = (value & 0xffffff) << 8 | coded[offset + 4]
            else:
                coded[offset] = low >> 24
            offset += 1
            low = (low & 0xffffff) << 8
            high = (high & 0xffffff) << 8 | 255
        return bit

    def find(c, h):
        """Find or claim the bucket for a context hash."""
        tag = h >> 8 | 1
        slot = (c << bits | (h * 0x2545F491) >> 7 & mask) << 4
        if cells[slot] == tag:
            return slot
        other = slot ^ 16
        if cells[other] == tag:
            return other
        if (cells[other + 1] & 255) < (cells[slot + 1] & 255):
            slot = other
        cells[slot] = tag
        cells[slot + 1:slot + 16] = fresh
        return slot

    for pos in range(len(raw)):
        if pos >= MIN_REPEAT:
            link = _hash(recent) >> 14
            if length == 0:
                source = links[link]
                while (length < 400 and length < source
                       and raw[source - 1 - length] == raw[pos - 1 - length]):
                    length += 1
                if length < MIN_REPEAT:
                    length = 0
            links[link] = pos
        expected = raw[source] if length else 0

        byte = -1
        if length >= LONG_REPEAT:
            slot = min(63, length >> 4)
            p = long_repeat[slot]
            if code(raw[pos] == expected, p):
                long_repeat[slot] += (65535 - p) >> 5
                byte = expected
            else:
                long_repeat[slot] -= p >> 5
                length = 0

        if byte < 0:
            c1 = recent & 255
            c2 = recent >> 8 & 255
            hashes = (0, c1, c2, recent & 0xffff, recent & 0xffe0, recent & 0xff00ff, recent & 0xffff0000)
            strength = min(15, 1 + (length >> 1)) if length else 0
            pair = _hash((recent & 0xffff) << 8)
            prefix = node = 1  # Bits so far in this byte and in this nibble.
            for plane in range(7, -1, -1):
                if plane == 7 or plane == 3:
                    node = 1
                    salt = prefix * 0x1F35A7BD if plane == 3 else 0
                    base = [find(c, _hash(h + c * 0x3C6EF372 + 1 + salt)) for c, h in enumerate(hashes)]

                x = []
                for slot, seen in zip(base, history):
                    cell = cells[slot + node]
                    x += logit[cell >> 20], logit[seen[cell >> 8 & 255] >> 4]
                predicted = expected >> plane & 1
                trust = min(63, length)
                s = logit[repeat[trust] >> 4] if length else 0
                x += s if predicted else -s, 256

                # Three weight rows: repeat state, partial byte, older byte.
                rows = [(w, _dot(x, w)) for w in (weights[(strength * 2 + predicted) * 8 + plane],
                                                  weights[ROWS + prefix + 256 * (c1 >> 5)],
                                                  weights[2 * ROWS + c2])]
                mixed = sum([s for _, s in rows]) // 3

                at = max(0, min((STEPS - 1) * 256 - 1, mixed + STEPS // 2 * 256))
                step, part = at >> 8, at & 255
                a = corrections[prefix | strength << 8]
                b = corrections[4096 + (_hash(pair + prefix) & 4095)]
                pa = (a[step] * (256 - part) + a[step + 1] * part) >> 8
                pb = (b[step] * (256 - part) + b[step + 1] * part) >> 8
                p = (2 * logistic[mixed + CLIP] + pa + pb + 2) >> 2
                bit = code(raw[pos] >> plane & 1, min(65535, max(1, p)))

                target = bit * 65535
                for w, s in rows:
                    error = target - logistic[s + CLIP]
                    w[:] = [v + ((i * error + 8192) >> 14) for i, v in zip(x, w)]
                step += part >> 7
                a[step] += (target - a[step]) >> 4
                b[step] += (target - b[step]) >> 4
                if length:
                    if bit == predicted:
                        repeat[trust] += (65535 - repeat[trust]) >> 6
                    else:
                        repeat[trust] -= repeat[trust] >> 6
                        length = 0
                for slot, seen in zip(base, history):
                    cell = cells[slot + node]
                    q, h, n = cell >> 16, cell >> 8 & 255, cell & 255
                    seen[h] += (target - seen[h]) >> 6
                    q += ((target - q) * rate[n]) >> 16
                    h = h << 1 | bit
                    if h > 255:
                        h = h & 127 | 128  # Keep the last seven bits.
                    cells[slot + node] = q << 16 | h << 8 | min(COUNT_LIMIT, n + 1)
                node = node * 2 + bit
                prefix = prefix * 2 + bit
            byte = prefix & 255

        if reading:
            raw[pos] = byte
        if length:
            length = min(length + 1, 65535)
            source += 1
        recent = (recent << 8 | byte) & 0xffffffff

    if reading:
        if offset + 4 != len(coded) or value != high:
            raise ValueError('Invalid firmware payload ending')
    else:
        for i in range(4):
            coded[offset + i] = high >> (24 - 8 * i) & 255
    return offset + 4


def _process(raw, coded, reading, bits):
    kernel = native.load()
    if kernel is None:
        return _run(raw, coded, reading, bits)
    size = kernel(raw, len(raw), coded, len(coded), reading, bits, LOGIT, LOGISTIC, RATE)
    if size == -1:
        raise ValueError('Truncated firmware payload')
    if size == -2:
        raise ValueError('Invalid firmware payload ending')
    if size == -3:
        raise MemoryError('Not enough memory for the firmware codec')
    return size


def _bits(size: int) -> int:
    return max(8, size.bit_length() - 3)


def compress(data: bytes) -> bytes:
    if len(data) > LIMIT:
        raise ValueError('Firmware is too large')
    # At most 9 decisions of 16 bits per byte, plus coder rounding. Untouched
    # pages of the mapping take no memory.
    space = mmap.mmap(-1, len(data) * 20 + 64)
    coded = (c_ubyte * len(space)).from_buffer(space)
    size = _process(bytes(data), coded, False, _bits(len(data)))
    return len(data).to_bytes(4, 'big') + space[:size]


def decompress(data: bytes) -> bytes:
    size = int.from_bytes(data[:4], 'big')
    if len(data) < 8 or size > LIMIT:
        raise ValueError('Invalid firmware payload length')
    raw = (c_ubyte * size)()
    _process(raw, bytes(data[4:]), True, _bits(size))
    return bytes(raw)
