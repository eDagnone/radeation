"""Write an ATOMBIOS image as source code, and compile that code back to an image.

An unchanged source gives the same bytes. In a changed one, whatever no longer fits its place moves to free space, and
the names that refer to it get the new address. docs/atombios.md describes the language.
"""
from __future__ import annotations

import base64
from collections.abc import Iterator
import hashlib
import re

from ...binary import DATA_TABLE_NAMES, BiosError, Image
from ...combios.code_tables import _vbe_info
from ...combios.compiler import source as combios
from ...combios.compiler.source import Item, Part, Symbol, _data_part, _fail, data_text
from ...combios.lift import Lifter, coverage
from ...combios.power import _Reader
from ...combios.tables import _pci_data, _pmid, _pointer, _Table
from ...rabit_integrity import _Rom, _rotate_checksum, normalize, stored_key
from ..disasm import _TABLE_NAMES, disassemble_table
from ..rom_data import classify_spans
from . import bytecode
from .bytecode import DATA_POINTER, THIS
from .native import AtomNative
from .pointers import AtomPointers

LARGEST = 0x1000000  # No image is larger, including the firmware behind the BIOS.
DATA_KINDS = ('process_ds_container', 'process_ds_tail', 'patch_stamp')
TIMINGS = {  # The rows of StandardVESA_Timing, by its revision
    1: (*((name, 2) for name in ('h_total', 'h_active', 'h_sync_start', 'h_sync_width', 'v_total', 'v_active', 'v_sync_start',
                                 'v_sync_width', 'pixel_clock', 'flags', 'overscan_right', 'overscan_left', 'overscan_bottom',
                                 'overscan_top', 'reserved')), ('mode', 1), ('refresh_rate', 1)),
    2: (*((name, 2) for name in ('pixel_clock', 'h_active', 'h_blank', 'v_active', 'v_blank', 'h_sync_offset', 'h_sync_width',
                                 'v_sync_offset', 'v_sync_width', 'h_image_size', 'v_image_size')), ('h_border', 1), ('v_border', 1),
        ('flags', 2), ('mode', 1), ('refresh_rate', 1))}
DEPTHS = {0x02: '8 bpp', 0x06: '15 bpp', 0x16: '16 bpp', 0x0a: '32 bpp', 0: 'text or 4 bpp'}
# The commands of IndirectIOAccess, with their sizes. A number selects a program by its start command.
IO_COMMANDS = (('nop', 1), ('start', 2), ('read', 3), ('write', 3), ('clear', 3), ('set', 3), ('move_index', 4), ('move_attribute', 4),
               ('move_data', 4), ('end', 3))


def _u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], 'little')


# ---- Writing source code ----

def _rom_header(t: _Table) -> None:
    t.add('signature', 0, 2)
    t.add('size', 2, 1, lambda blocks: f'{blocks * 512} bytes')
    t.add('pci_data', 0x18, 2, _pointer)
    t.string('bios_signature', 0x1e, 3)
    t.add('checksum', 0x21, 1, 'the compiler updates this')
    t.string('signature_string', 0x30, 10)
    t.add('atom_header', 0x48, 2, _pointer)
    t.string('build_time', 0x50, 18)
    t.add('part_number', 0x6e, 2, _pointer)


def _atom_header(t: _Table) -> None:
    t.add('size', 0, 2)
    t.add('format', 2, 1)
    t.add('revision', 3, 1)
    t.string('signature', 4, 4)
    for index, name in enumerate(('runtime_segment', 'protected_mode_info', 'config_filename', 'crc_block', 'boot_message', 'int10_entry',
                                  'pci_address', 'io_address', 'subsystem_vendor', 'subsystem_device', 'pci_data', 'command_directory',
                                  'data_directory')):
        t.add(name, 8 + 2 * index, 2, '' if index in (0, 6, 7, 8, 9) else _pointer)


