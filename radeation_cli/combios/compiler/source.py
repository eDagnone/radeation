"""Write a COMBIOS image as source code, and compile that code back to an image.

An unchanged source gives the same bytes. radeation_cli/compiler/source.py has the part of the language for x86 code and
data. docs/combios.md describes the language.
"""
from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import replace
import hashlib
import json
import re

from ... import x86
from ...binary import BiosError
from ...compiler import source as common
from ...compiler.source import (RAW, SHORT, SIZES, Item, Part, Symbol, checked, data_text, fail, find_instruction, loaded_size, merges,
                                write_instruction)
from ...rabit_integrity import normalize, stored_key
from ...x86 import Code, Memory
from ..decompile import FAMILY_NAMES, MC_NAMES, MMIO_NAMES, PLL_NAMES, decompile, register_name
from ..lift import Lifter
from ..native import Native
from ..power import _Reader, _register_script
from ..scripts import Instruction, Script, decode_script, discover, mmio_delay_size
from .pointers import EMPTY, Pointers

FREE = 256  # Shorter runs of padding can be spare entries of a table.
STACK = 0x200  # Most images reserve this much for the stack of the startup code.


def _script_statement(i: Instruction, family: str) -> str:
    if i.operation == 'end':
        return 'return;'
    if i.operation in ('write', 'mask'):
        target = register_name(i.space, i.address, family)
        name = target.partition('[')[2][:-1]
        if _registers(i.space, family).get(name, i.address) != i.address:
            target = f'{i.space}[0x{i.address:04x}]'
        if i.operation == 'write':
            return f'{target} = 0x{i.value:08x};'
        if i.space == 'pll' and i.operand_size == 1:
            target += f'.byte{i.shift // 8}'
            return f'{target} = ({target} & 0x{i.and_mask >> i.shift & 255:02x}) | 0x{i.value >> i.shift:02x};'
        return f'{target} = ({target} & 0x{i.and_mask:08x}) | 0x{i.value:08x};'
    if i.operation == 'delay_ticks' and i.opcode == 0x8000:
        return f'delay({i.value:#x});'
    if i.operation in ('delay_ticks', 'special_mmio'):
        return f'command({i.opcode:#x}, {i.value:#x});'
    if i.operation == 'ram_wait':
        return 'wait_memory();'
    return f'command({i.address:#x});' if i.operation == 'special_pll' else f'reset_memory({i.opcode:#x}, {i.value:#x});'


def _registers(space: str, family: str) -> dict[str, int]:
    if space in ('pll', 'mc'):
        return {name: address for address, name in (PLL_NAMES if space == 'pll' else MC_NAMES).items()}
    return {name: address for address, name in {**MMIO_NAMES, **FAMILY_NAMES.get(family, {})}.items()}


def _comment(statement: str, text: str) -> str:
    return f'{statement}  // {text.rstrip(";")}' if text and text != statement else statement


def _decode(data: bytes, start: int, end: int, kind: str, name: str) -> Script:
    """Decode a script. A memory clock script has records of another format: a register, an AND mask and an OR value."""
    if kind == 'ram' or 'mem_clk_' not in name:
        return decode_script(data, start, kind, end=end, name=name, delay_size=mmio_delay_size(data) or 4)
    rom = _Reader(data)
    rom.size = len(data)
    return replace(_register_script(rom, start, kind, name), kind=f'{kind}_records')


