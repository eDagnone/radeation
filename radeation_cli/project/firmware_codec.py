"""Project firmware payload: LZMA in Base92. Each 22-byte group fits in 27 JSON-safe digits."""
import lzma

LIMIT = 16 << 20

ALPHABET = ''.join(chr(i) for i in range(33, 127) if i not in (34, 92))
DIGITS = {c: i for i, c in enumerate(ALPHABET)}


def base92(data: bytes) -> str:
    result = bytearray()
    for pos in range(0, len(data), 22):
        block = data[pos:pos + 22]
        value = int.from_bytes(block, 'big')
        for _ in range((len(block) * 27 + 21) // 22):
            value, digit = divmod(value, 92)
            result.append(ord(ALPHABET[digit]))
    return result.decode('ascii')


def unbase92(text: str) -> bytes:
    result = bytearray()
    for pos in range(0, len(text), 27):
        block = text[pos:pos + 27]
        size = len(block) * 22 // 27
        if (size * 27 + 21) // 22 != len(block):
            raise ValueError('Invalid Base92 length')
        value = 0
        for c in reversed(block):
            value = value * 92 + DIGITS[c]
        result.extend(value.to_bytes(size, 'big'))
    return bytes(result)


def pack(raw: bytes) -> str:
    if len(raw) > LIMIT:
        raise ValueError('Firmware is too large')
    return base92(lzma.compress(raw, preset=6 | lzma.PRESET_EXTREME))


def unpack(payload: str) -> bytes:
    if not isinstance(payload, str) or not payload:
        raise ValueError('Missing firmware payload')
    decoder = lzma.LZMADecompressor(lzma.FORMAT_XZ)
    try:
        raw = decoder.decompress(unbase92(payload), LIMIT)
    except (KeyError, OverflowError, lzma.LZMAError) as exc:
        raise ValueError('Invalid compressed firmware') from exc
    if not decoder.eof or decoder.unused_data:
        raise ValueError('Invalid compressed firmware')
    return raw
