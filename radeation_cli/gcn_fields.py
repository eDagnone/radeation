"""Bounded, dynamically discovered fields in newer ATOM BIOS tables."""
from .binary import BiosError


class Fields:
    def __init__(self, data):
        self.data = data
        self.items = []
        self.paths = set()

    def check(self, offset, size):
        if offset < 0 or size < 0 or offset + size > len(self.data):
            raise BiosError(f'Field range {offset:#x}+{size:#x} exceeds BIOS size')
        return self.data[offset:offset + size]

    def add(self, path, group, name, offset, size, *, kind='int', editable=True,
            unit=None, signed=False, low=0, bits=None, reason=None, padding='preserve',
            description=None):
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
