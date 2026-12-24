"""Lossless context-mixing codec for firmware images.

Each byte is coded one bit at a time. Several contexts each estimate the next
bit, a gated logistic mixer combines them, and adaptive maps correct the result:

    logit(p) = ln(p / (1 - p))        p = logistic(sum(w[i] * logit(p[i])))
    w[i] += rate * logit(p[i]) * (bit - p)

An arithmetic coder then spends -log2(p) bits. Long repeats, such as padding,
take one yes/no decision per byte instead. Encoder and decoder run the same
integer arithmetic, so streams do not depend on the platform.

Background: https://mattmahoney.net/dc/dce.html (sections 3.2 and 4).
Stream: big-endian 32-bit output length, then the arithmetic code. Any change to
the constants, contexts or update rules below changes the format.
"""
import math

import numpy as np
from numba import njit

LIMIT = 16 << 20
CONTEXTS = 7
INPUTS = 2 * CONTEXTS + 2  # Sixteen 32-bit lanes; _dot and _learn vectorize.
CLIP = 2815  # Logits are fixed point with 8 fractional bits.
ROWS = 4096  # Weight rows per mixer.
STEPS = 24  # Interpolation points per correction curve.
MIN_REPEAT = 4
LONG_REPEAT = 24
COUNT_LIMIT = 30
FRESH = 0x80000100  # Probability one half, empty history, no observations.

