"""Read and change table status through ATOM directory entries."""
from __future__ import annotations

from functools import lru_cache

from .binary import BiosError, Image
from .table_edit import replace_table


# One export resolves every status field of the same image. Nothing here changes it.
@lru_cache(maxsize=2)
def _image(data: bytes, strict: bool) -> Image:
    return Image(data, strict=strict)


def location(data: bytes, field: dict, *, strict: bool = True) -> tuple[str, int, int]:
    """Resolve a directory anchor against the current ROM placement."""
    anchor = field.get('anchor')
    identifier = field.get('id')
    if type(identifier) is int:
        for kind, base in (('command', 2200004000), ('data', 2200003000)):
            if 0 <= identifier - base < 256:
                anchor = [kind + '_directory', 0, 4 + 2 * (identifier - base)]
                break
    if (not isinstance(anchor, (list, tuple)) or len(anchor) != 3
            or anchor[0] not in ('command_directory', 'data_directory')
            or type(anchor[2]) is not int or anchor[2] < 4 or anchor[2] % 2):
        raise BiosError('Table status requires an ATOM directory-entry anchor')
    image = _image(bytes(data), strict)
    kind = anchor[0].removesuffix('_directory')
    directory = image.u16(image.header + (30 if kind == 'command' else 32))
    relative = anchor[2]
    if not directory or (strict and relative + 2 > image.u16(directory)) or directory + relative + 2 > len(data):
        raise BiosError('Table status entry is outside its master directory')
    return kind, (relative - 4) // 2, directory + relative


def read(data: bytes, field: dict) -> str:
    """Return the Disabled, Enabled, or Enabled but empty label."""
    _, _, offset = location(data, field, strict=False)
    pointer = int.from_bytes(data[offset:offset + 2], 'little')
    if not pointer:
        return 'Disabled'
    size = int.from_bytes(data[pointer:pointer + 2], 'little')
    return 'Enabled but empty' if 6 <= size <= 10 else 'Enabled'


def apply(data: bytes, field: dict, value: str, used_length: int) -> tuple[bytes, int]:
    """Delete a table and return the relocated ROM and used length."""
    if value not in ('Enabled', 'Enabled but empty', 'Disabled') or not isinstance(value, str):
        raise BiosError('Table status must be Enabled, Enabled but empty, or Disabled')
    if not 0 < used_length <= len(data):
        raise BiosError('Used BIOS length is outside image')
    kind, index, _ = location(data, field)
    current = read(data, field)
    if current == value or (current != 'Disabled' and value != 'Disabled'):
        return bytes(data), used_length
    if value != 'Disabled':
        raise BiosError('Cannot enable an absent table; use replace-table with a table payload')
    try:
        return replace_table(data, kind, index, None, used_length)
    except (ValueError, OverflowError) as error:
        raise BiosError(str(error)) from error
