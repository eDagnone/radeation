"""Bounded, dynamically discovered fields in newer ATOM BIOS tables."""
from .binary import BiosError


def bit_layout(suffix: str, name: str, size: int, *, low: int, bits: int, signed: bool = False,
               editable: bool = True, unit: str | None = None, reason: str | None = None,
               description: str | None = None) -> tuple[str, int, int, int, dict]:
    """Prepare one entry for Fields.add_bits, checked and in the key order that Fields.add uses."""
    if low < 0 or bits < 1 or low + bits > size * 8:
        raise BiosError(f'Invalid bit range for {suffix}')
    field = dict(path='', group='', name=name, offset=0, size=size, kind='int', editable=editable,
                 low=low, bits=bits, signed=signed, value=0)
    for key, value in (('unit', unit), ('reason', reason), ('description', description)):
        if value is not None:
            field[key] = value
    return '/' + suffix, low, (1 << bits) - 1, 1 << (bits - 1) if signed else 0, field


class Fields:
    def __init__(self, data: bytes | bytearray) -> None:
        self.data = data
        self.items = []
        self.paths = set()

    def check(self, offset: int, size: int) -> bytes | bytearray:
        if offset < 0 or size < 0 or offset + size > len(self.data):
            raise BiosError(f'Field range {offset:#x}+{size:#x} exceeds BIOS size')
        return self.data[offset:offset + size]

    def add(self, path: str, group: str, name: str, offset: int, size: int, *,
            kind: str = 'int', editable: bool = True, unit: str | None = None,
            signed: bool = False, low: int = 0, bits: int | None = None,
            reason: str | None = None, padding: str = 'preserve',
            description: str | None = None) -> dict:
        raw = self.check(offset, size)
        if path in self.paths:
            raise BiosError(f'Duplicate field path {path}')
        if size < 1:
            raise BiosError(f'Empty field {path}')
        field = dict(path=path, group=group, name=name, offset=offset, size=size,
                     kind=kind, editable=editable)
        if kind == 'int':
            bits = size * 8 if bits is None else bits
            if low < 0 or bits < 1 or low + bits > size * 8:
                raise BiosError(f'Invalid bit range for {path}')
            value = (int.from_bytes(raw, 'little') >> low) & ((1 << bits) - 1)
            if signed and value & (1 << (bits - 1)):
                value -= 1 << bits
            field.update(low=low, bits=bits, signed=signed, value=value)
        elif kind == 'string':
            if padding not in ('preserve', 'spaces'):
                raise BiosError(f'Unknown string padding for {path}')
            field['padding'] = padding
            field['value'] = raw.split(b'\0', 1)[0].decode('latin1')
        elif kind == 'bytes':
            field['value'] = raw.hex()
        else:
            raise BiosError(f'Unknown field kind {kind}')
        if unit is not None:
            field['unit'] = unit
        if reason is not None:
            field['reason'] = reason
        if description is not None:
            field['description'] = description
        self.items.append(field)
        self.paths.add(path)
        return field

    def add_bits(self, path: str, group: str, offset: int, size: int,
                 layouts: tuple[tuple[str, int, int, int, dict], ...]) -> None:
        """Add the bitfields of one integer. The layouts are shared, so each field is a copy."""
        raw = int.from_bytes(self.check(offset, size), 'little')
        for suffix, low, mask, sign, layout in layouts:
            field = layout.copy()
            field['path'] = name = path + suffix
            if name in self.paths:
                raise BiosError(f'Duplicate field path {name}')
            field['group'] = group
            field['offset'] = offset
            value = (raw >> low) & mask
            field['value'] = value - 2 * sign if value & sign else value
            self.items.append(field)
            self.paths.add(name)

    def reuse(self, fields: list[dict]) -> None:
        """Add fields that were already read from identical bytes at the same offsets, without copying them."""
        self.items += fields
        self.paths.update([field['path'] for field in fields])