LOGIT = np.array([round(256 * math.log((i + .5) / (4095.5 - i))) for i in range(4096)], np.int32)
LOGISTIC = np.array([round(65536 / (1 + math.exp(-i / 256))) for i in range(-CLIP, CLIP + 1)], np.int32)
RATE = np.array([655360 // (10 * n + 13) for n in range(COUNT_LIMIT + 1)], np.int32)


@njit(inline='always')
def _clip(x):
    return -CLIP if x < -CLIP else CLIP if x > CLIP else x


@njit(inline='always')
def _hash(h):
    h = (h * 0x9E3779B1) & 0xffffffff
    h ^= h >> 15
    h = (h * 0x85EBCA6B) & 0xffffffff
    return h ^ (h >> 13)


# Slices and len() keep these loops in a form that LLVM vectorizes.
@njit(inline='always')
def _dot(x, weights, row):
    w = weights[row:row + INPUTS]
    total = np.int32(0)
    for i in range(len(x)):
        total = np.int32(total + np.int32(x[i] * (w[i] >> 4)))
    return _clip(int(total) >> 12)


@njit(inline='always')
def _learn(x, weights, row, error):
    w = weights[row:row + INPUTS]
    e = np.int32(error)
    for i in range(len(x)):
        w[i] += np.int32(np.int32(x[i] * e) + np.int32(8192)) >> 14


@njit(inline='always')
def _code(state, coded, reading, bit, p):
    """Code one bit with probability p / 65536 of being one. Return the bit."""
    low, high, value, offset = state[0], state[1], state[2], state[3]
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
    state[0], state[1], state[2], state[3] = low, high, value, offset
    return bit


@njit(inline='always')
def _find(cells, c, h, mask):
    """Find or claim the 16-cell bucket for a context hash. Cell 0 is its tag."""
    tag = h >> 8 | 1
    slot = ((h * 0x2545F491) >> 7 & mask) << 4
    if cells[c, slot] == tag:
        return slot
    other = slot ^ 16
    if cells[c, other] == tag:
        return other
    if (cells[c, other + 1] & 255) < (cells[c, slot + 1] & 255):
        slot = other
    cells[c, slot] = tag
    for k in range(1, 16):
        cells[c, slot + k] = FRESH
    return slot


@njit(cache=True, nogil=True)
def _run(raw, coded, reading, bits):
    """Fill coded from raw, or raw from coded. Return the coded length."""
    mask = (1 << bits) - 1
    # Per context: 16-bit probability, 8-bit recent history, 8-bit count.
    cells = np.zeros((CONTEXTS, 16 << bits), np.uint32)
    # Per context: probability of a one after each recent bit history. A leading
    # one marks the history's length.
    history = np.zeros((CONTEXTS, 256), np.int32)
    for h in range(1, 256):
        n = ones = 0
        while h >> (n + 1):
            ones += (h >> n) & 1
            n += 1
        history[:, h] = 65536 * (10 * ones + 4) // (10 * n + 8)
    weights = np.full(3 * ROWS * INPUTS, 8000, np.int32)
    corrections = np.empty((2 * 4096, STEPS), np.int32)
    for j in range(STEPS):
        corrections[:, j] = LOGISTIC[_clip((j - STEPS // 2) * 256) + CLIP]
    repeat = np.array([65536 - 32768 // (i + 2) for i in range(64)], np.int32)
    long_repeat = np.full(64, 65000, np.int32)
    links = np.full(1 << 18, -1, np.int32)
    x = np.zeros(INPUTS, np.int32)
    x[INPUTS - 1] = 256
    hashes = np.zeros(CONTEXTS, np.int64)
    base = np.zeros(CONTEXTS, np.int64)
    state = np.array([0, 0xffffffff, 0, 0], np.int64)
    if reading:
        for i in range(4):
            state[2] = state[2] << 8 | coded[i]
    recent = 0  # Last four bytes, newest lowest.
    source = length = 0  # Position and length of the current repeat.

    for pos in range(len(raw)):
        if pos >= MIN_REPEAT:
            link = _hash(recent) >> 14
            if length == 0:
                source = links[link]
                if source >= 0:
                    while (length < 400 and length < source
                           and raw[source - 1 - length] == raw[pos - 1 - length]):
                        length += 1
                    if length < MIN_REPEAT:
                        length = 0
            links[link] = pos
        expected = int(raw[source]) if length else 0

        byte = -1
        if length >= LONG_REPEAT:
            slot = min(63, length >> 4)
            p = int(long_repeat[slot])
            if _code(state, coded, reading, int(raw[pos] == expected), p):
                long_repeat[slot] += (65535 - p) >> 5
                byte = expected
            else:
                long_repeat[slot] -= p >> 5
                length = 0

        if byte < 0:
            c1 = recent & 255
            c2 = recent >> 8 & 255
            hashes[0] = 0
            hashes[1] = c1
            hashes[2] = c2
            hashes[3] = recent & 0xffff
            hashes[4] = recent & 0xffe0
            hashes[5] = recent & 0xff00ff
            hashes[6] = recent & 0xffff0000
            strength = min(15, 1 + (length >> 1)) if length else 0
            pair = _hash((recent & 0xffff) << 8)
            prefix = node = 1  # Bits so far in this byte and in this nibble.
            for plane in range(7, -1, -1):
                if plane == 7 or plane == 3:
                    node = 1
                    salt = prefix * 0x1F35A7BD if plane == 3 else 0
                    for c in range(CONTEXTS):
                        h = _hash((hashes[c] + c * 0x3C6EF372 + 1 + salt) & 0xffffffff)
                        base[c] = _find(cells, c, h, mask)

                for c in range(CONTEXTS):
                    cell = int(cells[c, base[c] + node])
                    x[2 * c] = LOGIT[cell >> 20]
                    x[2 * c + 1] = LOGIT[history[c, cell >> 8 & 255] >> 4]
                predicted = expected >> plane & 1
                trust = min(63, length)
                if length:
                    s = LOGIT[repeat[trust] >> 4]
                    x[INPUTS - 2] = s if predicted else -s
                else:
                    x[INPUTS - 2] = 0

                # Three weight rows: repeat state, partial byte, older byte.
                w0 = ((strength * 2 + predicted) * 8 + plane) * INPUTS
                w1 = (ROWS + prefix + 256 * (c1 >> 5)) * INPUTS
                w2 = (2 * ROWS + c2) * INPUTS
                s0 = _dot(x, weights, w0)
                s1 = _dot(x, weights, w1)
                s2 = _dot(x, weights, w2)
                mixed = (s0 + s1 + s2) // 3

                at = max(0, min((STEPS - 1) * 256 - 1, mixed + STEPS // 2 * 256))
                step, part = at >> 8, at & 255
                a = prefix | strength << 8
                b = 4096 + (_hash(pair + prefix) & 4095)
                pa = (int(corrections[a, step]) * (256 - part) + int(corrections[a, step + 1]) * part) >> 8
                pb = (int(corrections[b, step]) * (256 - part) + int(corrections[b, step + 1]) * part) >> 8
                p = (2 * int(LOGISTIC[mixed + CLIP]) + pa + pb + 2) >> 2
                p = min(65535, max(1, p))
                bit = _code(state, coded, reading, int(raw[pos]) >> plane & 1, p)

                target = bit * 65535
                _learn(x, weights, w0, target - int(LOGISTIC[s0 + CLIP]))
                _learn(x, weights, w1, target - int(LOGISTIC[s1 + CLIP]))
                _learn(x, weights, w2, target - int(LOGISTIC[s2 + CLIP]))
                step += part >> 7
                corrections[a, step] += (target - corrections[a, step]) >> 4
                corrections[b, step] += (target - corrections[b, step]) >> 4
                if length:
                    if bit == predicted:
                        repeat[trust] += (65535 - repeat[trust]) >> 6
                    else:
                        repeat[trust] -= repeat[trust] >> 6
                        length = 0
                for c in range(CONTEXTS):
                    cell = int(cells[c, base[c] + node])
                    q, h, n = cell >> 16, cell >> 8 & 255, cell & 255
                    history[c, h] += (target - history[c, h]) >> 6
                    q += ((target - q) * int(RATE[n])) >> 16
                    h = h << 1 | bit
                    if h > 255:
                        h = h & 127 | 128  # Keep the last seven bits.
                    cells[c, base[c] + node] = q << 16 | h << 8 | min(COUNT_LIMIT, n + 1)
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
        if state[3] + 4 != len(coded) or state[2] != state[1]:
            raise ValueError('Invalid firmware payload ending')
    else:
        for i in range(4):
            coded[state[3] + i] = state[1] >> (24 - 8 * i) & 255
    return state[3] + 4


def _bits(size: int) -> int:
    return max(8, size.bit_length() - 3)


def compress(data: bytes) -> bytes:
    if len(data) > LIMIT:
        raise ValueError('Firmware is too large')
    # At most 9 decisions of 16 bits per byte, plus coder rounding.
    coded = np.empty(len(data) * 20 + 64, np.uint8)
    size = _run(np.frombuffer(data, np.uint8).copy(), coded, False, _bits(len(data)))
    return len(data).to_bytes(4, 'big') + coded[:size].tobytes()


def decompress(data: bytes) -> bytes:
    size = int.from_bytes(data[:4], 'big')
    if len(data) < 8 or size > LIMIT:
        raise ValueError('Invalid firmware payload length')
    raw = np.zeros(size, np.uint8)
    _run(raw, np.frombuffer(data, np.uint8, offset=4).copy(), True, _bits(size))
    return raw.tobytes()
