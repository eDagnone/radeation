"""Find what the BIOS code changes in its own image at startup.

An edit has no effect if the code overwrites it. An image that was read from memory after startup already has the changes.
"""
from __future__ import annotations

from collections.abc import Iterable
import re

from .binary import BiosError

# `mov word cs:[address], 9090h`: the code removes a call after it ran once.
REMOVED_CALL = re.compile(rb'\x2e\xc7\x06(..)\x90\x90', re.DOTALL)
# `mov eax, cs:[source]` and `mov cs:[target], eax`
COPIED_CLOCK = re.compile(rb'(?:\x2e\x66|\x66\x2e)\xa1(..)(?:\x2e\x66|\x66\x2e)\xa3(..)', re.DOTALL)


def removed_calls(data: bytes | bytearray) -> list[int]:
    """Return the calls that the code replaces with NOPs after the first run, if this copy already has the NOPs."""
    data = bytes(data[:0x10000])
    found = {int.from_bytes(match[1], 'little') for match in REMOVED_CALL.finditer(data)}
    return sorted(at for at in found if data[at:at + 3] == b'\x90' * 3)


def dump_warning(data: bytes | bytearray) -> list[str]:
    if not (calls := removed_calls(data)):
        return []
    return ['This image was probably read from memory after startup, not from the BIOS chip. The BIOS already removed '
            f'{"a call" if len(calls) == 1 else "calls"} from its startup code, at {", ".join(map(hex, calls))}. '
            'A card may not start if you flash it.']


def overwritten(data: bytes, fields: Iterable[dict]) -> dict[str, str]:
    """Return a note for each editable field of a laptop image that the code can overwrite at startup."""
    fields = [field for field in fields if field['editable']]
    if not any(field['path'].startswith('powerplay.') for field in fields):  # Only laptop images have these.
        return {}
    from . import combios_library
    from .combios_native import Native
    native = Native(data)
    copied = combios_library._find_copy(native)
    installed = range(copied.target, copied.target + copied.size) if copied else ()
    clocks = {int.from_bytes(match[2], 'little'): int.from_bytes(match[1], 'little')
              for match in COPIED_CLOCK.finditer(native.data) if match.start() in native.code}
    sets = []
    if any(field['offset'] in installed or clocks.get(field['offset']) in installed for field in fields):
        try:
            library, _ = combios_library.discover(native, '', ())
        except BiosError:
            library = None
        sets = library['script_sets'] if library else []
    if not sets:
        installed = ()

    def value(field: dict, offset: int) -> int:
        raw = int.from_bytes(data[offset:offset + field['size']], 'little')
        return raw >> field['low'] & (1 << field['bits']) - 1

    def choices(field: dict, source: int) -> str:
        values: dict[int, list[str]] = {}
        for item in sets:
            values.setdefault(value(field, item['offset'] + source - copied.target), []).append(str(item['id']))
        return 'Values in the sets: ' + ', '.join(
            f'{number} (set {", ".join(names)})' for number, names in values.items()) + '.'

    notes = {}
    for field in fields:
        path, offset = field['path'], field['offset']
        if offset in installed:
            notes[path] = ('An edit has no effect if the BIOS finds a script set for this laptop, because it then '
                           'replaces this value at startup. ' + choices(field, offset))
        elif clocks.get(offset) in installed:
            notes[path] = ('An edit has no effect, because the BIOS replaces this value at startup with one from a script '
                           f'set. Without a matching set it uses {value(field, clocks[offset])}. '
                           + choices(field, clocks[offset]))
        elif path.startswith('powerplay.') and any(
                offset < at + size and at < offset + field['size'] for at, size in native.stores.items()):
            notes[path] = 'The BIOS can replace this value at startup. It depends on the answer of the system BIOS.'
    return notes


def warnings(data: bytes, notes: dict[str, str]) -> list[str]:
    result = dump_warning(data)
    if notes:
        groups = [name for prefix, name in (('memory.', 'memory timings'), ('powerplay.', 'PowerPlay states'))
                  if any(path.startswith(prefix) for path in notes)]
        result.append(f'This laptop BIOS can replace values in its {" and ".join(groups)} at startup. Edits to them may '
                      'have no effect. See the description of each field.')
    return result