class Writer:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.result = result = decompile(data)
        self.native = native = Native(data)
        self.pointers = Pointers(native, {table['offset'] for table in result['tables']})
        self.scripts = {(script['offset'], script['kind']): script for script in result['scripts']}
        for entry in (result['library'] or {}).get('script_sets', ()):
            for script in entry['scripts']:
                self.scripts.setdefault((script['offset'], script['kind']),
                                        {**script, 'name': f'set_{entry["id"]}_{script["name"]}'})
        self.lifter = Lifter(native, [_decode(data, script['offset'], script['end'], script['kind'], script['name'])
                                      for script in result['scripts']])
        self.texts = {item['offset']: item['text'] for routine in self.lifter.routines() for item in routine['statements']}
        self.fields = {}
        for table in (*result['tables'], *(result['library'] or {}).get('tables', ()),
                      *(table for entry in (result['library'] or {}).get('script_sets', ()) for table in entry['tables'])):
            for item in table['fields']:
                self.fields.setdefault(item['offset'], item)
        self._read_code(result['coverage'])
        # A label keeps its place in a script that gets more commands.
        used = {value for values in self.addresses.values() for value in values if value is not None}
        for start, (end, kind, _) in self.items.items():
            if kind.startswith('script'):
                script = self._script(start, kind)
                self.labels |= {script.end} if script.end < end else set()
                self.labels |= {i.offset for i in script.instructions if used & set(range(i.offset, i.offset + i.size))}
        self.labels -= self.items.keys()
        self.limits = self._limits()

    def _read_code(self, coverage: list[dict]) -> None:
        """Divide the image into parts, and find what the code refers to."""
        native, self.code = self.native, {}
        self.words = {word for table in native.jump_tables.values() for word in table.values()} | native.pointers
        for region in coverage:
            if region['kind'] in ('code', 'unused_code'):
                at = region['offset']
                while at < region['end']:
                    code = native.code.get(at) or x86.decode(native.data, at) if region['kind'] == 'unused_code' else native.code.get(at)
                    if code is None or code.end > region['end']:
                        at += 1
                        continue
                    self.code[at] = code
                    at = code.end
        self.items = self._items(coverage)
        self.starts = sorted(self.items)
        self.labels = {code.target for code in self.code.values() if code.target in self.code}
        self.labels |= {native.word(word) for word in self.words}
        self.addresses = {code.offset: self._addresses(code) for code in self.code.values()}

    def _items(self, coverage: list[dict]) -> dict[int, tuple[int, str, str]]:
        """Return the end, the kind and the name of each part of the image, by its start."""
        items, used, limit = {}, set(), loaded_size(self.data)
        stacks = [code.operands[1] for code in self.native.code.values() if code.name == 'mov' and code.operands[0] == 'sp'
                  and isinstance(code.operands[1], int)]

        def add(start: int, end: int, kind: str, name: str) -> None:
            name = re.sub(r'\W+', '_', name).strip('_')
            if name in used or not name or name[0].isdigit():
                name = f'{name or kind}_{start:04x}' if name[:1] and not name[:1].isdigit() else f'{kind}_{name or format(start, "04x")}'
            if name in used:
                name += f'_{start:04x}'
            used.add(name)
            items[start] = end, kind, name

        for region in coverage:
            at, end, kind = region['offset'], region['end'], region['kind']
            if kind in ('code', 'unused_code'):
                starts = [at, *(start for start in sorted(self.native.routines) if at < start < end and start in self.code)]
                for start, stop in zip(starts, [*starts[1:], end]):
                    add(start, stop, 'code', self.lifter.names.get(start, f'{"unused" if kind == "unused_code" else "code"}_{start:04x}'))
            elif kind == 'script':
                while at < end:
                    script = next((self.scripts[at, name] for name in ('mmio', 'pll', 'ram', 'mc') if (at, name) in self.scripts), None)
                    stop = script['end'] if script and script['terminated'] and script['end'] <= end else end
                    if stop < end <= stop + 2:  # The code reads the byte after some memory scripts.
                        stop = end
                    if stop != end or script and script['terminated']:
                        add(at, stop, 'script ' + _decode(self.data, at, script['end'], script['kind'], script['name']).kind, script['name'])
                    else:
                        add(at, stop, 'data', region['name'] + '_end')
                    at = stop
            else:
                block = self.data[at:end]
                for match in re.finditer(rb'(.)\1*', block, re.DOTALL) if kind == 'padding' else ():
                    start, stop = region['offset'] + match.start(), min(region['offset'] + match.end(), limit)
                    stop = min([stop, *(top - STACK for top in stacks if start < top and top - STACK < stop)])
                    if stop - start >= FREE:
                        if start > at:
                            add(at, start, 'data', 'padding')
                        add(start, stop, 'free', 'free')
                        at = stop
                if at < end:
                    add(at, end, kind if kind in ('table', 'command') else 'data', region['name'] or kind)
        return items

    def symbol(self, address: int, limit: int = 0x10000) -> int | Symbol:
        """Name an address, or return it if nothing starts there or at most `limit` bytes before."""
        if address in self.labels:
            return Symbol(f'L_{address:04x}')
        start = self.starts[bisect_right(self.starts, address) - 1]
        end, kind, name = self.items[start]
        if kind.startswith('script') and (near := max((label for label in self.labels if start < label <= address), default=0)):
            return Symbol(f'L_{near:04x}', address - near)
        if kind == 'free' or address - start > (0 if kind == 'code' else limit) or address >= len(self.native.data):
            return address
        return Symbol(name, address - start)

    def _end(self, address: int) -> Symbol:
        """Name the end of a part, such as the stack, which grows down from there."""
        start = self.starts[bisect_right(self.starts, address - 1) - 1]
        return Symbol(self.items[start][2], address - start)

    def target(self, address: int) -> str:
        found = self.symbol(address, 0) if address in self.code else address
        return found.name if isinstance(found, Symbol) else f'{found:#x}'

    def _script(self, start: int, kind: str) -> Script:
        script = self.scripts[start, kind[7:].removesuffix('_records')]
        return _decode(self.data, start, script['end'], script['kind'], script['name'])

    def _addresses(self, code: Code) -> list[int | None]:
        """Return the address in the image that each operand has, if any."""
        found = []
        for value in code.operands:
            address = None
            if isinstance(value, Memory):
                offset = value.offset & 0xffff
                near = self.pointers.in_image(value, self.pointers.states.get(code.offset, EMPTY)) and (0x80 <= offset < 0xff80 if value.base else offset >= 0x50)
                if near or code.name == 'lea' and not value.base and offset >= 0x50:
                    address = offset
            elif isinstance(value, int) and code.width > 1 and 0x80 <= value < (0xff80 if code.name == 'add' else 0x10000) and code.offset in self.native.code \
                    and self.pointers.is_address(code, value):
                address = value
            found.append(address)
        return found

    def _limits(self) -> dict[int, Symbol]:
        """Find the numbers that the code compares with the address of a table, such as its end.

        Something else can start at the end of a table, so these need the name of the table.
        """
        reached: dict[int, set[int]] = {}  # The tables whose address gets to each comparison
        code, found = self.native.code, {}

        def note(offset: int, value: int, start: int) -> None:
            if start <= value <= self.items[start][0]:
                found[offset] = Symbol(self.items[start][2], value - start)

        loads = [(code[at], value) for at, values in self.addresses.items() if at in code
                 for value, operand in zip(values, code[at].operands) if value is not None and isinstance(operand, int)]
        for load, value in loads:
            start = self.starts[bisect_right(self.starts, value) - 1]
            if self.items[start][1] in ('table', 'data') or self.items[start][2].startswith('unused'):
                for at in self.pointers.comparisons(load, value):
                    reached.setdefault(at, set()).add(start)
        for at, starts in reached.items():
            if isinstance(code[at].operands[1], int):
                for start in starts:
                    note(at, code[at].operands[1], start)
        ends = {end for start in set().union(*reached.values()) for end in range(start + 1, self.items[start][0] + 1)}
        for at, instruction in code.items():  # The end can also be in a register.
            if instruction.name == 'mov' and instruction.operands[1] in ends:
                for other in self.pointers.comparisons(instruction, instruction.operands[1]) & reached.keys():
                    if isinstance(code[other].operands[1], str):
                        for start in reached[other]:
                            if start < instruction.operands[1]:
                                note(at, instruction.operands[1], start)
        return found

    def named(self, code: Code) -> Code:
        """Replace the numbers of an instruction that are addresses in the image."""
        operands = []
        if code.offset in self.limits:
            return replace(code, operands=(code.operands[0], self.limits[code.offset]))
        for value, address in zip(code.operands, self.addresses[code.offset]):
            if address is not None:
                found = self._end(address) if code.operands[0] == 'sp' else self.symbol(address)
                value = found if not isinstance(value, Memory) else replace(value, offset=found) if isinstance(found, Symbol) else value
            operands.append(value)
        return replace(code, operands=tuple(operands))

    def hint(self, code: Code) -> str:
        """Return the bytes of an instruction if the compiler would choose others."""
        raw = self.data[code.offset:code.end]
        if code.target is not None:
            if raw not in x86.assemble(replace(code, offset=0, size=0, target=code.target - code.offset & 0xffff)):
                raise BiosError(f'Unsupported encoding of the branch at {code.offset:#x}')
            return ''
        try:
            usual = x86.assemble(find_instruction(code.name, *code.operands, repeat=code.repeat))[0]
        except BiosError:
            usual = b''
        return '' if usual == raw else f' {{{raw.hex()}}}'

    def lines(self) -> Iterator[str]:
        data = self.data
        key = stored_key(data)
        yield '// Source of a COMBIOS image. Names after & are addresses. Text after // has no effect.'
        yield f'size {len(data):#x};'
        yield f'chip {self.lifter.family or "other"};'
        yield f'delay_size {mmio_delay_size(data) or 4};'
        yield f'unchanged {hashlib.sha256(data).hexdigest()};  // Without a change, the integrity data stays as it is.'
        if key:
            yield f'integrity_key {key.hex()};'
        for start in self.starts:
            end, kind, name = self.items[start]
            yield ''
            if kind == 'free':
                yield f'free {name} @ 0x{start:04x} {{'
                yield f'  fill unused = 0x{data[start]:02x} * {end - start:#x};'
            else:
                yield f'{kind} {name} @ 0x{start:04x} {{'
                yield from (self.code_lines(start, end) if kind == 'code' else self.script_lines(start, kind[7:])
                            if kind.startswith('script') else self.data_lines(start, end))
            yield '}'

    def code_lines(self, start: int, end: int) -> Iterator[str]:
        at = start
        while at < end:
            if at in self.labels:
                yield f'L_{at:04x}:'
            code = self.code.get(at)
            if code is None:
                yield f'  raw({data_text(self.data[at:at + 1])});'
                at += 1
                continue
            following = self.code.get(code.end) if code.end < end and code.end not in self.labels else None
            compared, hint = None, self.hint(code)
            if merges(code, following):
                compared, code = self.named(code), following
            text, branch = self.texts.get(code.offset, ''), code.target is not None
            if branch:
                saved = code.size - 2 if code.end <= code.target < end else 0  # A short branch would bring the target closer.
                near = code.name not in ('call', *SHORT) and code.size > 2 and -128 <= code.target - code.offset - 2 - saved < 128
                if compared:
                    self.hint(code)  # It checks the branch.
                statement = write_instruction(code, self.target(code.target), compared)
                statement = statement.replace('goto ', 'goto near ') if near else statement
            else:
                statement = write_instruction(self.named(code))
            if not (code.name in ('in', 'out', 'int') or code.name == 'call' and text != statement or 'bios_data' in text):
                text = ''
            yield '  ' + _comment(statement + hint, text)
            at = code.end

    def script_lines(self, start: int, kind: str) -> Iterator[str]:
        lifted, script = self.scripts[start, kind.removesuffix('_records')], self._script(start, f'script {kind}')
        for i, item in zip(script.instructions, lifted['statements'], strict=True):
            if i.offset in self.labels:
                yield f'L_{i.offset:04x}:'
            statement = _script_statement(i, self.lifter.family)
            raw = self.data[i.offset:i.offset + i.size]
            if _compile_script(statement, kind, self.lifter.family, i.size if kind == 'mmio' and i.opcode & 0x8000 else 4) != raw:
                statement += f' {{{raw.hex()}}}'
            text = '' if i.operation == 'mask' and i.space == 'pll' else item['text']
            yield '  ' + _comment(statement, text)
        if script.end < (end := self.items[start][0]):
            yield f'L_{script.end:04x}:'
            yield f'  raw({data_text(self.data[script.end:end])});  // The code reads this after the script.'

    def data_lines(self, start: int, end: int) -> Iterator[str]:
        at, data = start, self.data
        while at < end:
            item = self.fields.get(at)
            if at in self.labels:
                yield f'L_{at:04x}:'
            if at in self.words and at + 2 <= end:
                yield f'  u16 entry = {self.symbol(self.native.word(at), 0)};'
                at += 2
            elif item and at + item['size'] <= end:
                yield '  ' + self.field(at, item)
                at += item['size']
            else:
                stop = min((other for other in range(at + 1, min(at + 16, end)) if other in self.fields or other in self.words or other in self.labels),
                           default=min(at + 16, end))
                yield f'  bytes data = {data_text(data[at:stop])};'
                at = stop

    def field(self, at: int, item: dict) -> str:
        raw, name = self.data[at:at + item['size']], item['name']
        text = item['text'] if isinstance(item['text'], str) else ''
        if isinstance(item['value'], int) and len(raw) in SIZES.values():
            value = int.from_bytes(raw, 'little')
            pointer = re.fullmatch(r'at ROM (0x[0-9a-f]+)', text)
            if pointer and int(pointer[1], 16) == value and isinstance(self.symbol(value), Symbol):
                return f'u{len(raw) * 8} {name} = {self.symbol(value)};'
            return _comment(f'u{len(raw) * 8} {name} = {value:#0{2 * len(raw) + 2}x};', text)
        if len(raw) > 3 and re.fullmatch(rb'[ -~\r\n]+\0?', raw):
            return f'text {name} = {json.dumps(raw.decode("ascii"))};'
        return _comment(f'bytes {name} = {data_text(raw)};', text)


