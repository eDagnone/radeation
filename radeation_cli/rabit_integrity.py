"""RaBiT 2.2.1 SecureVBIOS digest and ROM integrity normalization.

Recovered from the shipped functions 0x40ae00 (SHA-0 payload), 0x405370
(DES key), 0x405fb0 (integrity), and 0x405ae0 (rotate/XOR checksum).
The historical digest detects accidental changes; it provides no authenticity.
"""
from __future__ import annotations

import struct
from functools import lru_cache

from .binary import BiosError

_MASK = 0xffffffff

_PC1 = (
    56, 48, 40, 32, 24, 16, 8, 0, 57, 49, 41, 33, 25, 17, 9, 1,
    58, 50, 42, 34, 26, 18, 10, 2, 59, 51, 43, 35, 62, 54, 46, 38,
    30, 22, 14, 6, 61, 53, 45, 37, 29, 21, 13, 5, 60, 52, 44, 36,
    28, 20, 12, 4, 27, 19, 11, 3,
)

_ROT = (
    1, 2, 4, 6, 8, 10, 12, 14, 15, 17, 19, 21, 23, 25, 27, 28,
)

_PC2 = (
    13, 16, 10, 23, 0, 4, 2, 27, 14, 5, 20, 9, 22, 18, 11, 3,
    25, 7, 15, 6, 26, 19, 12, 1, 40, 51, 30, 36, 46, 54, 29, 39,
    50, 44, 32, 47, 43, 48, 38, 55, 33, 52, 45, 41, 49, 35, 28, 31,
)

