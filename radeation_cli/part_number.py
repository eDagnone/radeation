def expand(data: bytearray, offset: int, value: str) -> int:
    encoded = value.encode('latin1')
    if not encoded.startswith(b'113-') or b'\0' in encoded:
        raise ValueError('Part number must start with 113- and contain no NUL')
    old_end = data.index(0, offset)
    delta = len(encoded) - (old_end-offset)
    if delta <= 0:
        data[offset:old_end] = encoded.ljust(old_end-offset, b' ')
        return 0
    next_string = old_end+1
    cursor = next_string
    for _ in range(3):
        cursor = data.index(0, cursor)+1
    cursor = data.index(0, cursor)-1
    consumed = 0
    while consumed < delta:
        if data[cursor] == 32:
            cursor -= 1
        elif data[cursor] == 10:
            cursor -= 1
            consumed = 0
            if data[cursor] == 13:
                cursor -= 1
        else:
            raise ValueError('Insufficient boot-message padding for part-number expansion')
        consumed += 1
    while cursor >= next_string:
        cursor -= 1
        data[cursor+delta] = data[cursor]
    data[old_end:old_end+delta] = b' ' * delta
    data[offset:offset+len(encoded)] = encoded
    data[offset+len(encoded)] = 0
    header = int.from_bytes(data[0x48:0x4a], 'little')
    message = int.from_bytes(data[header+16:header+18], 'little')
    data[header+16:header+18] = ((message+delta)&65535).to_bytes(2, 'little')
    return delta


def refresh_fields(data: bytes, fields: list[dict]) -> None:
    header = int.from_bytes(data[0x48:0x4a], 'little')
    limit = min(header, len(data))
    part_number = next((f for f in fields if f.get('required_prefix') == '113-'), None)
    if part_number is None:
        return
    offset = data[0x6e]
    following = ('BIOS Part Number', 'Controller Type', 'Bus Type', 'Memory Type', 'Bootup Message')
    spans = []
    for name in following:
        end = data.find(b'\0', offset, limit)
        if (not 0x70 <= offset < limit or end < 0
                or (not spans and data[offset:offset + 4] != b'113-')):
            for field in fields:
                if field['name'] in following and field['tab'] == part_number['tab']:
                    field.update(supported=False, unsupported_reason='Unrecognized identification string chain')
            return
        spans.append((name, offset, end - offset))
        offset = end + 1
    for name, offset, length in spans:
        field = next((f for f in fields if f['name'] == name and f['tab'] == part_number['tab']), None)
        if field is not None:
            field.update(offset=offset, length=length)
