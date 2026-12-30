"""Write a COMBIOS image as source code, and compile that code back to an image.

An unchanged source gives the same bytes. In a changed one, whatever no longer fits its place moves to free space, and
the names that refer to it get the new address. docs/combios.md describes the language.
"""
from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
import hashlib
import json
import re

from . import x86
from ..binary import BiosError
from ..rabit_integrity import normalize, stored_key
from .decompile import FAMILY_NAMES, MC_NAMES, MMIO_NAMES, PLL_NAMES, decompile, register_name
from .lift import ASSIGN, CONDITIONAL, FLAGS, SIGNED, TYPES, UNSIGNED, Lifter
from .native import Native
from .power import _Reader, _register_script
from .scripts import Instruction, Script, decode_script, mmio_delay_size
from .x86 import Code, Memory

FREE = 256  # Shorter runs of padding can be spare entries of a table.
SIZES = {'u8': 1, 'u16': 2, 'u24': 3, 'u32': 4}
WIDTHS = {name: size for size, name in TYPES.items()}
BINARY = {'mov': '=', **ASSIGN, 'sar': '>>>='}
BINARY_NAMES = {sign: name for name, sign in BINARY.items()}
UNARY = {'inc': '{}++', 'dec': '{}--', 'neg': '{0} = -{0}', 'not': '{0} = ~{0}'}
SHORT = ('loop', 'loope', 'loopne', 'jcxz')  # These have no long form.
FLAG_NAMES = {text: kind for kind, text in FLAGS.items()}


@dataclass(frozen=True)
class Symbol:
    """The address of something in the source, plus a distance."""
    name: str
    offset: int = 0

    def __str__(self) -> str:
        return f'&{self.name}' + (f'{"-" if self.offset < 0 else "+"}{abs(self.offset):#x}' if self.offset else '')


# ---- Writing source code ----

def _number(value: int | Symbol) -> str:
    return str(value) if isinstance(value, Symbol) or 0 <= value < 10 else f'{value:#x}'


def _operand(value: str | int | Symbol | Memory) -> str:
    if not isinstance(value, Memory):
        return value if isinstance(value, str) else _number(value)
    offset = value.offset
    if value.base:
        distance = '' if offset == 0 else f'+{offset}' if isinstance(offset, Symbol) else f'{"-" if offset < 0 else "+"}{abs(offset):#x}'
    else:
        distance = _number(offset)
    return f'{TYPES[value.size]} {value.segment}:[{value.base}{distance}]'


def _statement(code: Code, target: str = '', compared: Code | None = None) -> str:
    """Write one instruction, or a comparison and the branch after it. Each text stands for one instruction only."""
    name, values = code.name, [_operand(value) for value in code.operands]
    if name in CONDITIONAL:
        kind = name[1:]
        if compared is None:
            condition = FLAGS[kind]
        else:
            left, right = map(_operand, compared.operands)
            if compared.name == 'cmp':
                condition = f'{left} {UNSIGNED[kind]} {right}' if kind in UNSIGNED else \
                    f'signed({left}) {SIGNED[kind]} signed({right})'
            elif compared.name == 'test':
                condition = f'{left} & {right}' if kind == 'ne' else f'!({left} & {right})'
            else:
                condition = left if kind == 'ne' else f'!{left}'
        return f'if ({condition}) goto {target};'
    if name == 'loop':
        return f'if (--cx) goto {target};'
    if name in ('jmp', 'call') and target:
        return f'goto {target};' if name == 'jmp' else f'{target}();'
    if name == 'ret' and not values:
        return 'return;'
    if name in BINARY and len(values) == 2:
        return f'{values[0]} {BINARY[name]} {values[1]};'
    if name in UNARY:
        return UNARY[name].format(values[0]) + ';'
    return f'{code.repeat + "_" if code.repeat else ""}{name}({", ".join([*values, *([target] if target else [])])});'


