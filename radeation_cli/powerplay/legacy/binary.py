"""Checked little-endian binary access for firmware boundaries."""

class PowerPlayError(ValueError):
    """Invalid input or an unsupported PowerPlay operation."""


def unsigned(value: object, bits: int, name: str = "value") -> int:
    if type(value) is not int or not 0 <= value < 1 << bits:
        raise PowerPlayError(f"{name} must be an unsigned {bits}-bit integer")
    return value


def span(data: bytes | bytearray, offset: int, size: int) -> bytes | bytearray:
    if offset < 0 or size < 0 or offset + size > len(data):
        raise PowerPlayError(f"Truncated PowerPlay data at {offset:#x}, need {size} bytes")
    return data[offset:offset + size]


def read(data: bytes | bytearray, offset: int, size: int) -> int:
    return int.from_bytes(span(data, offset, size), "little")


def pack(value: int, size: int) -> bytes:
    return unsigned(value, size * 8).to_bytes(size, "little")


def put(data: bytearray, offset: int, size: int, value: int) -> None:
    span(data, offset, size)
    data[offset:offset + size] = pack(value, size)


def extract_table(data: bytes | bytearray) -> bytes:
    span(data, 0, 4)
    if data[:2] == b"\x55\xaa":
        header = read(data, 0x48, 2)
        directory = read(data, header + 32, 2)
        if not header or not directory:
            raise PowerPlayError("Missing ATOMBIOS table directory")
        offset = read(data, directory + 34, 2)
        if not offset:
            raise PowerPlayError("Missing PowerPlay table")
        size = read(data, offset, 2)
        if size < 4:
            raise PowerPlayError("Invalid PowerPlay table size")
        return bytes(span(data, offset, size))
    size = read(data, 0, 2)
    if size < 4 or size > len(data):
        raise PowerPlayError("Invalid PowerPlay table size")
    if len(data) != size and not (data[2:4] == b'\x06\x01' and len(data) == size + 3):
        raise PowerPlayError('Standalone table length differs from its declared size')
    return bytes(data)
