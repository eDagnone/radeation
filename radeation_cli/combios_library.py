"""Decode the panel library behind the first 64 KB of ThinkPad images.

The BIOS of these laptops sees it at segment D000h. Its code selects a panel with the system BIOS call INT 15h/5F08h and
copies the panel's settings over its own LCD table. It also selects a script set, with strap pins of the chip, a system
BIOS call or both, and copies it over its own clocks and initialization scripts.
"""
from __future__ import annotations

from collections.abc import Iterable
from copy import copy
from dataclasses import dataclass, replace
import re

from .binary import BiosError
from .combios import Script, discover as discover_scripts
from .combios_decompile import lift_script
from .combios_native import Native
from .combios_power import _Reader
from .combios_tables import Decoder, discover as discover_tables, format_tables

START, SIGNATURE, ENTRIES = 0x10000, b'8ATI', 32
# `mov ax, [si+field]` and `mov cs:[address], ax`
COPIED_WORD = re.compile(rb'\x8b\x44(.)\x2e\xa3(..)', re.DOTALL)
# `mov di, target`, `mov cx, cs:[size]` and `rep movsb`
COPIED_SET = re.compile(rb'\xbf(..)\x2e\x8b\x0e(..)(?:\x2e)?\xf3\xa4', re.DOTALL)

# `cmp word cs:[pointer], 0`, `je` and `call relocate`
RELOCATED = re.compile(rb'\x2e\x83\x3e..\0\x74.\xe8(..)', re.DOTALL)
# `mov bx, scripts`, `add bx, cs:[size]` and `mov cs:[pointer], bx`, then `add word cs:[bx+1], base` in a loop
RELOCATION = re.compile(rb'\xbb(..)\x2e\x03\x1e(..)\x2e\x89\x1e(..).{0,24}?\x2e\x81\x47\x01(..)', re.DOTALL)


def _word(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], 'little')


@dataclass(frozen=True)
class _Copy:
    """How the code installs a script set."""
    target: int
    size: int
    words: dict[int, int]  # Addresses that also receive a word of the set, and the position of the word.
    relocation: tuple[int, int, int, int] | None  # Clock scripts, address of their size, table pointer, added base.


def _find_copy(native: Native) -> _Copy | None:
    data = native.data
    at = data.find(b'\x66\x81\x3c' + SIGNATURE)
    if at not in native.code or not (match := COPIED_SET.search(data, at, at + 128)):
        return None
    target, size = (int.from_bytes(match[group], 'little') for group in (1, 2))
    words = {int.from_bytes(found[2], 'little'): found[1][0] for found in COPIED_WORD.finditer(data, at, match.start())}
    relocation = None
    if call := RELOCATED.match(data, match.end()):
        routine = call.end() + int.from_bytes(call[1], 'little') & 0xffff
        if found := RELOCATION.match(data, routine):
            relocation = tuple(int.from_bytes(value, 'little') for value in found.groups())
    return _Copy(target, _word(data, size), words, relocation)


def _install(native: Native, record: bytes, how: _Copy) -> bytes:
    """Return the main image with a script set in place, like the code does it."""
    result = bytearray(native.data)
    result[how.target:how.target + how.size] = record
    for address, field in how.words.items():
        result[address:address + 2] = record[field:field + 2]
    if how.relocation:
        scripts, size, pointer, base = how.relocation
        table = scripts + _word(result, size)
        result[pointer:pointer + 2] = table.to_bytes(2, 'little')
        while table + 5 < len(result) and result[table] != 0xff:
            if result[table] == 1:
                table += 5
                continue
            result[table + 1:table + 3] = (_word(result, table + 1) + base & 0xffff).to_bytes(2, 'little')
            table += 3
    return bytes(result)


def _moved(script: Script, distance: int) -> Script:
    return replace(script, offset=script.offset + distance, end=script.end + distance, instructions=tuple(
        replace(i, offset=i.offset + distance,
                operand_offset=None if i.operand_offset is None else i.operand_offset + distance)
        for i in script.instructions))


def _script_set(native: Native, family: str, number: int, start: int, how: _Copy, clocks: dict[int, str]) -> dict:
    """Decode the scripts of a set at the address where the BIOS puts them."""
    target, size = how.target, how.size
    record = native.image[start:start + size]
    if len(record) != size or target + size > len(native.data):
        raise BiosError(f'script set {number}: {size:#x} bytes at {start:#x} exceed the image')
    changed = _install(native, record, how)
    found = discover_scripts(changed)[0]
    after = copy(native)  # The same code with other data.
    after.data = changed
    found += after.scripts(found)
    distance = start - target
    tables = []
    for table in discover_tables(changed)[0]:
        if target < table['offset'] < target + size:
            tables.append({**table, 'offset': table['offset'] + distance, 'end': table['end'] + distance, 'fields': [
                {**field, 'offset': field['offset'] + distance} for field in table['fields']]})
    first = min((script.offset for script in found if target <= script.offset < target + size), default=target)
    return dict(id=number, offset=start, end=start + size, image_offset=target,
                header_size=min(first - target, max(how.words.values(), default=0) + 2),
                **{name: _word(record, how.words[address]) for address, name in clocks.items() if address in how.words},
                other_words={address: _word(record, field) for address, field in how.words.items() if address not in clocks},
                scripts=[{**lift_script(_moved(script, distance), native.semantics, family), 'end': script.end + distance}
                         for script in found if target <= script.offset < target + size],
                tables=tables)


