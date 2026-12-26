"""Expected bytes of an edited HD 2000 to HD 6900 ROM."""


def with_checksum(rom: bytes | bytearray) -> bytes:
    """Return the ROM with byte 0x21 set so that its legacy image sums to zero."""
    result = bytearray(rom)
    pcir = int.from_bytes(result[0x18:0x1a], 'little')
    size = int.from_bytes(result[pcir + 16:pcir + 18], 'little') * 512
    result[0x21] = 0
    result[0x21] = -sum(result[:size]) & 255
    return bytes(result)
