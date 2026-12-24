"""ATOM directory table relocation."""
import struct
from collections.abc import Iterable


def _u16(data: bytes | bytearray, offset: int) -> int:
    if not 0 <= offset <= len(data)-2:
        raise ValueError('Table pointer is outside BIOS')
    return struct.unpack_from('<H', data, offset)[0]


def _put(data: bytearray, offset: int, value: int) -> None:
    if not 0 <= value <= 65535:
        raise ValueError('Relocated table offset exceeds 16 bits')
    struct.pack_into('<H', data, offset, value)


def _directories(data: bytes | bytearray) -> tuple[int, dict[str, list[int]]]:
    header = _u16(data, 0x48)
    result = {}
    for kind, displacement in [('command', 30), ('data', 32)]:
        master = _u16(data, header+displacement)
        size = _u16(data, master)
        if size < 4 or size % 2 or master+size > len(data):
            raise ValueError('Invalid master table')
        result[kind] = [master+4+i*2 for i in range((size-4)//2)]
    return header, result


def _object_offsets(data: bytearray, old: int, new: int) -> None:
    # Object_Header v1 can contain absolute references. Later revisions are relative.
    if not old or not new or old == new:
        return
    delta = new-old
    if all(_u16(data, new+i) <= old for i in (6,8,10)):
        return
    for relative in (6,8,10,12):
        pointer = _u16(data, new+relative)
        if not pointer:
            continue
        pointer += delta
        _put(data, new+relative, pointer)
        count = data[pointer]
        for index in range(count):
            for location in (pointer+6+index*8, pointer+8+index*8):
                value = _u16(data, location)
                if value:
                    _put(data, location, value+delta)


def _relocate(data: bytearray, used_length: int, kind: str, index: int,
              payload: bytes | None, aliases: Iterable[int]) -> tuple[bytearray, int]:
    header, directories = _directories(data)
    slots = directories[kind]
    if not 0 <= index < len(slots):
        raise ValueError('Table index is outside master directory')
    slot = slots[index]
    pointer = _u16(data, slot)
    object_old = _u16(data, directories['data'][22]) if len(directories['data'])>22 else 0
    if payload is None:
        if not pointer:
            return data, used_length
        size = _u16(data, pointer)
        if size < 4 or pointer+size > used_length:
            raise ValueError('Table extends outside the used BIOS area')
        boundary, delta = pointer, -size
        compare = lambda value: value > boundary
    else:
        size = len(payload)
        if size < 4 or _u16(payload, 0) != size:
            raise ValueError('Replacement length must match its table header')
        if pointer:
            raise ValueError('Insertion requires an empty table slot')
        boundary = max(_u16(data, item) for item in slots)
        if not boundary:
            raise ValueError('Cannot locate insertion point in empty directory')
        delta = size
        compare = lambda value: value >= boundary
    new_length = used_length+delta
    last_table_end = max((_u16(data, entry)+_u16(data, _u16(data, entry)))
                         for entries in directories.values() for entry in entries
                         if _u16(data, entry))
    if last_table_end + delta > 65536 or new_length > 0x18000:
        raise ValueError('Edited BIOS exceeds the native table space')
    for directory in directories.values():
        for location in directory:
            value = _u16(data, location)
            if compare(value):
                _put(data, location, value+delta)
    for location in (header+30,header+32):
        value = _u16(data, location)
        if compare(value):
            _put(data, location, value+delta)
    for alias in aliases:
        _put(data, slots[alias], 0 if payload is None else boundary)
    old = bytes(data)
    if payload is None:
        changed = old[:boundary]+old[boundary+size:used_length]
    else:
        changed = old[:boundary]+payload+old[boundary:used_length]
    data[:min(len(data), 0x18000)] = b'\xff'*min(len(data), 0x18000)
    data[:new_length] = changed
    if not (kind == 'data' and index == 22):
        _, current = _directories(data)
        object_new = _u16(data, current['data'][22]) if len(current['data'])>22 else 0
        _object_offsets(data, object_old, object_new)
    return data, new_length


def replace_table(data: bytes | bytearray, kind: str, index: int,
                  payload: bytes | bytearray | None, used_length: int) -> tuple[bytes, int]:
    """Replace, insert or remove a table, preserving shared directory aliases.

    payload=None removes a table; bytes inserts or replaces it. Native replacement
    removes the old table then inserts before the final table in its directory.
    """
    if kind not in ('command','data'):
        raise ValueError('Table kind must be command or data')
    if not 0 < used_length <= len(data):
        raise ValueError('Used BIOS length is outside image')
    work = bytearray(data)
    _, directories = _directories(work)
    if not 0 <= index < len(directories[kind]):
        raise ValueError('Table index is outside master directory')
    original_pointer = _u16(work, directories[kind][index])
    aliases = [i for i, slot in enumerate(directories[kind])
               if original_pointer and _u16(work, slot)==original_pointer] or [index]
    if original_pointer:
        work, used_length = _relocate(work, used_length, kind, index, None, aliases)
    if payload is not None:
        work, used_length = _relocate(work, used_length, kind, index, bytes(payload), aliases)
    return bytes(work), used_length