# ---- Reading scripts ----

def _compile_script(text: str, kind: str, family: str, delay_size: int) -> bytes:
    """Compile one command of a script."""
    text = text.rstrip(';')
    if text == 'return':
        return {'mmio': b'\0\0', 'pll': b'\0', 'mmio_records': b'\xff\xff'}.get(kind, b'\xff')
    if match := re.fullmatch(r'(delay|command|reset_memory)\((\w+)(?:, (\w+))?\)|wait_memory\(\)', text):
        name, first, second = match[1], int(match[2] or '0', 0), int(match[3] or '0', 0)
        if name and bool(match[3]) != (name == 'reset_memory' or name == 'command' and kind == 'mmio'):
            raise BiosError(f'{name} has a wrong number of arguments')
        if max(first, second) > 0xffff:
            raise BiosError(f'{max(first, second):#x} is too large')
        if kind == 'ram' and name in (None, 'reset_memory'):
            return b'\x0f' if name is None else bytes([first]) + second.to_bytes(2, 'little')
        if kind == 'pll' and name == 'command' and first < 0x80:
            return bytes([0x80 | first])
        if kind == 'mmio' and name in ('delay', 'command'):
            opcode, count = (0x8000, first) if name == 'delay' else (first, second)
            return opcode.to_bytes(2, 'little') + count.to_bytes(delay_size - 2, 'little')
    if match := re.fullmatch(r'((mmio|io|pll|mc)\[(\w+)\](?:\.byte([0-3]))?) = (?:\((.+?) & (\w+)\) \| )?(\w+)', text):
        target, space, name, byte, same, keep, value = match.groups()
        address = _registers(space, family).get(name)
        address = int(name, 0) if address is None else address
        limit, number, mask = (0x40 if space == 'pll' else 0x100 if space == 'io' else 0x2000), int(value, 0), int(keep or '0', 0)
        if kind == f'{space}_records' and not byte and same in (None, target) and address < {'mmio': 0x2000, 'pll': 0x40, 'mc': 0xff}[space] \
                and not address & (space == 'mmio') * 3:
            index = (address // 4).to_bytes(2, 'little') if space == 'mmio' else bytes([address])
            return index + mask.to_bytes(4, 'little') + number.to_bytes(4, 'little')
        if kind == ('pll' if space == 'pll' else 'mmio') and address < limit and bool(byte) == (space == 'pll' and bool(keep)) \
                and same in (None, target):
            if space == 'pll':
                return bytes([0x40 | address, int(byte), mask, number]) if keep else bytes([address]) + number.to_bytes(4, 'little')
            opcode = address | (0x2000 if space == 'io' else 0) | (0x4000 if keep else 0)
            return opcode.to_bytes(2, 'little') + (mask.to_bytes(4, 'little') if keep else b'') + number.to_bytes(4, 'little')
    raise BiosError(f'unknown command of a {kind} script: {text!r}')


def _check_script(item: Item, options: dict[str, str]) -> None:
    """Decode a script again. Some commands look like the end of a script or like other commands in their encoding."""
    kind, parts = item.kind[7:], [part for part in item.parts if part.data]
    while parts and RAW.fullmatch(parts[-1].text):  # Bytes after the script
        parts.pop()
    if [index for index, part in enumerate(parts) if part.text == 'return'] != [len(parts) - 1]:
        raise fail(item.line, f'{item.name} has to end with its only return')
    if kind.endswith('_records'):  # These all have the same size.
        if raw := next((part for part in parts if RAW.fullmatch(part.text)), None):
            raise fail(raw.line, 'raw bytes can only follow the script')
        return
    raw, at = b''.join(part.data for part in parts), 0
    script = decode_script(raw, 0, kind, delay_size=int(options.get('delay_size', '4'), 0))
    for index, part in enumerate(parts):
        found = script.instructions[index] if index < len(script.instructions) else None
        word = re.match(r'\w*', part.text)[0]
        wanted = {'return': ('end',), 'delay': ('delay_ticks',), 'command': ('delay_ticks', 'special_mmio', 'special_pll'),
                  'reset_memory': ('ram_reset',), 'wait_memory': ('ram_wait',)}.get(word, ('write', 'mask'))
        if found is None or (found.offset, found.size) != (at, len(part.data)) or found.operation not in wanted \
                or wanted[0] == 'write' and found.space != word:
            raise fail(part.line, f'the BIOS would read {part.text!r} as another command' if index < 999 or kind != 'pll'
                       else 'the BIOS stops a pll script after 999 commands')
        at += len(part.data)


def _command_parts(item: Item, statement: str, hint: bytes, line: int, options: dict[str, str]) -> list[Part]:
    """Read one command of a script."""
    if match := RAW.fullmatch(statement):
        return [Part(statement, line, data=bytes.fromhex(match[1]))]
    raw = hint or _compile_script(statement, item.kind[7:], options.get('chip', ''), int(options.get('delay_size', '4'), 0))
    if hint:
        _check_command(statement, hint, item.kind[7:], options)
    return [Part(statement, line, data=raw)]


def _check_command(statement: str, hint: bytes, kind: str, options: dict[str, str]) -> None:
    script = decode_script(hint, 0, kind, delay_size=int(options.get('delay_size', '4'), 0))
    if not script.instructions or _script_statement(script.instructions[0], options.get('chip', '')).rstrip(';') != statement:
        raise BiosError(f'the bytes {{{hint.hex()}}} do not match the statement. Remove them after an edit')


# ---- Compiling ----

class Syntax(common.Syntax):
    kinds = r'script (?:mmio|pll|ram|(?:mmio|pll|mc)_records)'
    commands = staticmethod(_command_parts)
    check = staticmethod(_check_script)

    @staticmethod
    def option(name: str, value: str) -> None:
        if name == 'delay_size':
            if int(value, 0) not in (4, 6):
                raise BiosError(f'{value} is not a valid delay_size')
        elif name != 'chip':
            common.Syntax.option(name, value)


class Compiler(common.Compiler):
    syntax = Syntax

    def finish(self, result: bytes) -> bytes:
        self.check_scripts(result)
        return normalize(result, key=bytes.fromhex(self.options.get('integrity_key', '')))

    def check_scripts(self, result: bytes) -> None:
        """Check what the BIOS and drivers expect of the scripts, apart from their addresses."""
        size, used = mmio_delay_size(result), int(self.options.get('delay_size', '4'), 0)
        if size not in (None, used):
            raise BiosError(f'delay_size is {used}, but the code of this BIOS reads {size} bytes')
        # Drivers look for this script two bytes after the end of mem_config.
        found = next((script.offset for script in discover(result)[0] if script.name == 'ram_reset'), None)
        for item in self.items:
            if (item.name == 'ram_reset' or item.name == 'mem_config' and found) and not any(
                    other.kind == 'script ram' and self.placed[other.name] == found for other in self.items):
                raise fail(item.line, 'drivers look for the script ram_reset right after mem_config, but it does not start '
                           f'{"there" if found is None else f"at {found:#x}"}. Keep the size and the place of both')


def compile_source(text: str) -> tuple[bytes, list[str]]:
    """Compile a source. Return the image, and notes about parts with a new address."""
    compiler = Compiler(text)
    return compiler.compile(), compiler.notes


def write(data: bytes | bytearray) -> str:
    """Return the source code of an image."""
    data = bytes(data)
    return checked(data, Writer(data).lines(), compile_source)
