"""Locate PowerPlay payloads in the observed RDNA3/4 flash-container layout.

This is a bounded decoder for the supplied GPU flash slots, not a general AMD
PSP parser. Entry type 0x146 and the payload framing are cross-checked against
UPP and the supplied ROMs. All returned offsets refer to the complete source.
"""
import struct


def _fletcher32(raw: bytes | bytearray) -> int:
    low = high = 0xffff
    for (word,) in struct.iter_unpack('<H', raw):
        low += word
        high += low
        low = (low & 0xffff) + (low >> 16)
        high = (high & 0xffff) + (high >> 16)
    low = (low & 0xffff) + (low >> 16)
    high = (high & 0xffff) + (high >> 16)
    return (high << 16) | low


def _directory(data: bytes | bytearray, offset: int) -> list[tuple[int, int, int]] | None:
    if offset < 0 or offset + 16 > len(data) or data[offset:offset + 4] != b'$PSP':
        return None
    checksum, count, flags = struct.unpack_from('<III', data, offset + 4)
    end = offset + 16 + count * 16
    if flags != 0 or count > 256 or end > len(data):
        return None
    if _fletcher32(data[offset + 8:end]) != checksum:
        return None
    return [struct.unpack_from('<IIQ', data, offset + 16 + i * 16)
            for i in range(count)]


def discover(data: bytes | bytearray) -> list[dict]:
    """Return validated physical PowerPlay payloads, preserving redundant slots."""
    if len(data) < 512 or len(data) > 16 * 1024 * 1024 or data[:4] != b'\xaa\x55\xaa\x55':
        return []
    slots = {}
    for pointer_offset in (0x14, 0x2c):
        first = int.from_bytes(data[pointer_offset:pointer_offset + 4], 'little')
        entries = _directory(data, first)
        if entries is None:
            continue
        for entry_type, size, address in entries:
            if entry_type not in (0x13c, 0x13d) or size != 32 or address + size > len(data):
                continue
            record = data[address:address + size]
            if _fletcher32(record[4:]) != int.from_bytes(record[:4], 'little'):
                continue
            slot, slot_size, legacy = (int.from_bytes(record[p:p + 4], 'little') for p in (16, 24, 28))
            if (slot % 4096 or not slot_size or slot + slot_size > len(data)
                    or not slot <= legacy < slot + slot_size
                    or data[legacy:legacy + 2] != b'\x55\xaa'):
                continue
            slots[slot] = (slot_size, address)
    result = []
    for slot, (slot_size, record_offset) in sorted(slots.items()):
        entries = _directory(data, slot)
        if entries is None:
            continue
        for index, (entry_type, entry_size, address) in enumerate(entries):
            if entry_type != 0x146 or address >> 62 != 3:
                continue
            packet = slot + (address & ((1 << 62) - 1))
            end = packet + entry_size
            offset = packet + 0x120
            if (packet < slot or entry_size < 0x124 or end > slot + slot_size
                    or data[packet + 16:packet + 20] != b'$PS1'):
                continue
            size, fmt, rev = struct.unpack_from('<HBB', data, offset)
            if (fmt, rev) not in ((20, 0), (23, 0)) or size < 4 or offset + size > end:
                continue
            result.append(dict(offset=offset, size=size, format=fmt, revision=rev,
                               directory_offset=slot, entry_index=index, packet_offset=packet,
                               provenance=dict(kind='observed-gpu-psp-slot',
                                   slot_record_offset=record_offset, slot_size=slot_size,
                                   entry_type=entry_type, entry_size=entry_size, address_mode=3,
                                   directory_checksum='fletcher32-verified',
                                   slot_record_checksum='fletcher32-verified',
                                   scope='Supplied RDNA3/4 slot records and PowerPlay framing; signature authenticity unverified')))
    return result