_SP = (
    (
        0x01010400, 0x00000000, 0x00010000, 0x01010404, 0x01010004, 0x00010404, 0x00000004, 0x00010000,
        0x00000400, 0x01010400, 0x01010404, 0x00000400, 0x01000404, 0x01010004, 0x01000000, 0x00000004,
        0x00000404, 0x01000400, 0x01000400, 0x00010400, 0x00010400, 0x01010000, 0x01010000, 0x01000404,
        0x00010004, 0x01000004, 0x01000004, 0x00010004, 0x00000000, 0x00000404, 0x00010404, 0x01000000,
        0x00010000, 0x01010404, 0x00000004, 0x01010000, 0x01010400, 0x01000000, 0x01000000, 0x00000400,
        0x01010004, 0x00010000, 0x00010400, 0x01000004, 0x00000400, 0x00000004, 0x01000404, 0x00010404,
        0x01010404, 0x00010004, 0x01010000, 0x01000404, 0x01000004, 0x00000404, 0x00010404, 0x01010400,
        0x00000404, 0x01000400, 0x01000400, 0x00000000, 0x00010004, 0x00010400, 0x00000000, 0x01010004,
    ),
    (
        0x80108020, 0x80008000, 0x00008000, 0x00108020, 0x00100000, 0x00000020, 0x80100020, 0x80008020,
        0x80000020, 0x80108020, 0x80108000, 0x80000000, 0x80008000, 0x00100000, 0x00000020, 0x80100020,
        0x00108000, 0x00100020, 0x80008020, 0x00000000, 0x80000000, 0x00008000, 0x00108020, 0x80100000,
        0x00100020, 0x80000020, 0x00000000, 0x00108000, 0x00008020, 0x80108000, 0x80100000, 0x00008020,
        0x00000000, 0x00108020, 0x80100020, 0x00100000, 0x80008020, 0x80100000, 0x80108000, 0x00008000,
        0x80100000, 0x80008000, 0x00000020, 0x80108020, 0x00108020, 0x00000020, 0x00008000, 0x80000000,
        0x00008020, 0x80108000, 0x00100000, 0x80000020, 0x00100020, 0x80008020, 0x80000020, 0x00100020,
        0x00108000, 0x00000000, 0x80008000, 0x00008020, 0x80000000, 0x80100020, 0x80108020, 0x00108000,
    ),
    (
        0x00000208, 0x08020200, 0x00000000, 0x08020008, 0x08000200, 0x00000000, 0x00020208, 0x08000200,
        0x00020008, 0x08000008, 0x08000008, 0x00020000, 0x08020208, 0x00020008, 0x08020000, 0x00000208,
        0x08000000, 0x00000008, 0x08020200, 0x00000200, 0x00020200, 0x08020000, 0x08020008, 0x00020208,
        0x08000208, 0x00020200, 0x00020000, 0x08000208, 0x00000008, 0x08020208, 0x00000200, 0x08000000,
        0x08020200, 0x08000000, 0x00020008, 0x00000208, 0x00020000, 0x08020200, 0x08000200, 0x00000000,
        0x00000200, 0x00020008, 0x08020208, 0x08000200, 0x08000008, 0x00000200, 0x00000000, 0x08020008,
        0x08000208, 0x00020000, 0x08000000, 0x08020208, 0x00000008, 0x00020208, 0x00020200, 0x08000008,
        0x08020000, 0x08000208, 0x00000208, 0x08020000, 0x00020208, 0x00000008, 0x08020008, 0x00020200,
    ),
    (
        0x00802001, 0x00002081, 0x00002081, 0x00000080, 0x00802080, 0x00800081, 0x00800001, 0x00002001,
        0x00000000, 0x00802000, 0x00802000, 0x00802081, 0x00000081, 0x00000000, 0x00800080, 0x00800001,
        0x00000001, 0x00002000, 0x00800000, 0x00802001, 0x00000080, 0x00800000, 0x00002001, 0x00002080,
        0x00800081, 0x00000001, 0x00002080, 0x00800080, 0x00002000, 0x00802080, 0x00802081, 0x00000081,
        0x00800080, 0x00800001, 0x00802000, 0x00802081, 0x00000081, 0x00000000, 0x00000000, 0x00802000,
        0x00002080, 0x00800080, 0x00800081, 0x00000001, 0x00802001, 0x00002081, 0x00002081, 0x00000080,
        0x00802081, 0x00000081, 0x00000001, 0x00002000, 0x00800001, 0x00002001, 0x00802080, 0x00800081,
        0x00002001, 0x00002080, 0x00800000, 0x00802001, 0x00000080, 0x00800000, 0x00002000, 0x00802080,
    ),
    (
        0x00000100, 0x02080100, 0x02080000, 0x42000100, 0x00080000, 0x00000100, 0x40000000, 0x02080000,
        0x40080100, 0x00080000, 0x02000100, 0x40080100, 0x42000100, 0x42080000, 0x00080100, 0x40000000,
        0x02000000, 0x40080000, 0x40080000, 0x00000000, 0x40000100, 0x42080100, 0x42080100, 0x02000100,
        0x42080000, 0x40000100, 0x00000000, 0x42000000, 0x02080100, 0x02000000, 0x42000000, 0x00080100,
        0x00080000, 0x42000100, 0x00000100, 0x02000000, 0x40000000, 0x02080000, 0x42000100, 0x40080100,
        0x02000100, 0x40000000, 0x42080000, 0x02080100, 0x40080100, 0x00000100, 0x02000000, 0x42080000,
        0x42080100, 0x00080100, 0x42000000, 0x42080100, 0x02080000, 0x00000000, 0x40080000, 0x42000000,
        0x00080100, 0x02000100, 0x40000100, 0x00080000, 0x00000000, 0x40080000, 0x02080100, 0x40000100,
    ),
    (
        0x20000010, 0x20400000, 0x00004000, 0x20404010, 0x20400000, 0x00000010, 0x20404010, 0x00400000,
        0x20004000, 0x00404010, 0x00400000, 0x20000010, 0x00400010, 0x20004000, 0x20000000, 0x00004010,
        0x00000000, 0x00400010, 0x20004010, 0x00004000, 0x00404000, 0x20004010, 0x00000010, 0x20400010,
        0x20400010, 0x00000000, 0x00404010, 0x20404000, 0x00004010, 0x00404000, 0x20404000, 0x20000000,
        0x20004000, 0x00000010, 0x20400010, 0x00404000, 0x20404010, 0x00400000, 0x00004010, 0x20000010,
        0x00400000, 0x20004000, 0x20000000, 0x00004010, 0x20000010, 0x20404010, 0x00404000, 0x20400000,
        0x00404010, 0x20404000, 0x00000000, 0x20400010, 0x00000010, 0x00004000, 0x20400000, 0x00404010,
        0x00004000, 0x00400010, 0x20004010, 0x00000000, 0x20404000, 0x20000000, 0x00400010, 0x20004010,
    ),
    (
        0x00200000, 0x04200002, 0x04000802, 0x00000000, 0x00000800, 0x04000802, 0x00200802, 0x04200800,
        0x04200802, 0x00200000, 0x00000000, 0x04000002, 0x00000002, 0x04000000, 0x04200002, 0x00000802,
        0x04000800, 0x00200802, 0x00200002, 0x04000800, 0x04000002, 0x04200000, 0x04200800, 0x00200002,
        0x04200000, 0x00000800, 0x00000802, 0x04200802, 0x00200800, 0x00000002, 0x04000000, 0x00200800,
        0x04000000, 0x00200800, 0x00200000, 0x04000802, 0x04000802, 0x04200002, 0x04200002, 0x00000002,
        0x00200002, 0x04000000, 0x04000800, 0x00200000, 0x04200800, 0x00000802, 0x00200802, 0x04200800,
        0x00000802, 0x04000002, 0x04200802, 0x04200000, 0x00200800, 0x00000000, 0x00000002, 0x04200802,
        0x00000000, 0x00200802, 0x04200000, 0x00000800, 0x04000002, 0x04000800, 0x00000800, 0x00200002,
    ),
    (
        0x10001040, 0x00001000, 0x00040000, 0x10041040, 0x10000000, 0x10001040, 0x00000040, 0x10000000,
        0x00040040, 0x10040000, 0x10041040, 0x00041000, 0x10041000, 0x00041040, 0x00001000, 0x00000040,
        0x10040000, 0x10000040, 0x10001000, 0x00001040, 0x00041000, 0x00040040, 0x10040040, 0x10041000,
        0x00001040, 0x00000000, 0x00000000, 0x10040040, 0x10000040, 0x10001000, 0x00041040, 0x00040000,
        0x00041040, 0x00040000, 0x10041000, 0x00001000, 0x00000040, 0x10040040, 0x00001000, 0x00041040,
        0x10001000, 0x00000040, 0x10000040, 0x10040000, 0x10040040, 0x10000000, 0x00040000, 0x10001040,
        0x00000000, 0x10041040, 0x00040040, 0x10000040, 0x10040000, 0x10001000, 0x10001040, 0x00000000,
        0x10041040, 0x00041000, 0x00041000, 0x00001040, 0x00001040, 0x00040040, 0x10000000, 0x10041000,
    ),
)