class _Writer(combios._Writer):
    def __init__(self, data: bytes) -> None:
        self.data, self.image = data, Image(data, strict=False)
        self.native = AtomNative(data)
        self.lifter = Lifter(self.native)
        self.texts = {item['offset']: item['text'] for routine in self.lifter.routines() for item in routine['statements']}
        self.directories: dict[str, dict[int, str]] = {'command': {}, 'data': {}}  # The name of the part for each number
        self.tables: dict[int, tuple[int, str, str]] = {}
        self._find_tables()
        fixed = self._fixed_tables()
        self.fields = {item['offset']: item for table in fixed for item in table['fields']}
        self.pointers = AtomPointers(self.native, self.tables)
        spans = [(start, end, kind, name) for start, (end, kind, name) in self.tables.items()]
        self._read_code(coverage(self.native, (), fixed, spans))
        self.references: dict[int, int] = {}  # The place in the image that an operand refers to, by the address of the number
        self.absolute: set[int] = set()  # Those among them that are not relative to the start of the table
        self.unknown: set[int] = set()  # Bytes in command tables that no known rule explains
        self.instructions = {start: self._decode(start) for start, (_, kind, _) in self.items.items() if kind == 'command'}
        for start, (_, kind, name) in self.items.items():
            if kind == 'table' and start in self.tables:
                self._table_fields(start, name)
        self.ends = {end for start, (end, _, _) in self.items.items() if start in self.instructions and end in self.labels}
        self.labels -= self.items.keys()
        self.limits = self._limits()

    def _find_tables(self) -> None:
        """Name the tables of both directories. A second entry for the same table uses the name of the first."""
        taken = set()
        for at, code in self.native.code.items():
            taken.update(range(at, code.end))
        for table in self.image.tables:
            start, end, index, kind = table['offset'], table['offset'] + table['size'], table['index'], table['kind']
            if start in self.tables and end == self.tables[start][0]:
                self.directories[kind][index] = self.tables[start][2]
            elif not (kind == 'data' and not index) and not taken & set(range(start, end)):  # The first entry is code.
                taken.update(range(start, end))
                name = _TABLE_NAMES.get(index, f'command_{index}') if kind == 'command' else table['name']
                self.tables[start] = end, 'command' if kind == 'command' else 'table', re.sub(r'\W+', '_', name)
                self.directories[kind][index] = self.tables[start][2]

    def _fixed_tables(self) -> list[dict]:
        rom, header, tables = _Reader(self.data), self.image.header, []

        def add(name: str, at: int, layout) -> None:
            table = _Table(rom, name, at)
            layout(table)
            tables.append(table.record())

        def directory(t: _Table, kind: str, names: dict[int, str]) -> None:
            t.add('size', 0, 2)
            t.add('format', 2, 1)
            t.add('revision', 3, 1)
            for index in range((_u16(self.data, t.offset) - 4) // 2):
                t.add(names.get(index, f'{kind}_{index}'), 4 + 2 * index, 2, _pointer)

        add('rom_header', 0, _rom_header)
        add('pci_data', self.image.pcir, _pci_data)
        add('atom_header', header, _atom_header)
        names = {_u16(self.data, 0x6e): 'part_number', _u16(self.data, header + 0xc): 'config_filename',
                 _u16(self.data, header + 0x10): 'boot_message'}
        for text in re.finditer(rb'[ -~\r\n]{4,}\0', self.data[0x70:header]):
            add(names.pop(text.start() + 0x70, f'text_{text.start() + 0x70:04x}'), text.start() + 0x70, lambda t: t.string('text', 0))
        if self.data[(block := _u16(self.data, header + 0xa)):block + 4] == b'PMID':
            add('protected_mode_info', block, _pmid)
        add('crc_block', _u16(self.data, header + 0xe), lambda t: (t.add('rotated_checksum', 0, 4, 'the compiler updates this'),
                                                                   t.bytes('unknown', 4, 8), t.bytes('digest', 12, 16)))
        if (block := self.data.find(b'VESA\0\3', 0, 0x10000)) >= 0:  # The answer to the first VBE function
            add('vbe_info', block, _vbe_info)
        for kind, at, names in (('command', 0x1e, _TABLE_NAMES), ('data', 0x20, dict(enumerate(DATA_TABLE_NAMES)))):
            if _u16(self.data, header + at):
                add(f'{kind}_directory', _u16(self.data, header + at), lambda t: directory(t, kind, names))
        return tables

    def symbol(self, address: int, limit: int = 0x10000) -> int | Symbol:
        if self.items.get(address + 1, ('',) * 3)[2] == 'boot_message':  # One BIOS shows it from the byte before.
            return Symbol('boot_message', -1)
        return super().symbol(address, limit)

    # ---- Command tables ----

    def _decode(self, start: int) -> dict[int, dict]:
        """Return the instructions of a command table by their address in the image, and note what they refer to."""
        end, _, _ = self.items[start]
        raw = self.data[start:end]
        report = disassemble_table(raw)
        spans, unknown = classify_spans(raw, dict(index=0, offset=start), report)
        found = {i['offset']: i for i in report['instructions']}
        for span in spans:
            found.update({i['offset']: i for i in span.get('instructions', ())})
        data = [(span['offset'] + 3 * (span['classification'] != 'patch_stamp'), span['offset'] + span['size']) for span in spans
                if span['classification'] in DATA_KINDS]
        for span in spans:
            if span['classification'] in DATA_KINDS and span['offset'] not in found:  # Nothing leads to this instruction.
                if span['classification'] != 'patch_stamp':
                    found[span['offset']] = dict(name='PROCESS_DS', opcode=0x7a, operands=[], size=3, offset=span['offset'],
                                                 payload=dict(size=_u16(raw, span['offset'] + 1)))
        for instruction in found.values():
            for target in (instruction.get('target'), *(case['target'] for case in instruction.get('cases', ()))):
                if target is not None:
                    self.labels.add(start + target)
            if 'payload' in instruction and (target := instruction['offset'] + 3 + instruction['payload']['size']) <= len(raw):
                self.labels.add(start + target)
                self.references[start + instruction['offset'] + 1] = start + target
        for at, target in _own_data(report['instructions'], data).items():
            self.references[start + at] = start + target
            self.labels.add(start + target)
        for instruction in report['instructions']:  # One known table compares its data pointer with an address in the image.
            operands = [(operand['space'], operand['value']) for operand in instruction['operands']]
            if instruction['name'] == 'COMPARE' and operands[0] == ('WS', DATA_POINTER) and operands[1][0] == 'IMM' \
                    and any(start + first <= operands[1][1] < start + last for first, last in data):
                self.references[at := start + instruction['operands'][1]['encoded_offset']] = operands[1][1]
                self.absolute.add(at)
                self.labels.add(operands[1][1])
        self.unknown |= {start + span['offset'] for span in unknown}
        return {start + offset: found[offset] for offset in sorted(found)}

    def command_lines(self, start: int, end: int) -> Iterator[str]:
        data, code, name = self.data, self.instructions[start], self.items[start][2]
        yield f'  u16 size = sizeof({name});'
        for at, field in enumerate(('format', 'revision', 'workspace', 'parameters'), start + 2):
            yield f'  u8 {field} = {data[at]:#04x};' + (f'  // {data[at] // 4} registers' if field == 'workspace' else '')

        def label(target: int) -> str:
            return f'L_{start + target:04x}'

        def reference(instruction: dict, operand: dict) -> str | None:
            at = start + operand.get('encoded_offset', instruction['offset'] + 1)
            if at in self.references:
                return f'L_{self.references[at]:04x}' if not operand else \
                    f'&L_{self.references[at]:04x}' + (f'-&{name}' if at not in self.absolute else '')
            kind = {'CALL_TABLE': 'command', 'SET_DATA_BLOCK': 'data'}.get(instruction['name'], '')
            if kind == 'data' and operand['value'] == THIS:
                return 'this'
            names = self.directories.get(kind, {})
            found = names.get(operand.get('value', -1), '')
            return found if found and list(names.values()).index(found) == list(names).index(operand['value']) else None

        at = start + 6
        while at < end:
            if at in self.labels:
                yield f'L_{at:04x}:'
            instruction = code.get(at)
            if instruction is None:
                stop = min((other for other in range(at + 1, min(at + 16, end)) if other in code or other in self.labels),
                           default=min(at + 16, end))
                yield f'  bytes {"unknown" if at in self.unknown else "data"} = {data_text(data[at:stop])};'
                at = stop
                continue
            following = code.get(at + instruction['size'])
            compared, last = None, instruction
            if bytecode.merges(instruction, following) and at + instruction['size'] not in self.labels:
                compared, last = instruction, following
            lines = bytecode.statement(last, reference, label, compared)
            for one in (compared, last) if compared else (last,):  # The first one can have an unusual encoding.
                hint = self._hint(one, name)
                if hint and compared:
                    lines = [*bytecode.statement(compared, reference, label), *bytecode.statement(last, reference, label)]
                    lines[0] += hint
                    break
                lines[0] += hint
            yield from (f'  {"  " * line.startswith("case")}{line}' for line in lines)
            at += sum(one['size'] for one in ((compared, last) if compared else (last,))) if 'payload' not in last else 3
        if end in self.ends:
            yield f'L_{end:04x}:'

    def _hint(self, instruction: dict, table: str) -> str:
        """Return the bytes of an instruction if the compiler would choose others."""
        if instruction['name'] in ('JUMP', 'PROCESS_DS'):
            return ''
        lines, before = bytecode.statement(instruction, lambda *_: None, lambda target: 'L'), []
        for line in lines:
            before += bytecode.compile_statement(line.rstrip(';'), table, b'', 0, before)
        usual, raw = b''.join(part.data for part in before), bytearray.fromhex(instruction['raw'])
        if instruction['name'] == 'SWITCH':
            return '' if usual[:2] == raw[:2] else f' {{{raw[:3 + (raw[1] & 7 in (0, 4))].hex()}}}'
        return '' if usual == raw else f' {{{raw.hex()}}}'

    # ---- Data tables ----

    def _table_fields(self, start: int, name: str) -> None:
        data, end = self.data, self.items[start][0]

        def add(at: int, size: int, field: str, text: str = '', symbol: Symbol | None = None) -> int:
            self.fields[at] = dict(offset=at, size=size, name=field, value=int.from_bytes(data[at:at + size], 'little'), text=text, symbol=symbol)
            return at + size

        add(start, 2, 'size', symbol=Symbol(f'{name}.end', 0, name))
        add(start + 2, 1, 'format')
        at, revision = add(start + 3, 1, 'revision'), data[start + 3]
        if name == 'StandardVESA_Timing' and data[start + 2] == 1 and revision in TIMINGS:
            while at + sum(size for _, size in TIMINGS[revision]) <= end:
                for field, size in TIMINGS[revision]:
                    at = add(at, size, field)
        elif name == 'VESA_ToInternalModeLUT':
            while at + 4 <= end:
                at = add(add(add(at, 2, 'vbe_mode'), 1, 'depth', DEPTHS.get(data[at + 2], '')), 1, 'timing_mode')
        elif name == 'Object_Header' and revision <= 3:
            self._object_fields(start, end, name, add)
        elif name == 'IndirectIOAccess':
            while at < end and data[at] < len(IO_COMMANDS) and at + IO_COMMANDS[data[at]][1] <= end:
                field, size = IO_COMMANDS[data[at]]
                self.fields[at] = dict(offset=at, size=size, name=field, value=data[at:at + size].hex(), text='')
                at += size
        else:
            self._known_fields(start, end)

    def _object_fields(self, start: int, end: int, name: str, add) -> None:
        """Name the offsets in the list of connectors and encoders. In the oldest cards, they are addresses in the image."""
        base = 0 if any(_u16(self.data, start + at) > start for at in (6, 8, 10)) else start

        def link(at: int, field: str) -> int:
            target = base + _u16(self.data, at)
            if start < target < end and target not in self.fields:
                self.labels.add(target)
            known = target in self.labels
            add(at, 2, field, symbol=Symbol(f'L_{target:04x}', 0, name if base else '') if known and _u16(self.data, at) else None)
            return target if known and _u16(self.data, at) else 0

        add(start + 4, 2, 'supported_devices')
        for at, kind in ((6, 'connectors'), (8, 'routers'), (10, 'encoders'), (12, 'protections')):
            if list_at := link(start + at, kind):
                add(list_at, 1, 'number_of_objects')
                for row in range(list_at + 4, min(list_at + 4 + 8 * self.data[list_at], end - 7), 8):
                    add(row, 2, 'object_id')
                    link(row + 2, 'source_and_destination')
                    link(row + 4, 'record')

    def _known_fields(self, start: int, end: int) -> None:
        """Name the values that the editor knows. Several of them can share a number."""
        from ...engine import schema_for
        if not hasattr(self, 'schema'):
            try:
                self.schema = schema_for(self.data)['fields']
            except (BiosError, KeyError, ValueError):
                self.schema = []
        sizes, found = {'u8': 1, 'u16': 2, 'u32': 4, 'bits': 4}, {}
        for field in self.schema:
            size = field.get('bits', 0) // 8 if field['kind'] == 'bits' and field.get('bits', 0) >= 8 else sizes.get(field['kind'], 0)
            if size and field['kind'] != 'bits' and start + 4 <= field['offset'] <= end - size:
                found.setdefault(field['offset'], (size, field))
        last = 0
        for at, (size, field) in sorted(found.items()):
            if at >= last and not any(other in self.fields for other in range(at, at + size)):
                name = re.sub(r'\W+', '_', f'{field["name"]}').strip('_').lower() or 'value'
                self.fields[at] = dict(offset=at, size=size, name=name, value=int.from_bytes(self.data[at:at + size], 'little'),
                                       text=str(field.get('function', '')))
                last = at + size

    def field(self, at: int, item: dict) -> str:
        if item.get('symbol'):
            return f'u{8 * item["size"]} {item["name"]} = {item["symbol"]};'
        return super().field(at, item)

    # ---- The whole image ----

    def lines(self) -> Iterator[str]:
        data = self.data
        yield '// Source of an ATOMBIOS image. Names after & are addresses. Text after // has no effect.'
        yield f'size {len(data):#x};'
        yield f'unchanged {hashlib.sha256(data).hexdigest()};  // Without a change, the integrity data stays as it is.'
        if key := stored_key(data):
            yield f'integrity_key {key.hex()};'
        for start in self.starts:
            end, kind, name = self.items[start]
            yield ''
            yield f'{kind} {name} @ 0x{start:04x} {{'
            if kind == 'free':
                yield f'  fill unused = 0x{data[start]:02x} * {end - start:#x};'
            else:
                yield from {'code': self.code_lines, 'command': self.command_lines}.get(kind, self.data_lines)(start, end)
            yield '}'
        yield from self._rest(len(self.native.data))

    def _rest(self, at: int) -> Iterator[str]:
        """Write what follows the BIOS in the file, such as the image for UEFI and the firmware of the card."""
        if at == len(self.data):
            return
        yield ''
        yield f'data after_the_bios @ {at:#06x} {{'
        for run in re.finditer(rb'(?:\xff{64})+|(?:\0{64})+|(?s:.{1,90}?)(?=\xff{64}|\0{64}|$)|(?s:.{90})', self.data[at:]):
            block = run[0]
            if len(set(block)) == 1 and len(block) >= 64:
                yield f'  fill unused = {block[0]:#04x} * {len(block):#x};'
            else:
                yield f'  base64 data = "{base64.b64encode(block).decode()}";'
        yield '}'


def _own_data(instructions: list[dict], data: list[tuple[int, int]]) -> dict[int, int]:
    """Find the numbers with which a table refers to its own data: the position of each, and the place that it means.

    All known tables select themselves as the data block first, and then add such a number to the address of the block.
    """
    code, seen, found = {i['offset']: i for i in instructions}, set(), {}
    todo = [other for i in instructions if i['name'] == 'SET_DATA_BLOCK' and i['operands'][0]['value'] == THIS for other in i['successors']]
    while todo:
        instruction = code.get(at := todo.pop())
        if at in seen or not instruction or instruction['name'] == 'SET_DATA_BLOCK':
            continue
        seen.add(at)
        operands = instruction['operands']
        if instruction['name'] == 'ADD' and (operands[0]['space'], operands[0]['value'], operands[1]['space']) == ('WS', DATA_POINTER, 'IMM'):
            if any(start <= operands[1]['value'] < end for start, end in data):
                found[operands[1]['encoded_offset']] = operands[1]['value']
        else:
            todo += instruction['successors']
    return found


def write(data: bytes | bytearray) -> str:
    """Return the source code of an image."""
    text = '\n'.join(_Writer(bytes(data)).lines()) + '\n'
    try:
        same = compile_source(text)[0] == data
    except BiosError:
        same = False
    if not same:
        raise BiosError('The source of this image would not compile to the same bytes. The image is damaged or has unusual code')
    return text


# ---- Reading source code ----

def _option(name: str, value: str) -> None:
    """Check a line before the parts."""
    if name == 'size':
        if not 512 <= int(value, 0) <= LARGEST:
            raise BiosError(f'{value} is not a valid size')
    elif name == 'integrity_key':
        if len(bytes.fromhex(value)) != 8:
            raise BiosError('integrity_key needs 8 bytes')
    elif name != 'unchanged':
        raise BiosError(f'unknown option {name}')


def _commands(item: Item, statement: str, hint: bytes, line: int, options: dict[str, str]) -> list[Part]:
    if re.match(r'(u8|u16|u32|bytes|text|fill) ', statement):
        return [_data_part(statement, line)]
    return bytecode.compile_statement(statement, item.name, hint, line, item.parts)


def _check(item: Item, options: dict[str, str]) -> None:
    """Check the start of a command table. The compiler checks the instructions when it knows their places."""
    fields = [re.match(r'(u\d+) \w+ = ', part.text) for part in item.parts[:5]]
    if [match and match[1] for match in fields] != ['u16', 'u8', 'u8', 'u8', 'u8']:
        raise _fail(item.line, f'{item.name} has to start with its size, format, revision, workspace and parameters')
    space = item.parts[3].value
    for part in item.parts[5:]:
        if used := [int(index, 0) for index in re.findall(r'\bWS\[(\w+)\]', part.text) if int(index, 0) < 0x40]:
            if isinstance(space, int) and 4 * max(used) + 4 > space:
                raise _fail(part.line, f'the table has a workspace of only {space} bytes, and WS[{max(used):#04x}] needs {4 * max(used) + 4}')


class Syntax(combios.Syntax):
    kinds = 'command'
    option = staticmethod(_option)
    commands = staticmethod(_commands)
    check = staticmethod(_check)


# ---- Compiling ----

class _Compiler(combios._Compiler):
    syntax = Syntax
    align = 2
    reused = 'command', 'table'

    def address(self, symbol: Symbol | int, at: int = 0) -> int:
        if isinstance(symbol, int) or not symbol.base.startswith('#'):
            return super().address(symbol, at)
        directory = next((item for item in self.items if item.name == symbol.base[1:]), None)
        if directory:  # The number of a table is its place in the directory.
            for part, offset in zip(directory.parts, self.offsets[directory.name]):
                if isinstance(part.value, Symbol) and part.value.name == symbol.name and offset >= 4:
                    return (offset - 4) // 2
        raise BiosError(f'{symbol.name} is not in {symbol.base[1:]}')

    def layout(self) -> list[Item]:
        for item in [item for item in self.items if item.kind == 'data' and self.measure(item) > self.slots.get(item.name, 0x10000)]:
            self.join(item)
        return super().layout()

    def join(self, item: Item) -> None:
        """Make one part of the data around a part. A table of the code can go on in the next parts, so they have to move together."""
        run: list[Item] = []
        for other in sorted((other for other in self.items if other.address is not None), key=lambda other: other.address):
            if other.kind != 'data':
                if item in run:
                    break
                run = []
            elif run or other.name in self.used:
                run.append(other)
        if item not in run:
            return
        first = run[0]
        for other in run:
            if (space := self.slots[other.name] - self.measure(other)) > 0:
                other.parts.append(Part('', other.line, data=bytes(space)))
            if other is not first:
                self.names |= {name: (first, index + len(first.parts)) for name, (owner, index) in self.names.items() if owner is other}
                first.parts += other.parts
                self.slots[first.name] += self.slots.pop(other.name)
                self.items.remove(other)

    def finish(self, result: bytes) -> bytes:
        self.check_commands(result)
        if key := self.options.get('integrity_key'):
            return normalize(result, key=bytes.fromhex(key))
        rom, image = _Rom(result), bytearray(result)
        if rom.secure():
            self.notes.append('The compiler does not know how to update the digest in crc_block, so it no longer matches the image')
        image[0x21], image[rom.crc:rom.crc + 4], size = 0, bytes(4), rom.size
        image[rom.crc:rom.crc + 4] = _rotate_checksum(image[:size]).to_bytes(4, 'little')
        image[0x21] = -sum(image[:size]) & 255
        return bytes(image)

    def check_commands(self, result: bytes) -> None:
        """Decode the command tables again, and check that each path through them ends."""
        for item in self.items:
            if item.kind != 'command' or any(part.text.startswith('bytes unknown') for part in item.parts):
                continue
            start, offsets = self.placed[item.name], self.offsets[item.name]
            raw = result[start:start + offsets[-1]]
            try:
                errors = disassemble_table(raw)['errors']
            except BiosError as error:
                raise _fail(item.line, f'{item.name}: {error}') from None
            if errors:
                at = errors[0]['offset']
                line = next((part.line for part, offset in zip(item.parts, offsets) if offset + part.size > at), item.parts[-1].line)
                raise _fail(line, f'{item.name}: {errors[0]["reason"]}')


def compile_source(text: str) -> tuple[bytes, list[str]]:
    """Compile a source. Return the image, and notes about parts with a new address."""
    compiler = _Compiler(text)
    return compiler.compile(), compiler.notes
