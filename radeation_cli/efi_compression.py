"""Decompress the EFI 1.1 format of PCI ROM images (UEFI specification, "Compression Algorithm Specification")."""
from .binary import BiosError


def decompress(source: bytes) -> bytes:
    """Return the original data of a compressed block: two sizes, then LZ77 data with Huffman codes."""
    size = int.from_bytes(source[4:8], 'little')
    data = source[8:8 + int.from_bytes(source[:4], 'little')]
    end = len(data) * 8
    data += bytes(8)
    position = 0

    def peek(count: int) -> int:
        start = position >> 3
        return int.from_bytes(data[start:start + 4], 'big') >> 32 - (position & 7) - count & (1 << count) - 1

    def take(count: int) -> int:
        nonlocal position
        value = peek(count)
        position += count
        if position > end:
            raise BiosError('Invalid EFI compressed data')
        return value

    def codes(lengths: list[int]) -> dict:
        """Assign canonical codes. The keys are code length and code."""
        result, code = {}, 0
        for length in range(1, 17):
            for symbol, candidate in enumerate(lengths):
                if candidate == length:
                    result[length, code] = symbol
                    code += 1
            code <<= 1
        return result

    def symbol(table: dict | int) -> int:
        if isinstance(table, int):
            return table
        window = peek(16)
        for length in range(1, 17):
            if (length, window >> 16 - length) in table:
                take(length)
                return table[length, window >> 16 - length]
        raise BiosError('Invalid EFI compressed data')

    def short_table(bits: int, pause: int | None = None) -> dict | int:
        count = take(bits)
        if not count:
            return take(bits)
        lengths = []
        while len(lengths) < count:
            length = take(3)
            while length >= 7 and take(1):
                length += 1
            lengths.append(length)
            if len(lengths) == pause:
                lengths += [0] * take(2)
        return codes(lengths)

    def main_table(runs: dict | int) -> dict | int:
        count = take(9)
        if not count:
            return take(9)
        lengths = []
        while len(lengths) < count:
            code = symbol(runs)
            if code > 2:
                lengths.append(code - 2)
            else:
                lengths += [0] * (1 if code == 0 else take(4) + 3 if code == 1 else take(9) + 20)
        return codes(lengths)

    output = bytearray()
    while len(output) < size:
        remaining = take(16)
        main = main_table(short_table(5, pause=3))
        distances = short_table(4)
        while remaining and len(output) < size:
            remaining -= 1
            code = symbol(main)
            if code < 256:
                output.append(code)
                continue
            distance = symbol(distances)
            if distance > 1:
                distance = (1 << distance - 1) + take(distance - 1)
            if distance >= len(output):
                raise BiosError('Invalid EFI compressed data')
            for _ in range(code - 253):
                output.append(output[-distance - 1])
    return bytes(output[:size])