@lru_cache(maxsize=510)
def _des_schedule(key, decrypt: bool = False) -> tuple:
    bits = [bool(key[position >> 3] & (0x80 >> (position & 7)))
            for position in _PC1]
    rounds = []
    for shift in _ROT:
        rotated = (bits[shift:28] + bits[:shift]
                   + bits[28 + shift:] + bits[28:28 + shift])
        words = []
        for positions in (_PC2[:24], _PC2[24:]):
            value = 0
            for position in positions:
                value = (value << 1) | int(rotated[position])
            words.append(value)
        left, right = words
        even = ((((left & 0xfc0) << 4) | (left & 0xfc0000)) << 6
                | (((right >> 4) & 0xfc000) | (right & 0xfc0)) >> 6)
        odd = ((((left & 0x3f) << 4) | (left & 0x3f000)) << 12
               | ((right >> 4) & 0x3f00) | (right & 0x3f))
        rounds.append((even & _MASK, odd & _MASK))
    if decrypt:
        rounds.reverse()
    return tuple(word for pair in rounds for word in pair)


def _des_round(value, even_key, odd_key):
    even = _rol(value, 28) ^ even_key
    odd = value ^ odd_key
    return (_SP[1][(odd >> 24) & 63] | _SP[3][(odd >> 16) & 63]
            | _SP[5][(odd >> 8) & 63] | _SP[7][odd & 63]
            | _SP[0][(even >> 24) & 63] | _SP[2][(even >> 16) & 63]
            | _SP[4][(even >> 8) & 63] | _SP[6][even & 63])


