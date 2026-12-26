import re

RAW_KINDS = {0x10005bb0: 'u8', 0x10005d00: 'u16', 0x10005e40: 'u24_legacy',
             0x10005f90: 'u32', 0x10011090: 'bits'}
WIDTHS = {'u8': 1, 'u16': 2, 'u24_legacy': 3, 'u32': 4, 'bits': 4}


def descriptors(dump: dict) -> list[dict]:
    result = []
    for ti, tab in enumerate(dump['tabs']):
        for fi, function in enumerate(tab['functions']):
            for ii, item in enumerate(function['items']):
                obj = item['object']
                methods = [x - dump['dll_base'] + 0x10000000 for x in item['vtable']]
                get, put = methods[3:5]
                field = dict(path=[ti, fi, ii], tab=tab['name'], function=function['name'],
                             name=item['name'], id=item['id'], offset=obj[20]-dump['bios_base'],
                             kind='unsupported', radix=obj[26], length=0, low_bit=0, high_bit=0,
                             choices=[dict(label=a, value=b) for a, b in
                                      zip(item['choices'], item.get('choice_values', []))],
                             original_display=item['value'], ext_flags=item['ext_flags'],
                             control=item['control'], read_only=not bool(item['control'] & 255)
                             or bool(item['control'] & 0x20400000), supported=False,
                             unsupported_reason='', getter=hex(get), setter=hex(put))
                if get == 0x10089290 and put == 0x1008c1a0:
                    field['kind'] = RAW_KINDS.get(methods[14], 'unsupported')
                    if methods[14] == 0x10001240 and methods[15] == 0x10005a30:
                        field.update(kind='sentinel_index', length=obj[30])
                    if field['kind'] == 'bits':
                        field.update(low_bit=obj[29], high_bit=obj[30])
                elif get == 0x100111d0:
                    field.update(kind='string', length=obj[27] or obj[26])
                    if put == 0x10018fb0:
                        field['required_prefix'] = '113-'
                        field['limitation'] = 'Expansion is limited by available boot-message padding'
                    elif put != 0x10011270:
                        field['unsupported_reason'] = 'Custom string setter changes additional BIOS metadata'
                elif get == 0x10011430 and put == 0x10011510:
                    field.update(kind='hexbytes', length=obj[26])
                if field['kind'] == 'unsupported':
                    field['unsupported_reason'] = ('Structural table enable/disable' if put == 0x1000fe50
                        else 'Structural PowerPlay table replacement' if put == 0x100196b0
                        else 'Computed or structural field requires custom setter')
                if not 0 <= field['offset'] < dump['bios_length']:
                    field['unsupported_reason'] = 'Runtime metadata is outside the BIOS data region'
                field['supported'] = not field['unsupported_reason']
                result.append(field)
    return result


def _span(data: bytes | bytearray, field: dict, width: int) -> int:
    offset = field['offset']
    if offset < 0 or width < 0 or offset + width > len(data):
        raise ValueError('Field extends outside BIOS')
    return offset


def read(data: bytes | bytearray, field: dict) -> int | str:
    if field['kind']=='table_status':
        from .table_status import read as read_status
        return read_status(data,field)
    if field.get('runtime')=='ucode_offset':
        for offset in (0x1c000,0x1b800,0x1a000):
            if data[offset:offset+4]==b'MCuC':
                return offset
        matches=[offset for offset in range(0x10000,0x1fc00,0x400) if data[offset:offset+4]==b'MCuC']
        return matches[-1] if matches else 0
    if field.get('runtime')=='bios_checksum':
        return sum(data[:data[2]*512]) & 65535
    if field.get('runtime')=='file_checksum':
        return sum(data) & 65535
    if field.get('runtime')=='save_size':
        return 64
    kind = field['kind']
    if kind in WIDTHS:
        size = WIDTHS[kind]
        offset = _span(data, field, size)
        value = int.from_bytes(data[offset:offset + (2 if kind == 'u24_legacy' else size)], 'little')
        if kind == 'bits':
            value = value >> field['low_bit'] & ((1 << (field['high_bit']-field['low_bit']+1))-1)
        return value
    if kind == 'sentinel_index':
        offset = _span(data, field, field['length'])
        values = bytes(data[offset:offset+field['length']])
        return values.find(b'\xff') if b'\xff' in values else len(values)
    if kind in ('string', 'hexbytes'):
        offset = _span(data, field, field['length'])
        value = bytes(data[offset:offset+field['length']])
        if kind == 'string':
            return value.split(b'\0', 1)[0].decode('latin1').rstrip(' ')
        return value.hex(' ')
    raise ValueError(field['unsupported_reason'])


def display(data: bytes | bytearray, field: dict) -> str:
    value = read(data, field)
    if field['kind'] in WIDTHS or field['kind'] == 'sentinel_index':
        for choice in field['choices']:
            if choice['value'] == value:
                return choice['label']
        if field['radix'] == 16:
            return hex(value)
        if field['radix'] == 10:
            return str(value)
        raise ValueError('Unsupported numeric radix')
    return value + (' ' if field['kind'] == 'hexbytes' and value else '')