def _merges(code: Code, following: Code | None) -> bool:
    """Check if a comparison and a branch have a common statement."""
    kind = following.name[1:] if following is not None and following.name in CONDITIONAL else ''
    return bool(kind) and (code.name == 'cmp' and (kind in UNSIGNED or kind in SIGNED) or kind in ('e', 'ne') and (
        code.name == 'test' or code.name == 'or' and isinstance(code.operands[0], str) and code.operands[0] == code.operands[1]))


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


class _Writer:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.result = result = decompile(data)
        self.native = native = Native(data)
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
        self.words = {word for table in native.jump_tables.values() for word in table.values()} | native.pointers
        self.code = {}
        for region in result['coverage']:
            if region['kind'] in ('code', 'unused_code'):
                at = region['offset']
                while at < region['end']:
                    code = native.code.get(at) or x86.decode(native.data, at) if region['kind'] == 'unused_code' else native.code.get(at)
                    if code is None or code.end > region['end']:
                        at += 1
                        continue
                    self.code[at] = code
                    at = code.end
        self.items = self._items()
        self.starts = sorted(self.items)
        self.labels = {code.target for code in self.code.values() if code.target in self.code}
        self.labels |= {native.word(word) for word in self.words}
        self.labels -= self.items.keys()

    def _items(self) -> dict[int, tuple[int, str, str]]:
        """Return the end, the kind and the name of each part of the image, by its start."""
        items, used = {}, set()

        def add(start: int, end: int, kind: str, name: str) -> None:
            name = re.sub(r'\W+', '_', name).strip('_')
            if name in used or not name or name[0].isdigit():
                name = f'{name or kind}_{start:04x}' if name[:1] and not name[:1].isdigit() else f'{kind}_{name or format(start, "04x")}'
            if name in used:
                name += f'_{start:04x}'
            used.add(name)
            items[start] = end, kind, name

        for region in self.result['coverage']:
            at, end, kind = region['offset'], region['end'], region['kind']
            if kind in ('code', 'unused_code'):
                starts = [at, *(start for start in sorted(self.native.routines) if at < start < end and start in self.code)]
                for start, stop in zip(starts, [*starts[1:], end]):
                    add(start, stop, 'code', self.lifter.names.get(start, f'{"unused" if kind == "unused_code" else "code"}_{start:04x}'))
            elif kind == 'script':
                while at < end:
                    script = next((self.scripts[at, name] for name in ('mmio', 'pll', 'ram', 'mc') if (at, name) in self.scripts), None)
                    stop = script['end'] if script and script['terminated'] and script['end'] <= end else end
                    if stop != end or script and script['end'] == end:
                        add(at, stop, 'script ' + _decode(self.data, at, stop, script['kind'], script['name']).kind, script['name'])
                    else:
                        add(at, stop, 'data', region['name'] + '_end')
                    at = stop
            else:
                block = self.data[at:end]
                for match in re.finditer(rb'(.)\1*', block, re.DOTALL) if kind == 'padding' else ():
                    if len(match[0]) >= FREE and at + match.start() < len(self.native.data):
                        if match.start() + region['offset'] > at:
                            add(at, region['offset'] + match.start(), 'data', 'padding')
                        add(region['offset'] + match.start(), region['offset'] + match.end(), 'free', 'free')
                        at = region['offset'] + match.end()
                if at < end:
                    add(at, end, 'table' if kind == 'table' else 'data', region['name'] or kind)
        return items

    def symbol(self, address: int, limit: int = 0x10000) -> int | Symbol:
        """Name an address, or return it if nothing starts there or at most `limit` bytes before."""
        if address in self.labels:
            return Symbol(f'L_{address:04x}')
        start = self.starts[bisect_right(self.starts, address) - 1]
        end, kind, name = self.items[start]
        if kind == 'free' or address - start > (0 if kind == 'code' else limit) or address >= len(self.native.data):
            return address
        return Symbol(name, address - start)

    def target(self, address: int) -> str:
        found = self.symbol(address, 0) if address in self.code else address
        return found.name if isinstance(found, Symbol) else f'{found:#x}'

    def named(self, code: Code) -> Code:
        """Replace the numbers of an instruction that are addresses in the image."""
        operands = []
        for value in code.operands:
            if isinstance(value, Memory):
                offset = value.offset & 0xffff
                near = value.segment == 'cs' and (0x80 <= offset < 0xff80 if value.base else offset >= 0x50)
                if near or code.name == 'lea' and not value.base and offset >= 0x50:
                    found = self.symbol(offset)
                    value = replace(value, offset=found) if isinstance(found, Symbol) else value
            elif isinstance(value, int) and code.width == 2 and value >= 0x80 and value in self.native.references \
                    and code.offset in self.native.references[value]:
                value = self.symbol(value, 8)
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
            usual = x86.assemble(_instruction(code.name, *code.operands, repeat=code.repeat))[0]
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
            if _merges(code, following):
                compared, code = self.named(code), following
            text, branch = self.texts.get(code.offset, ''), code.target is not None
            if branch:
                near = code.name != 'call' and code.size > 2 and -128 <= code.target - code.offset - 2 < 128
                if compared:
                    self.hint(code)  # It checks the branch.
                statement = _statement(code, self.target(code.target), compared)
                statement = statement.replace('goto ', 'goto near ') if near else statement
            else:
                statement = _statement(self.named(code))
            if not (code.name in ('in', 'out', 'int') or code.name == 'call' and text != statement or 'bios_data' in text):
                text = ''
            yield '  ' + _comment(statement + hint, text)
            at = code.end

    def script_lines(self, start: int, kind: str) -> Iterator[str]:
        lifted = self.scripts[start, kind.removesuffix('_records')]
        script = _decode(self.data, start, lifted['end'], lifted['kind'], lifted['name'])
        for i, item in zip(script.instructions, lifted['statements'], strict=True):
            statement = _script_statement(i, self.lifter.family)
            raw = self.data[i.offset:i.offset + i.size]
            if _compile_script(statement, kind, self.lifter.family, i.size if kind == 'mmio' and i.opcode & 0x8000 else 4) != raw:
                statement += f' {{{raw.hex()}}}'
            text = '' if i.operation == 'mask' and i.space == 'pll' else item['text']
            yield '  ' + _comment(statement, text)

    def data_lines(self, start: int, end: int) -> Iterator[str]:
        at, data = start, self.data
        while at < end:
            item = self.fields.get(at)
            if at in self.words and at + 2 <= end:
                yield f'  u16 entry = {self.symbol(self.native.word(at), 0)};'
                at += 2
            elif item and at + item['size'] <= end:
                yield '  ' + self.field(at, item)
                at += item['size']
            else:
                stop = min((other for other in range(at + 1, min(at + 16, end)) if other in self.fields or other in self.words),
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


def data_text(data: bytes) -> str:
    return data.hex(' ')


def write(data: bytes | bytearray) -> str:
    """Return the source code of an image."""
    return '\n'.join(_Writer(bytes(data)).lines()) + '\n'


# ---- Reading source code ----

@dataclass
class Part:
    """An instruction, a script command or some data. `text` is for messages."""
    text: str
    line: int
    code: Code | None = None  # Its operands and its target can be symbols.
    target: Symbol | int | None = None
    hint: bytes = b''  # The encoding, if it is not the usual one.
    near: bool = False  # The source asks for a 16-bit distance.
    far: bool = False  # The target is too far away for 8 bits.
    data: bytes = b''
    value: Symbol | int | None = None  # Replaces the data.
    label: str = ''

    @property
    def size(self) -> int:
        if self.target is not None:
            return 3 if self.code.name == 'call' or (self.near or self.far) and self.code.name == 'jmp' else 4 if self.near or self.far else 2
        return len(self.hint) or len(self.data) if self.code is None or self.hint else len(_encodings(self.code)[0])


@dataclass
class Item:
    kind: str
    name: str
    line: int
    address: int | None = None
    parts: list[Part] = field(default_factory=list)


def _fail(line: int, message: str) -> BiosError:
    return BiosError(f'line {line}: {message}')


def _value(text: str) -> int | Symbol:
    text = text.strip()
    if match := re.fullmatch(r'&(\w+)(?:([+-])(\w+))?', text):
        distance = int(match[3], 0) if match[3] else 0
        return Symbol(match[1], -distance if match[2] == '-' else distance)
    try:
        return int(text, 0)
    except ValueError:
        raise BiosError(f'expected a number or an address, not {text!r}') from None


REGISTERS = frozenset((*x86.REG8, *x86.REG16, *x86.REG32, *x86.SEGMENTS, *(f'cr{index}' for index in range(8))))


def _read_operand(text: str) -> str | int | Symbol | Memory:
    text = text.strip()
    if text in REGISTERS:
        return text
    match = re.fullmatch(r'(u8|u16|u32|u64) (es|cs|ss|ds|fs|gs):\[(.*)\]', text)
    if not match:
        return _value(text)
    base, offset = [], 0
    for sign, term in re.findall(r'([+-]?)\s*(&\w+(?:[+-]0x[0-9a-f]+|[+-]\d+)?|[\w*]+)', match[3]):
        if term[0] != '&' and not term[0].isdigit():
            base.append(term)
            continue
        value = _value(term)
        if isinstance(value, Symbol):
            offset = value
        elif not isinstance(offset, Symbol):
            offset += -value if sign == '-' else value
    return Memory(match[2], '+'.join(base), offset, WIDTHS[match[1]])


def _instruction(name: str, *operands: str | int | Symbol | Memory, repeat: str = '') -> Code:
    """Find the operand size with which an instruction exists."""
    for width in (2, 1, 4):
        code = Code(0, 0, name, operands, None, width, repeat)
        if _encodings(code):
            return code
    raise BiosError(f'no such instruction: {name} {", ".join(map(_operand, operands))}')


def _encodings(code: Code) -> tuple[bytes, ...]:
    """Encode an instruction with a stand-in for each address. The real one has the same size."""
    return x86.assemble(replace(code, operands=tuple(_resolve(value, lambda symbol: 0x1000) for value in code.operands)))


def _branch(name: str) -> Code:
    return Code(0, 0, name)


def _condition(text: str) -> list[Code]:
    """Return the instructions of a condition. The last one is the branch."""
    if text in FLAG_NAMES:
        return [_branch('j' + FLAG_NAMES[text])]
    if text == '--cx':
        return [_branch('loop')]
    if match := re.fullmatch(r'signed\((.+?)\) (<=|>=|<|>) signed\((.+)\)', text):
        kind = next(kind for kind, sign in SIGNED.items() if sign == match[2])
        return [_instruction('cmp', _read_operand(match[1]), _read_operand(match[3])), _branch('j' + kind)]
    if match := re.fullmatch(r'(.+?) (==|!=|<=|>=|<|>) (.+)', text):
        kind = next(kind for kind, sign in UNSIGNED.items() if sign == match[2])
        return [_instruction('cmp', _read_operand(match[1]), _read_operand(match[3])), _branch('j' + kind)]
    if match := re.fullmatch(r'(!\()?(.+?) & (.+?)(?(1)\))', text):
        return [_instruction('test', _read_operand(match[2]), _read_operand(match[3])), _branch('je' if match[1] else 'jne')]
    value = text.removeprefix('!')
    if value in REGISTERS:
        return [_instruction('or', value, value), _branch('je' if text != value else 'jne')]
    raise BiosError(f'unknown condition {text!r}')


def _target(text: str) -> Symbol | int:
    return int(text, 0) if text[0].isdigit() else Symbol(text)


def _code_parts(text: str, hint: bytes, line: int) -> list[Part]:
    """Read one statement."""
    def part(code: Code, target: str = '', near: str | None = None) -> Part:
        return Part(text, line, code, _target(target) if target else None, near=bool(near))

    if match := re.fullmatch(r'if \((.+)\) goto (near )?(\w+)', text):
        *codes, branch = _condition(match[1])
        parts = [*map(part, codes), part(branch, match[3], match[2])]
    elif match := re.fullmatch(r'goto (near )?(\w+)', text):
        parts = [part(_branch('jmp'), match[2], match[1])]
    elif text == 'return':
        parts = [part(_instruction('ret'))]
    elif match := re.fullmatch(r'raw\(([0-9a-f ]+)\)', text):
        return [Part(text, line, data=bytes.fromhex(match[1]))]
    elif match := re.fullmatch(r'(.+)(\+\+|--)', text):
        parts = [part(_instruction('inc' if match[2] == '++' else 'dec', _read_operand(match[1])))]
    elif match := re.fullmatch(r'(.+?) ([-+&|^]|<<|>>>?)?= (.+)', text):
        left, right = _read_operand(match[1]), match[3]
        if not match[2] and right[0] in '-~' and right[1:] == match[1]:
            parts = [part(_instruction('neg' if right[0] == '-' else 'not', left))]
        else:
            parts = [part(_instruction(BINARY_NAMES[(match[2] or '') + '='], left, _read_operand(right)))]
    elif match := re.fullmatch(r'(?:(repn?e?)_)?(\w+)\((.*)\)', text):
        name, values = match[2], [value for value in match[3].split(',') if value.strip()]
        if name in SHORT[1:]:
            parts = [part(_branch(name), values[0].strip())]
        elif name in INSTRUCTIONS:
            parts = [part(_instruction(name, *map(_read_operand, values), repeat=match[1] or ''))]
        elif not values:
            parts = [part(_branch('call'), text[:-2])]
        else:
            raise BiosError(f'{name} is not an instruction, and routines take no arguments: they use the registers')
    else:
        raise BiosError(f'unknown statement {text!r}')
    if hint:
        known = x86.decode(hint, 0)
        if known is None or known.end != len(hint) or parts[0].target or not _similar(known, parts[0].code):
            raise BiosError(f'the bytes {{{hint.hex()}}} do not match the statement. Remove them after an edit')
        parts[0].hint = hint
    return parts


INSTRUCTIONS = frozenset(shape[0] for shape in x86._forms())


def _similar(known: Code, code: Code) -> bool:
    """Compare instructions. An address in the source can stand for any number."""
    if (known.name, known.repeat, len(known.operands)) != (code.name, code.repeat, len(code.operands)):
        return False
    for one, two in zip(known.operands, code.operands):
        if isinstance(two, Memory) and isinstance(two.offset, Symbol) and isinstance(one, Memory):
            one = replace(one, offset=two.offset)
        if one != two and not (isinstance(two, Symbol) and isinstance(one, int)):
            return False
    return True


def _compile_script(text: str, kind: str, family: str, delay_size: int) -> bytes:
    """Compile one command of a script."""
    text = text.rstrip(';')
    if text == 'return':
        return {'mmio': b'\0\0', 'pll': b'\0', 'mmio_records': b'\xff\xff'}.get(kind, b'\xff')
    if match := re.fullmatch(r'(delay|command|reset_memory)\((\w+)(?:, (\w+))?\)|wait_memory\(\)', text):
        name, first, second = match[1], int(match[2] or '0', 0), int(match[3] or '0', 0)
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
        if kind == f'{space}_records' and not byte and same in (None, target) and not address & (space == 'mmio') * 3:
            index = (address // 4).to_bytes(2, 'little') if space == 'mmio' else bytes([address])
            return index + mask.to_bytes(4, 'little') + number.to_bytes(4, 'little')
        if kind == ('pll' if space == 'pll' else 'mmio') and address < limit and bool(byte) == (space == 'pll' and bool(keep)) \
                and same in (None, target):
            if space == 'pll':
                return bytes([0x40 | address, int(byte), mask, number]) if keep else bytes([address]) + number.to_bytes(4, 'little')
            opcode = address | (0x2000 if space == 'io' else 0) | (0x4000 if keep else 0)
            return opcode.to_bytes(2, 'little') + (mask.to_bytes(4, 'little') if keep else b'') + number.to_bytes(4, 'little')
    raise BiosError(f'unknown command of a {kind} script: {text!r}')


def _data_part(text: str, line: int) -> Part:
    match = re.fullmatch(r'(u8|u16|u24|u32|bytes|text|fill) [^=]+? = (.+)', text, re.DOTALL)
    if not match:
        raise BiosError(f'unknown data {text!r}')
    kind, value = match.groups()
    if kind in SIZES:
        return Part(text, line, value=_value(value), data=bytes(SIZES[kind]))
    if kind == 'fill':
        byte, _, count = value.partition('*')
        return Part(text, line, data=bytes([int(byte, 0)]) * int(count, 0))
    return Part(text, line, data=json.loads(value).encode('latin-1') if kind == 'text' else bytes.fromhex(value))


LINE = re.compile(r'\s*((?:"(?:\\.|[^"\\])*"|[^"/]|/(?!/))*?)\s*(?://.*)?')


def parse(text: str) -> tuple[dict[str, str], list[Item]]:
    """Return the options and the parts of a source."""
    options, items, current, label = {}, [], None, ''
    for line, content in enumerate(text.splitlines(), 1):
        match = LINE.fullmatch(content)
        if not match:
            raise _fail(line, 'text without an end')
        content = match[1]
        try:
            if not content:
                continue
            if current is None:
                if match := re.fullmatch(r'(code|table|data|free|script \w+) (\w+)(?: @ (\w+))? \{', content):
                    if match[2] in INSTRUCTIONS:
                        raise BiosError(f'{match[2]} is the name of an instruction')
                    current = Item(match[1], match[2], line, int(match[3], 0) if match[3] else None)
                    items.append(current)
                elif match := re.fullmatch(r'(\w+) (\w+);', content):
                    options[match[1]] = match[2]
                else:
                    raise BiosError(f'expected the start of a part, not {content!r}')
                continue
            if content == '}':
                if label:
                    raise BiosError(f'nothing follows the label {label}')
                current = None
                continue
            if match := re.fullmatch(r'(\w+):', content):
                if label:
                    current.parts.append(Part('', line, label=label))
                label = match[1]
                continue
            match = re.fullmatch(r'(.*?);?(?: \{([0-9a-f]+)\})?;?', content, re.DOTALL)
            if ';' not in content[-1:] and not match[2]:
                raise BiosError('missing semicolon')
            statement, hint = match[1], bytes.fromhex(match[2] or '')
            if current.kind == 'code':
                parts = _code_parts(statement, hint, line)
            elif current.kind.startswith('script'):
                raw = hint or _compile_script(statement, current.kind[7:], options.get('chip', ''), int(options.get('delay_size', 4)))
                if hint:
                    _check_command(statement, hint, current.kind[7:], options)
                parts = [Part(statement, line, data=raw)]
            else:
                parts = [_data_part(statement, line)]
            parts[0].label, label = label, ''
            current.parts += parts
        except (BiosError, ValueError, OverflowError) as error:
            raise _fail(line, str(error)) from None
    if current:
        raise _fail(current.line, f'{current.name} has no end')
    return options, items


def _check_command(statement: str, hint: bytes, kind: str, options: dict[str, str]) -> None:
    script = decode_script(hint, 0, kind, delay_size=int(options.get('delay_size', 4)))
    if not script.instructions or _script_statement(script.instructions[0], options.get('chip', '')).rstrip(';') != statement:
        raise BiosError(f'the bytes {{{hint.hex()}}} do not match the statement. Remove them after an edit')


# ---- Compiling ----

def _resolve(value: str | int | Symbol | Memory, address: Callable[[Symbol], int]) -> str | int | Memory:
    if isinstance(value, Symbol):
        return address(value)
    if isinstance(value, Memory) and isinstance(value.offset, Symbol):
        offset = address(value.offset)
        return replace(value, offset=(offset + 0x8000 & 0xffff) - 0x8000 if value.base else offset)
    return value


class _Compiler:
    def __init__(self, text: str) -> None:
        self.options, self.items = parse(text)
        self.size = int(self.options.get('size', '0'), 0)
        self.notes: list[str] = []
        self.names: dict[str, tuple[Item, int]] = {}
        for item in self.items:
            if item.address is not None and not 0 <= item.address < self.size:
                raise _fail(item.line, f'{item.name} is outside the image')
            for name, index, line in ((item.name, 0, item.line), *((part.label, index, part.line)
                                                                 for index, part in enumerate(item.parts) if part.label)):
                if name in self.names:
                    raise _fail(line, f'the name {name} is used twice')
                self.names[name] = item, index
        fixed = sorted((item for item in self.items if item.address is not None), key=lambda item: item.address)
        ends = [item.address for item in fixed[1:]] + [self.size]
        self.slots = {item.name: end - item.address for item, end in zip(fixed, ends)}
        for item in self.items:
            if item.address is not None and self.slots[item.name] <= 0:
                raise _fail(item.line, f'two parts start at {item.address:#x}')
        self.placed: dict[str, int] = {}
        self.offsets: dict[str, list[int]] = {}

    def address(self, symbol: Symbol | int) -> int:
        if isinstance(symbol, int):
            return symbol
        if symbol.name not in self.names:
            raise BiosError(f'nothing has the name {symbol.name}')
        item, index = self.names[symbol.name]
        return self.placed[item.name] + self.offsets[item.name][index] + symbol.offset

    def encode(self, part: Part, at: int) -> bytes:
        """Compile a part at an address."""
        if part.value is not None:
            value, size = self.address(part.value), len(part.data)
            if not -1 << 8 * size - 1 <= value < 1 << 8 * size:
                raise BiosError(f'{value:#x} does not fit into {size * 8} bits')
            return (value & (1 << 8 * size) - 1).to_bytes(size, 'little')
        if part.code is None:
            return part.data
        code = replace(part.code, operands=tuple(_resolve(value, self.address) for value in part.code.operands))
        if part.target is not None:
            found = x86.assemble(replace(code, target=self.address(part.target) - at & 0xffff))
            found = [raw for raw in found if len(raw) == part.size]
        else:
            if part.hint and x86.decode(part.hint, 0) == replace(code, size=len(part.hint), width=x86.decode(part.hint, 0).width):
                return part.hint
            found = x86.assemble(code)
        if not found:
            raise BiosError('the target is too far away' if part.target is not None else f'cannot encode {part.text!r}')
        return found[0]

    def measure(self, item: Item) -> int:
        """Find the offset of each part, and return the size of all."""
        offsets = [0]
        for part in item.parts:
            offsets.append(offsets[-1] + part.size)
        self.offsets[item.name] = offsets
        return offsets[-1]

    def place(self, moved: list[Item]) -> None:
        """Give each part of the image an address."""
        free = [[item.address, item.address + self.slots[item.name]] for item in self.items if item.kind == 'free']
        self.placed = {item.name: item.address for item in self.items if item.address is not None and item not in moved}
        for item in self.items:
            size = self.measure(item)
            if item.name in self.placed:
                continue
            gap = next((gap for gap in free if gap[1] - gap[0] >= size), None)
            if gap is None:
                left = max((end - start for start, end in free), default=0)
                raise _fail(item.line, f'{item.name} needs {size} bytes, and the largest free space has {left}')
            self.placed[item.name] = gap[0]
            gap[0] += size

    def layout(self) -> list[Item]:
        """Place everything, and return the parts that no longer fit their old place."""
        moved = []
        while True:
            for attempt in range(1000):
                self.place(moved)
                if not self.extend(shrink=attempt < 20):  # Later attempts only extend, so that they come to an end.
                    break
            large = [item for item in self.items if item.name in self.slots and item not in moved
                     and self.offsets[item.name][-1] > self.slots[item.name]]
            if not large:
                return moved
            for item in large:
                self._move(item)
            moved += large

    def _move(self, item: Item) -> None:
        if item.kind != 'code':
            return
        if self.slots[item.name] < 3:
            raise _fail(item.line, f'{item.name} has no space for a jump to its new place')
        if _falls_through(item):  # The next routine stays where it is.
            end = item.address + self.slots[item.name]
            item.parts.append(Part('', item.line, _branch('jmp'), end, near=True))

    def extend(self, shrink: bool) -> bool:
        """Choose the short or the long form of each branch. Return True if any changes."""
        changed = False
        for item in self.items:
            for part, offset in zip(item.parts, self.offsets[item.name]):
                if part.target is None or part.near or part.code.name == 'call':
                    continue
                try:
                    distance = self.address(part.target) - self.placed[item.name] - offset - 2
                except BiosError as error:
                    raise _fail(part.line, str(error)) from None
                far = not -128 <= distance < 128 and part.code.name not in SHORT
                if far != part.far and (far or shrink):
                    part.far, changed = far, True
        return changed

    def compile(self) -> bytes:
        for item in self.items:
            if item.address is None and item.kind == 'code' and _falls_through(item):
                raise _fail(item.line, f'{item.name} has to end with a return or a goto')
        moved = self.layout()
        result = bytearray(self.size)
        for item in self.items:  # New parts go over the free space, and jumps over the old places.
            if item.address is not None:
                filler = b'\x90' if item.kind == 'code' else b'\0'
                result[item.address:item.address + self.slots[item.name]] = filler * self.slots[item.name]
                if item.kind == 'free':
                    self.emit(item, result)
        for item in self.items:
            if item.kind != 'free':
                self.emit(item, result)
        for item in moved:
            if item.kind == 'code':
                jump = Part('', item.line, _branch('jmp'), self.placed[item.name], near=True)
                result[item.address:item.address + 3] = self.encode(jump, item.address)
            self.notes += self.describe(item)
        self.notes += [f'{item.name} is new, at {self.placed[item.name]:#06x} ({self.offsets[item.name][-1]} bytes)'
                       for item in self.items if item.address is None]
        if hashlib.sha256(result).hexdigest() == self.options.get('unchanged'):
            return bytes(result)
        return normalize(bytes(result), key=bytes.fromhex(self.options.get('integrity_key', '')))

    def emit(self, item: Item, result: bytearray) -> None:
        for part, offset in zip(item.parts, self.offsets[item.name]):
            at = self.placed[item.name] + offset
            try:
                raw = self.encode(part, at)
                if len(raw) != part.size:
                    raise BiosError(f'{part.text!r} has an unexpected size')
            except BiosError as error:
                raise _fail(part.line, str(error)) from None
            result[at:at + len(raw)] = raw

    def describe(self, moved: Item) -> list[str]:
        """List what refers to a part that moved, and the numbers that perhaps should."""
        users, suspects = [], []
        old = range(moved.address, moved.address + self.slots[moved.name])
        for item in self.items:
            for part in item.parts:
                values = [part.value, part.target]
                if part.code is not None:
                    values += [value.offset if isinstance(value, Memory) else value for value in part.code.operands]
                    if any(_refers(part.code, value, old) for value in part.code.operands):
                        suspects.append(f'line {part.line}: {part.text}')
                if item is not moved and any(isinstance(value, Symbol) and self.names[value.name][0] is moved for value in values):
                    users.append(item.name)
        notes = [f'{moved.name} moved from {moved.address:#06x} to {self.placed[moved.name]:#06x} ({self.offsets[moved.name][-1]} '
                 f'bytes). Updated: {", ".join(dict.fromkeys(users)) or "nothing"}']
        if suspects:
            notes.append(f'These numbers can be addresses in the old place of {moved.name}. Check them:')
            notes += ['  ' + suspect for suspect in suspects]
        return notes


def _falls_through(item: Item) -> bool:
    last = item.parts[-1].code if item.parts else None
    return last is None or last.falls_through


def _refers(code: Code, value: str | int | Symbol | Memory, old: range) -> bool:
    if isinstance(value, Memory):
        return isinstance(value.offset, int) and (not value.base or value.segment == 'cs') and value.offset & 0xffff in old
    return isinstance(value, int) and code.width == 2 and code.name in ('mov', 'add', 'sub', 'cmp', 'push') and value in old


def compile_source(text: str) -> tuple[bytes, list[str]]:
    """Compile a source. Return the image, and notes about parts with a new address."""
    compiler = _Compiler(text)
    return compiler.compile(), compiler.notes