def _des_block(data, keys):
    left, right = struct.unpack('>2I', data)
    swap = ((left >> 4) ^ right) & 0x0f0f0f0f
    right ^= swap
    left ^= swap << 4
    swap = (left >> 16) ^ right
    right ^= swap & 0xffff
    left = (left ^ (swap << 16)) & _MASK
    swap = ((right >> 2) ^ left) & 0x33333333
    left ^= swap
    right = (right ^ (swap << 2)) & _MASK
    swap = ((right >> 8) ^ left) & 0x00ff00ff
    left ^= swap
    right = (right ^ (swap << 8)) & _MASK
    right = _rol(right, 1)
    swap = (left ^ right) & 0xaaaaaaaa
    left ^= swap
    right ^= swap
    left = _rol(left, 1)
    for index in range(0, 32, 4):
        left ^= _des_round(right, keys[index], keys[index + 1])
        right ^= _des_round(left, keys[index + 2], keys[index + 3])
    right = _rol(right, 31)
    swap = (left ^ right) & 0xaaaaaaaa
    right ^= swap
    left = ((left << 31) | ((left ^ swap) >> 1)) & _MASK
    swap = ((left >> 8) ^ right) & 0x00ff00ff
    right ^= swap
    left = (left ^ (swap << 8)) & _MASK
    swap = ((left >> 2) ^ right) & 0x33333333
    right ^= swap
    left = (left ^ (swap << 2)) & _MASK
    swap = (right >> 16) ^ left
    left ^= swap & 0xffff
    right = (right ^ (swap << 16)) & _MASK
    swap = ((right >> 4) ^ left) & 0x0f0f0f0f
    return struct.pack('>2I', ((swap << 4) ^ right) & _MASK, (swap ^ left) & _MASK)


def _des(data, key, encrypt: bool = True):
    keys = _des_schedule(key, not encrypt)
    return b''.join(_des_block(data[offset:offset + 8], keys)
                    for offset in range(0, len(data), 8))


def _rol(value, shift):
    return ((value << shift) | (value >> (32 - shift))) & _MASK


@lru_cache(maxsize=4)
def _sha0(data: bytes) -> bytes:
    state = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476, 0xc3d2e1f0]
    size = len(data)
    data = data + b'\x80' + b'\0' * ((55 - size) % 64) + struct.pack('>Q', 8 * size)
    for offset in range(0, len(data), 64):
        words = list(struct.unpack('>16I', data[offset:offset + 64]))
        for index in range(16, 80):
            words.append(words[index - 3] ^ words[index - 8]
                         ^ words[index - 14] ^ words[index - 16])
        a, b, c, d, e = state
        for index in range(80):
            if index < 20:
                function, constant = (b & c) | (~b & d), 0x5a827999
            elif index < 40:
                function, constant = b ^ c ^ d, 0x6ed9eba1
            elif index < 60:
                function, constant = (b & c) | (b & d) | (c & d), 0x8f1bbcdc
            else:
                function, constant = b ^ c ^ d, 0xca62c1d6
            next_a = (_rol(a, 5) + function + e + constant + words[index]) & _MASK
            a, b, c, d, e = next_a, a, _rol(b, 30), c, d
        state = [(previous + current) & _MASK
                 for previous, current in zip(state, (a, b, c, d, e))]
    return struct.pack('<5I', *state)


def _key(seed) -> bytes:
    value = (seed + 4) & 255
    return bytes((7, value, 8, (2 * value - 1) & 255,
                  ((value >> 1) + 2 * value - 1) & 255,
                  value, (2 * value + 13) & 255, (value >> 1) + 10))