def discover(native: Native, family: str, tables: Iterable[dict]) -> tuple[dict | None, list[str]]:
    image = native.image
    if image[START:START + 4] != SIGNATURE:
        return None, []
    rom = _Reader(image)
    rom.size = len(image)
    decoder = Decoder(rom)
    panels, sets = (_word(image, START + at) for at in (0x10, 0x12))

    def index(name: str, start: int, others: Iterable[int] = ()) -> list[int]:
        """Decode a list of offsets. Whatever comes after a list limits its length."""
        end = min((other for other in others if other > START + start), default=len(image))
        count = min(ENTRIES, (end - START - start) // 2)
        values = decoder.decode(name, START + start, lambda t: [
            t.add(f'{name}[{entry}]', entry * 2, 2) for entry in range(count)]) if start else {}
        return [START + value if value else 0 for value in values.values()]

    decoder.decode('library_header', START, lambda t: (t.string('signature', 0, 4), t.add('panels', 0x10, 2),
                                                       t.add('script_sets', 0x12, 2)))
    entries = index('script_set', sets)
    found = index('panel', panels, (START + sets, *entries))
    starts = sorted({*filter(None, found), START + panels})
    for number, offset in enumerate(found):
        if offset:
            following = min((start for start in starts if start > offset), default=0)
            decoder.panel(f'panel_{number}', offset, following)
    result = []
    copied = _find_copy(native)
    if any(entries) and copied is None:
        decoder.diagnostics.append('The code that copies the script sets of the panel library was not found')
    elif copied:
        clocks = {field['offset']: field['name'] for table in tables if table['name'] == 'pll_info'
                  for field in table['fields'] if field['name'] in ('core_clock', 'memory_clock')}
        for number, offset in enumerate(entries):
            if offset:
                try:
                    result.append(_script_set(native, family, number, offset, copied, clocks))
                except BiosError as error:
                    decoder.diagnostics.append(str(error))
    return dict(offset=START, tables=decoder.tables, script_sets=result), decoder.diagnostics


def coverage(native: Native, library: dict | None) -> list[dict]:
    """Divide what follows the main image into regions, like combios_lift.coverage."""
    image, start = native.image, len(native.data)
    kinds: list[tuple[str, str] | None] = [None] * (len(image) - start)

    def mark(at: int, end: int, kind: str, name: str = '') -> None:
        for index in range(max(at - start, 0), min(end - start, len(kinds))):
            if kinds[index] is None:
                kinds[index] = kind, name

    if library:
        owners = [('', library['tables'], ())]
        owners += [(f'script_set_{entry["id"]}.', entry['tables'], entry['scripts']) for entry in library['script_sets']]
        for prefix, tables, scripts in owners:
            for script in scripts:
                trailer = script['kind'] == 'ram' and native.semantics['ram_trailer'] is not None
                mark(script['offset'], script['end'] + trailer, 'script', prefix + script['name'])
            for table in tables:
                for field in table['fields']:
                    mark(field['offset'], field['offset'] + field['size'], 'table', prefix + table['name'])
        for entry in library['script_sets']:
            mark(entry['offset'], entry['offset'] + entry['header_size'], 'table', f'script_set_{entry["id"]}')
    for pattern, kind in ((rb'\0{8,}|\xff{8,}', 'padding'), (rb'[ -~]{6,}\0?', 'text'), (rb'(?:\0+|\xff+)\Z', 'padding')):
        for match in re.finditer(pattern, image[start:]):
            if not any(kinds[match.start():match.end()]):
                mark(start + match.start(), start + match.end(), kind)
    regions, at = [], 0
    for index in range(1, len(kinds) + 1):
        if index == len(kinds) or kinds[index] != kinds[at]:
            kind, name = kinds[at] or ('unknown', '')
            regions.append(dict(offset=start + at, end=start + index, kind=kind, name=name))
            at = index
    return regions


def _content(script: dict) -> tuple:
    return tuple(item['text'] for item in script['statements'])


def format_library(library: dict | None, scripts: Iterable[dict]) -> list[str]:
    if library is None:
        return []
    lines = [f'\nPanel library at ROM {library["offset"]:#x}. The code sees it at segment D000h, and it copies one script '
             'set over the main image. Pointers in a set are addresses after that copy.',
             *format_tables(library['tables'])]
    seen = {(script['name'], _content(script)): 'the main image' for script in scripts}
    for entry in library['script_sets']:
        name = f'script_set_{entry["id"]}'
        clocks = ', '.join(f'{label} {entry[key] / 100:g} MHz' for label, key in
                           (('core', 'core_clock'), ('memory', 'memory_clock')) if key in entry)
        lines.append(f'\n{name} @ {entry["offset"]:#06x} to {entry["end"]:#06x}, copied to {entry["image_offset"]:#06x}: {clocks}')
        lines.extend(f'  u16 cs:[{address:#x}] = {value:#x};' for address, value in entry['other_words'].items())
        for script in entry['scripts']:
            key = script['name'], _content(script)
            if key in seen:
                lines.append(f'  {script["name"]}: same as in {seen[key]}')
                continue
            seen[key] = name
            lines.append(f'  void {script["name"]}() {{')
            lines.extend(f'    /* ROM {item["offset"]:#06x} */ {item["text"]}' for item in script['statements'])
            lines.append('  }')
        lines.extend('  ' + line for line in format_tables(entry['tables']) if line)
    return lines