def _numeric(value: int | str, field: dict) -> int:
    if isinstance(value, str):
        for choice in field['choices']:
            if choice['label'] == value:
                return choice['value']
        if re.fullmatch(r'0[xX][0-9a-fA-F]+', value):
            return int(value, 16)
        if re.fullmatch(r'[0-9]+', value):
            return int(value)
        raise ValueError('Expected an unsigned integer or enum label')
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError('Expected an unsigned integer or enum label')
    return value


def write(data: bytearray, field: dict, value: int | str) -> None:
    if not field['supported']:
        raise ValueError(field['unsupported_reason'])
    if field['read_only']:
        raise ValueError('Field is read-only')
    if field.get('runtime'):
        raise ValueError('Runtime field requires save configuration handling')
    kind = field['kind']
    if kind in WIDTHS:
        value = _numeric(value, field)
        width = WIDTHS[kind]
        bits = field['high_bit']-field['low_bit']+1 if kind == 'bits' else width*8
        if not 0 <= value < (1 << bits):
            raise ValueError('Value overflows field')
        offset = _span(data, field, width)
        capacity = _capacity(data, field)
        if kind == 'bits':
            mask = ((1 << bits)-1) << field['low_bit']
            old = int.from_bytes(data[offset:offset+width], 'little')
            value = (old & ~mask) | (value << field['low_bit'])
        data[offset:offset+width] = value.to_bytes(width, 'little')
        for mirror in field.get('mirror_offsets', []):
            _span(data, dict(offset=mirror), width)
            data[mirror:mirror + width] = value.to_bytes(width, 'little')
        _geometry(data, field, capacity)
        return
    if kind == 'sentinel_index':
        value = _numeric(value, field)
        if not 0 <= value < field['length']:
            raise ValueError('Sentinel index exceeds array capacity')
        offset = _span(data, field, field['length'])
        previous = read(data, field)
        if previous >= field['length']:
            raise ValueError('Array does not contain a terminator')
        marker = data[offset+previous]
        data[offset+previous] = marker ^ 255
        data[offset+value] = marker
        return
    if not isinstance(value, str):
        raise ValueError('Expected a string')
    if kind == 'string':
        if field.get('required_prefix') and not value.startswith(field['required_prefix']):
            raise ValueError('Part number must start with ' + field['required_prefix'])
        encoded = value.encode('latin1')
        if field.get('required_prefix') and len(encoded) > field['length']:
            from .part_number import expand
            expand(data, field['offset'], value)
            return
        if b'\0' in encoded or len(encoded) > field['length']:
            raise ValueError('String exceeds field capacity or contains NUL')
        width = field['length'] + (not field.get('fixed_width', False))
        offset = _span(data, field, width)
        data[offset:offset + width] = encoded.ljust(field['length'], b' ') + (b'' if field.get('fixed_width') else b'\0')
    elif kind == 'hexbytes':
        encoded = bytes.fromhex(value)
        if len(encoded) != field['length']:
            raise ValueError('Byte array length must stay unchanged')
        offset = _span(data, field, len(encoded))
        data[offset:offset+len(encoded)] = encoded
    else:
        raise ValueError('Unsupported field codec')


_GEOMETRY = {0x100: 12, 0x200: 13, 0x300: 16, 0x400: 16, 0x500: 14, 0x600: 16}


def _capacity(data: bytes | bytearray, field: dict) -> int:
    """Return the base-2 logarithm of a memory module's capacity, without its unit."""
    flag = field['ext_flags'] & 0x700
    if flag not in _GEOMETRY:
        return 0
    base = field['offset'] - _GEOMETRY[flag]
    _span(data, dict(offset=base), 21)
    return (data[base + 14] >> 4) + (data[base + 16] & 1) + data[base + 13] + data[base + 12]


def _geometry(data: bytearray, field: dict, capacity: int) -> None:
    flag = field['ext_flags'] & 0x700
    if flag not in _GEOMETRY:
        return
    base = field['offset'] - _GEOMETRY[flag]
    if flag != 0x400:
        # Scale the stored size, because its unit is 16 MiB up to the HD 4000 and 64 MiB later.
        change = _capacity(data, field) - capacity
        size = data[base + 20]
        data[base + 20] = (size << change if change > 0 else size >> -change) & 255
    if flag == 0x100:
        return
    for code, bank, unused_row, column in [(0x22,2,13,9), (0x32,2,13,10), (0x42,3,13,10),
              (0x13,2,12,9), (0x23,3,12,9), (0x33,3,13,9), (0x22,3,12,9)]:
        if data[base+14] != code:
            continue
        flag2 = (data[base+16] >> 2) & 1
        row = 13 + (65535 if flag2 else 0)
        packed = ((data[base+13]-5) | (2*flag2)) & 65535
        packed = ((packed << 2) | (column-8)) & 65535
        packed = ((packed << 3) | (row-10)) & 65535
        packed = ((packed << 1) | (data[base+16] & 1)) & 65535
        packed = ((packed << 2) | (bank-2)) & 65535
        data[base+6:base+8] = packed.to_bytes(2, 'little')