COMBIOS_CHECKSUMS = (0, 8, 32, 40)  # Two checksums, each with the bytes that balance it


class _Rom:
    def __init__(self, data) -> None:
        self.data = data
        if len(data) < 512 or data[:2] != b'\x55\xaa':
            raise BiosError('RaBiT integrity requires a legacy option ROM')
        self.size = data[2] * 512
        if not self.size or self.size > len(data):
            raise BiosError('RaBiT declared ROM size exceeds the input')
        self.header = self.u16(0x48)
        if not self.header:
            raise BiosError('RaBiT BIOS header is absent')
        self.check(self.header, 0x10)
        self.atom = self.check(self.header + 4, 4) in (b'ATOM', b'MOTA')
        self.crc = self.u16(self.header + 0xe)
        if not self.crc:
            raise BiosError('RaBiT integrity table is absent')
        self.check(self.crc, 28 if self.atom else 44)

    def check(self, offset, size):
        if offset < 0 or size < 0 or offset + size > self.size:
            raise BiosError('RaBiT integrity data extends outside the declared ROM')
        return self.data[offset:offset + size]

    def u16(self, offset):
        return int.from_bytes(self.check(offset, 2), 'little')

    def pointer(self, relative):
        if not self.atom and relative + 2 > self.check(self.header + 6, 1)[0]:
            raise BiosError('RaBiT COMBIOS pointer exceeds the BIOS header')
        offset = self.u16(self.header + relative)
        if not offset:
            raise BiosError('RaBiT digest requires a nonzero table pointer')
        return offset

    def secure(self):
        a, b, c, d = struct.unpack('<4I', self.check(self.crc + 12, 16))
        return a not in (0, _MASK) and b != 0 and c != _MASK and d != 0

    def script(self, start, word):
        cursor = start
        while True:
            value = int.from_bytes(self.check(cursor, 2 if word else 1), 'little')
            if value == 0:
                return self.check(start, cursor - start)
            if word:
                width = 4 if value & 0x8000 else 10 if value & 0x4000 else 6
            else:
                width = 1 if value & 0x80 else 4 if value & 0x40 else 5
            self.check(cursor, width)
            cursor += width

    def digest(self):
        parts = [self.check(0x50, 16)]
        if self.atom:
            master = self.pointer(0x20)
            if self.u16(master) < 14:
                raise BiosError('RaBiT data directory lacks FirmwareInfo')
            self.check(master, self.u16(master))
            firmware = self.u16(master + 12)
            if not firmware or self.u16(firmware) < 80:
                raise BiosError('RaBiT digest requires 80 bytes of FirmwareInfo')
            parts.extend((self.check(0x80, 20), self.check(firmware, 80)))
        else:
            parts.append(self.check(0x2c, 1))
            for relative, word in ((0xc, True), (0x4e, True), (0x46, False), (0x52, False)):
                parts.append(self.script(self.pointer(relative), word))
        return _sha0(b''.join(parts))[:16]


@lru_cache(maxsize=4)
def _secure_key(stored: bytes, digest: bytes) -> bytes:
    for seed in range(255):
        candidate = _key(seed)
        if _des(stored, candidate, False) == digest:
            return candidate
    raise BiosError('RaBiT SecureVBIOS digest does not match a supported key')


def _rotate_checksum(data):
    # Each byte is rotated by its distance from the end, so bytes 32 apart share
    # a rotation. XOR the image down to 32 bytes before rotating.
    folded = int.from_bytes(data, 'big')
    bits = 256
    while bits < folded.bit_length():
        bits *= 2
    while bits > 256:
        bits //= 2
        folded = (folded >> bits) ^ (folded & ((1 << bits) - 1))
    value = 0
    for byte in folded.to_bytes(32, 'big'):
        value = _rol(value, 1) ^ byte
    return value


def stored_key(data: bytes) -> bytes | None:
    """Return the key of a stored digest, or None if there is no digest or it does not match the image."""
    rom = _Rom(data)
    try:
        return _secure_key(bytes(rom.check(rom.crc + 12, 16)), rom.digest()) if rom.secure() else None
    except BiosError:
        return None


def has_digest(data: bytes) -> bool:
    return _Rom(data).secure()


def checksums_match(data: bytes) -> bool:
    """Check the rotated checksum of an image. COMBIOS images have two copies of it."""
    try:
        rom = _Rom(data)
    except BiosError:
        return False
    result = bytearray(data[:rom.size])
    if rom.atom:
        result[0x21] = 0
    for relative in (0,) if rom.atom else COMBIOS_CHECKSUMS:
        result[rom.crc + relative:rom.crc + relative + 4] = bytes(4)
    rotated = _rotate_checksum(result).to_bytes(4, 'little')
    return all(data[rom.crc + relative:rom.crc + relative + 4] == rotated for relative in ((0,) if rom.atom else (0, 32)))


def update_checksums(data: bytes | bytearray) -> bytes:
    """Update the two checksums of an ATOMBIOS image, but not its digest."""
    rom, result = _Rom(data), bytearray(data)
    result[0x21], result[rom.crc:rom.crc + 4] = 0, bytes(4)
    struct.pack_into('<I', result, rom.crc, _rotate_checksum(result[:rom.size]))
    result[0x21] = -sum(result[:rom.size]) & 255
    return bytes(result)


def normalize(data: bytes, source: bytes | None = None, key: bytes | None = None) -> bytes:
    """Refresh RaBiT integrity, using the unedited source to identify its key, unless the key is known.

    Preserve bytes outside the declared legacy ROM. The digest of a secure source
    must match, unless its rotated checksums do: some editors update only the checksums.
    Such a digest is already wrong, so it stays as it is.
    """
    rom = _Rom(data)
    original = rom if source is None else _Rom(source)
    if (rom.size, rom.header, rom.crc, rom.atom) != (
            original.size, original.header, original.crc, original.atom):
        raise BiosError('RaBiT integrity source has a different ROM layout')
    result = bytearray(data)
    if original.secure():
        if not key:
            stored, digest = bytes(original.check(rom.crc + 12, 16)), original.digest()
            try:
                key = _secure_key(stored, digest)
            except BiosError:
                if not checksums_match(original.data):
                    raise
        if key:
            result[rom.crc + 12:rom.crc + 28] = _des(rom.digest(), key)
    elif rom.secure():
        raise BiosError('RaBiT SecureVBIOS state differs from the source')
    crc = rom.crc
    if rom.atom:
        return update_checksums(result)
    for relative in COMBIOS_CHECKSUMS:
        result[crc + relative:crc + relative + 4] = bytes(4)
    rotated = _rotate_checksum(result[:rom.size])
    total = sum(result[:rom.size])
    struct.pack_into('<I', result, crc, rotated)
    struct.pack_into('<I', result, crc + 32, rotated)
    total = (total + 2 * sum(rotated.to_bytes(4, 'little'))) & _MASK
    if total & 1:
        result[crc + 10] = 1
        result[crc + 11] = 2
        total = (total + 3) & _MASK
    adjustment = ((total >> 8) + 1) & 255
    corrected = (((total & 255) + 2 * adjustment) >> 8) + 1 + ((total >> 8) & 255)
    if (corrected & 255) != adjustment:
        adjustment = corrected
        if adjustment > 256:
            total = (total - result[crc + 37] - result[crc + 5]
                     - result[crc + 36] - result[crc + 4]) & _MASK
            result[crc + 4:crc + 6] = bytes(2)
            result[crc + 36:crc + 38] = bytes(2)
            adjustment = (((total & 255) + 2 * (((total >> 8) + 1) & 255)) >> 8) + 1 + ((total >> 8) & 255)
    balance = ((-(total + 2 * adjustment) & _MASK) >> 1) & 127
    result[crc + 8] = result[crc + 40] = balance
    result[crc + 9] = result[crc + 41] = adjustment & 255
    return bytes(result)

