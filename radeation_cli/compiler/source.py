"""The source language that the compilers of COMBIOS and ATOMBIOS images share: x86 code, data, and where the parts go.

radeation_cli/combios/compiler and radeation_cli/atombios/compiler write the source of an image, and add what only their
images have. In a changed source, whatever no longer fits its place moves to free space, and the names that refer to it
get the new address.
"""
from __future__ import annotations

import base64
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import cached_property
import hashlib
import json
import re

from .. import x86
from ..binary import BiosError
from ..x86 import ASSIGN, CONDITIONAL, FLAGS, SIGNED, TYPES, UNSIGNED, Code, Memory

LARGEST = 0x1000000  # No image is larger, including the firmware behind the BIOS.
SIZES = {'u8': 1, 'u16': 2, 'u24': 3, 'u32': 4}
WIDTHS = {name: size for size, name in TYPES.items()}
BINARY = {'mov': '=', **ASSIGN, 'sar': '>>>='}
BINARY_NAMES = {sign: name for name, sign in BINARY.items()}
UNARY = {'inc': '{}++', 'dec': '{}--', 'neg': '{0} = -{0}', 'not': '{0} = ~{0}'}
SHORT = ('loop', 'loope', 'loopne', 'jcxz')  # These have no long form.
FLAG_NAMES = {text: kind for kind, text in FLAGS.items()}


@dataclass(frozen=True)
class Symbol:
    """The address of something in the source, plus a distance. With a base, it is the distance from there."""
    name: str
    offset: int = 0
    base: str = ''

    def __str__(self) -> str:
        if self.name == f'{self.base}.end':
            return f'sizeof({self.base})'
        return f'&{self.name}' + (f'{"-" if self.offset < 0 else "+"}{abs(self.offset):#x}' if self.offset else '') \
            + (f'-&{self.base}' if self.base else '')


def loaded_size(data: bytes | bytearray) -> int:
    """Return how much of an image the system copies to memory and near code can reach.

    An image has two sizes. Systems can use either, so only the smaller one is safe.
    """
    pci = int.from_bytes(data[0x18:0x1a], 'little')
    size = min(len(data), data[2] * 512, 0x10000)
    return min(size, int.from_bytes(data[pci + 16:pci + 18], 'little') * 512) if data[pci:pci + 4] == b'PCIR' else size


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


def write_instruction(code: Code, target: str = '', compared: Code | None = None) -> str:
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
        return f'if (--{(values or ["cx"])[0]}) goto {target};'
    if name in ('jmp', 'call') and target:
        return f'goto {target};' if name == 'jmp' else f'{target}();'
    if name == 'ret' and not values:
        return 'return;'
    if name in BINARY and len(values) == 2:
        return f'{values[0]} {BINARY[name]} {values[1]};'
    if name in UNARY:
        return UNARY[name].format(values[0]) + ';'
    return f'{code.repeat + "_" if code.repeat else ""}{name}({", ".join([*values, *([target] if target else [])])});'


def merges(code: Code, following: Code | None) -> bool:
    """Check if a comparison and a branch have a common statement."""
    kind = following.name[1:] if following is not None and following.name in CONDITIONAL else ''
    return bool(kind) and (code.name == 'cmp' and (kind in UNSIGNED or kind in SIGNED) or kind in ('e', 'ne') and (
        code.name == 'test' or code.name == 'or' and isinstance(code.operands[0], str) and code.operands[0] == code.operands[1]))


def data_text(data: bytes) -> str:
    return data.hex(' ')


def checked(data: bytes, lines: Iterable[str], compile_source: Callable[[str], tuple[bytes, list[str]]]) -> str:
    """Return the source code of an image, if it compiles to the same bytes."""
    text = '\n'.join(lines) + '\n'
    try:
        same = compile_source(text)[0] == data
    except BiosError:
        same = False
    if not same:
        raise BiosError('The source of this image would not compile to the same bytes. The image is damaged or has unusual code')
    return text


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
    patches: tuple[tuple[int, int, Symbol], ...] = ()  # Position and size of numbers in the data that depend on addresses
    label: str = ''

    @property
    def size(self) -> int:
        if self.target is not None:
            return 3 if self.code.name == 'call' or (self.near or self.far) and self.code.name == 'jmp' else 4 if self.near or self.far else 2 + len(self.code.operands)
        return len(self.hint) or len(self.data) if self.code is None or self.hint else len(_encodings(self.code)[0])

    @property
    def symbols(self) -> list[Symbol]:
        """Return what the part refers to, apart from the target of a branch."""
        operands = [value.offset if isinstance(value, Memory) else value for value in (self.code.operands if self.code else ())]
        return [value for value in (self.value, *operands, *(symbol for *_, symbol in self.patches)) if isinstance(value, Symbol)]


@dataclass
class Item:
    kind: str
    name: str
    line: int
    address: int | None = None
    parts: list[Part] = field(default_factory=list)


def fail(line: int, message: str) -> BiosError:
    return BiosError(f'line {line}: {message}')


def _value(text: str) -> int | Symbol:
    text = text.strip()
    if match := re.fullmatch(r'&(\w+)(?:([+-])(\w+))?(?:-&(\w+))?', text):
        distance = int(match[3], 0) if match[3] else 0
        return Symbol(match[1], -distance if match[2] == '-' else distance, match[4] or '')
    if match := re.fullmatch(r'sizeof\((\w+)\)', text):
        return Symbol(f'{match[1]}.end', 0, match[1])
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
    base, name, offset, terms = [], '', 0, match[3].replace(' ', '')
    if not re.fullmatch(r'[+-]?&?[\w*]+([+-]&?[\w*]+)*', terms):
        raise BiosError(f'unknown address {match[3]!r}')
    for sign, term in re.findall(r'([+-]?)(&?[\w*]+)', terms):
        if term[0].isdigit():
            offset += int(sign + term, 0)
        elif sign == '-' or term[0] == '&' and name:
            raise BiosError(f'an address can only add registers and one name, not {match[3]!r}')
        elif term[0] == '&':
            name = term[1:]
        else:
            base.append(term)
    if not -0x8000 <= offset < 0x10000 and not any(part[0] == 'e' for part in base):
        raise BiosError(f'{offset:#x} does not fit into an address')
    if name:
        offset = Symbol(name, offset)
    return Memory(match[2], '+'.join(base), offset, WIDTHS[match[1]])


def find_instruction(name: str, *operands: str | int | Symbol | Memory, repeat: str = '') -> Code:
    """Find the operand size with which an instruction exists."""
    for width in (2, 1, 4):
        code = Code(0, 0, name, operands, None, width, repeat)
        if _encodings(code):
            return code
    raise BiosError(f'no such instruction: {name} {", ".join(map(_operand, operands))}')


def _encodings(code: Code) -> tuple[bytes, ...]:
    """Encode an instruction with a stand-in for each address. The real one has the same size."""
    return x86.assemble(replace(code, operands=tuple(_resolve(value, lambda symbol: 0x1000) for value in code.operands)))


def _branch(name: str, *operands: str) -> Code:
    return Code(0, 0, name, operands)


def _condition(text: str) -> list[Code]:
    """Return the instructions of a condition. The last one is the branch."""
    if text in FLAG_NAMES:
        return [_branch('j' + FLAG_NAMES[text])]
    if text in ('--cx', '--ecx'):
        return [_branch('loop', *['ecx'] * (text == '--ecx'))]
    if match := re.fullmatch(r'signed\((.+?)\) (<=|>=|<|>) signed\((.+)\)', text):
        kind = next(kind for kind, sign in SIGNED.items() if sign == match[2])
        return [find_instruction('cmp', _read_operand(match[1]), _read_operand(match[3])), _branch('j' + kind)]
    if match := re.fullmatch(r'(.+?) (==|!=|<=|>=|<|>) (.+)', text):
        kind = next(kind for kind, sign in UNSIGNED.items() if sign == match[2])
        return [find_instruction('cmp', _read_operand(match[1]), _read_operand(match[3])), _branch('j' + kind)]
    if match := re.fullmatch(r'(!\()?(.+?) & (.+?)(?(1)\))', text):
        return [find_instruction('test', _read_operand(match[2]), _read_operand(match[3])), _branch('je' if match[1] else 'jne')]
    value = text.removeprefix('!')
    if value in REGISTERS:
        return [find_instruction('or', value, value), _branch('je' if text != value else 'jne')]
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
        parts = [part(find_instruction('ret'))]
    elif match := RAW.fullmatch(text):
        return [Part(text, line, data=bytes.fromhex(match[1]))]
    elif match := re.fullmatch(r'(.+)(\+\+|--)', text):
        parts = [part(find_instruction('inc' if match[2] == '++' else 'dec', _read_operand(match[1])))]
    elif match := re.fullmatch(r'(.+?) ([-+&|^]|<<|>>>?)?= (.+)', text):
        left, right = _read_operand(match[1]), match[3]
        if not match[2] and right[0] in '-~' and right[1:] == match[1]:
            parts = [part(find_instruction('neg' if right[0] == '-' else 'not', left))]
        else:
            parts = [part(find_instruction(BINARY_NAMES[(match[2] or '') + '='], left, _read_operand(right)))]
    elif match := re.fullmatch(r'(?:(repn?e?)_)?(\w+)\((.*)\)', text):
        name, values = match[2], [value for value in match[3].split(',') if value.strip()]
        if name in SHORT[1:]:
            *counter, label = map(str.strip, values or [''])
            if counter not in ([], ['ecx']) or not label:
                raise BiosError(f'{name} needs one label')
            parts = [part(_branch(name, *counter), label)]
        elif name in INSTRUCTIONS:
            parts = [part(find_instruction(name, *map(_read_operand, values), repeat=match[1] or ''))]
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


def data_part(text: str, line: int) -> Part:
    match = re.fullmatch(r'(u8|u16|u24|u32|bytes|base64|text|fill) [^=]+? = (.+)', text, re.DOTALL)
    if not match:
        raise BiosError(f'unknown data {text!r}')
    kind, value = match.groups()
    if kind in SIZES:
        return Part(text, line, value=_value(value), data=bytes(SIZES[kind]))
    if kind == 'fill':
        match = re.fullmatch(r'(\w+) \* (\w+)', value)
        if not match or int(match[2], 0) > LARGEST:
            raise BiosError('fill needs a byte and a count, such as 0xff * 0x100')
        return Part(text, line, data=bytes([int(match[1], 0)]) * int(match[2], 0))
    if kind in ('text', 'base64') and not re.fullmatch(r'"(?:\\.|[^"\\])*"', value):
        raise BiosError(f'{kind} needs quotation marks')
    if kind == 'base64':
        return Part(text, line, data=base64.b64decode(json.loads(value), validate=True))
    return Part(text, line, data=json.loads(value).encode('latin-1') if kind == 'text' else bytes.fromhex(value))


RAW = re.compile(r'raw\(([0-9a-f ]+)\)')
LINE = re.compile(r'\s*((?:"(?:\\.|[^"\\])*"|[^"/]|/(?!/))*?)\s*(?://.*)?')


class Syntax:
    """What a kind of BIOS has apart from x86 code and data: the kinds of its other parts, and how to read and check them."""
    kinds: str
    commands: Callable[[Item, str, bytes, int, dict[str, str]], list[Part]]
    check: Callable[[Item, dict[str, str]], None]

    @staticmethod
    def option(name: str, value: str) -> None:
        """Check a line before the parts."""
        if name == 'size':
            if not 512 <= int(value, 0) <= LARGEST:
                raise BiosError(f'{value} is not a valid size')
        elif name == 'integrity_key':
            if len(bytes.fromhex(value)) != 8:
                raise BiosError('integrity_key needs 8 bytes')
        elif name != 'unchanged':
            raise BiosError(f'unknown option {name}')


def parse(text: str, syntax: type[Syntax]) -> tuple[dict[str, str], list[Item]]:
    """Return the options and the parts of a source."""
    options, items, current, label = {}, [], None, ''
    for line, content in enumerate(text.splitlines(), 1):
        match = LINE.fullmatch(content)
        if not match:
            raise fail(line, 'text without an end')
        content = match[1]
        try:
            if not content:
                continue
            if current is None:
                if match := re.fullmatch(rf'(code|table|data|free|{syntax.kinds}) (\w+)(?: @ (\w+))? \{{', content):
                    if match[1] == 'free' and not match[3]:
                        raise BiosError('free space needs an address')
                    if match[2] in INSTRUCTIONS:
                        raise BiosError(f'{match[2]} is the name of an instruction')
                    current = Item(match[1], match[2], line, int(match[3], 0) if match[3] else None)
                    items.append(current)
                elif match := re.fullmatch(r'(\w+) (\w+);', content):
                    syntax.option(match[1], match[2])
                    options[match[1]] = match[2]
                else:
                    raise BiosError(f'expected the start of a part, not {content!r}')
                continue
            if content == '}':
                if label and current.kind in ('code', 'free') or label and current.kind.startswith('script'):
                    raise BiosError(f'nothing follows the label {label}')
                if label:
                    current.parts.append(Part('', line, label=label))
                current, label = None, ''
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
            elif current.kind not in ('table', 'data', 'free'):
                parts = syntax.commands(current, statement, hint, line, options)
            else:
                parts = [data_part(statement, line)]
            parts[0].label, label = label, ''
            current.parts += parts
        except (BiosError, ValueError, OverflowError) as error:
            raise fail(line, str(error)) from None
    if current:
        raise fail(current.line, f'{current.name} has no end')
    for item in items:
        if item.kind not in ('code', 'table', 'data', 'free'):
            syntax.check(item, options)
    return options, items


# ---- Compiling ----

def _resolve(value: str | int | Symbol | Memory, address: Callable[[Symbol], int]) -> str | int | Memory:
    if isinstance(value, Symbol):
        return address(value)
    if isinstance(value, Memory) and isinstance(value.offset, Symbol):
        offset = address(value.offset)
        return replace(value, offset=(offset + 0x8000 & 0xffff) - 0x8000 if value.base else offset)
    return value


class Compiler:
    syntax: type[Syntax]
    align = 1  # Of parts with a new address
    reused: tuple[str, ...] = ()  # The kinds of parts whose old place becomes free space if they move

    def __init__(self, text: str) -> None:
        self.options, self.items = parse(text, self.syntax)
        if 'size' not in self.options:
            raise BiosError('the source has no size')
        self.size = int(self.options['size'], 0)
        self.notes: list[str] = []
        self.names: dict[str, tuple[Item, int]] = {}
        for item in self.items:
            if item.address is not None and not 0 <= item.address < self.size:
                raise fail(item.line, f'{item.name} is outside the image')
            for name, index, line in ((item.name, 0, item.line), *((part.label, index, part.line)
                                                                 for index, part in enumerate(item.parts) if part.label)):
                if name in self.names:
                    raise fail(line, f'the name {name} is used twice')
                self.names[name] = item, index
            self.names[f'{item.name}.end'] = item, len(item.parts)
        fixed = sorted((item for item in self.items if item.address is not None), key=lambda item: item.address)
        ends = [item.address for item in fixed[1:]] + [self.size]
        self.slots = {item.name: end - item.address for item, end in zip(fixed, ends)}
        for item in self.items:
            if item.address is not None and self.slots[item.name] <= 0:
                raise fail(item.line, f'two parts start at {item.address:#x}')
        self.packed: set[str] = set()  # Parts that moved to make space for others
        self.placed: dict[str, int] = {}
        self.offsets: dict[str, list[int]] = {}

    def address(self, symbol: Symbol | int, at: int = 0) -> int:
        """Return an address, or a distance. The base `.` is the place that refers to it."""
        if isinstance(symbol, int):
            return symbol
        if symbol.name not in self.names:
            raise BiosError(f'nothing has the name {symbol.name}')
        item, index = self.names[symbol.name]
        base = at if symbol.base == '.' else self.address(Symbol(symbol.base)) if symbol.base else 0
        return self.placed[item.name] + self.offsets[item.name][index] + symbol.offset - base

    def encode(self, part: Part, at: int) -> bytes:
        """Compile a part at an address."""
        if part.code is None:
            data = bytearray(part.data)
            for position, size, symbol in ((0, len(data), part.value),) if part.value is not None else part.patches:
                value = self.address(symbol, at)
                if not -1 << 8 * size - 1 <= value < 1 << 8 * size:
                    raise BiosError(f'{value:#x} does not fit into {size * 8} bits')
                data[position:position + size] = (value & (1 << 8 * size) - 1).to_bytes(size, 'little')
            return bytes(data)
        code = replace(part.code, operands=tuple(_resolve(value, self.address) for value in part.code.operands))
        if part.target is not None:
            target = self.address(part.target)
            if not 0 <= target < 0x10000:
                raise BiosError(f'{target:#x} is not an address in the image')
            found = x86.assemble(replace(code, target=target - at & 0xffff))
        else:
            if part.hint and x86.decode(part.hint, 0) == replace(code, size=len(part.hint), width=x86.decode(part.hint, 0).width):
                return part.hint
            found = x86.assemble(code)
        found = [raw for raw in found if len(raw) == part.size]  # An address close to 0 or 64 KB also has a shorter form.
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
        free: list[list[int]] = []
        for item in sorted((item for item in self.items if item.kind == 'free' or item in moved and item.kind in self.reused),
                           key=lambda item: item.address):
            if free and free[-1][1] == item.address:
                free[-1][1] += self.slots[item.name]
            else:
                free.append([item.address, item.address + self.slots[item.name]])
        self.placed = {item.name: item.address for item in self.items if item.address is not None and item not in moved}
        for item in sorted(self.items, key=self.measure, reverse=True) if self.packed else self.items:  # Large parts first
            size = self.measure(item)
            if item.name in self.placed:
                continue
            for gap in free:
                gap[0] += -gap[0] % self.align
            gap = next((gap for gap in free if gap[1] - gap[0] >= size), None)
            if gap is None:
                left = max((end - start for start, end in free), default=0)
                raise fail(item.line, f'{item.name} needs {size} bytes, and the largest free space has {left}')
            self.placed[item.name] = gap[0]
            gap[0] += size

    def layout(self) -> list[Item]:
        """Place everything, and return the parts that no longer fit their old place."""
        moved: list[Item] = []
        while True:
            for attempt in range(1000):
                try:
                    self.place(moved)
                except BiosError:
                    if not self.pack(moved):
                        raise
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

    def pack(self, moved: list[Item]) -> bool:
        """Move all tables that start with their size, so that they lose the gaps between them. Return False if that changes nothing."""
        if self.packed:
            return False
        self.packed = {item.name for item in self.items if item.kind in self.reused and item.address is not None and item not in moved
                       and item.name in self.used and item.parts[0].value == Symbol(f'{item.name}.end', 0, item.name)}
        items = sorted((item for item in self.items if item.address is not None), key=lambda item: item.address)
        for before, item in zip(items, items[1:]):
            if item.name.startswith('padding') and item.name not in self.used and before.name in self.packed:
                self.slots[before.name] += self.slots.pop(item.name)
                self.items.remove(item)
        moved += [item for item in self.items if item.name in self.packed]
        return bool(self.packed)

    def _move(self, item: Item) -> None:
        if item.kind != 'code':
            return
        if self.slots[item.name] < 3:
            raise fail(item.line, f'{item.name} has no space for a jump to its new place')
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
                    raise fail(part.line, str(error)) from None
                far = not -128 <= distance < 128 and part.code.name not in SHORT
                if far != part.far and (far or shrink):
                    part.far, changed = far, True
        return changed

    def compile(self) -> bytes:
        for item in self.items:
            if item.address is None and item.kind == 'code' and _falls_through(item):
                raise fail(item.line, f'{item.name} has to end with a return or a goto')
        moved = self.layout()
        for item in moved:
            if name := self.unnamed(item):
                raise fail(item.line, f'{item.name} does not fit into its place. It cannot move, because nothing refers to {name} '
                           'by name, so the code finds it in another way, such as by its distance from something else')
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
        limit = loaded_size(result)
        for item in self.items:
            if self.placed[item.name] + self.offsets[item.name][-1] > limit and (item in moved or item.address is None):
                raise fail(item.line, f'{item.name} would be outside the {limit:#x} bytes that the system loads. '
                           'Check the free space, and the two sizes in rom_header and pci_data')
        for item in moved:
            if item.kind == 'code':
                jump = Part('', item.line, _branch('jmp'), self.placed[item.name], near=True)
                result[item.address:item.address + 3] = self.encode(jump, item.address)
            if item.name not in self.packed and self.placed[item.name] != item.address:
                self.notes += self.describe(item)
        if self.packed:
            self.notes.append(f'{len(self.packed)} other tables moved closer together to make space. '
                              'Numbers that can be their old addresses are not listed')
        self.notes += [f'{item.name} is new, at {self.placed[item.name]:#06x} ({self.offsets[item.name][-1]} bytes)'
                       for item in self.items if item.address is None]
        if hashlib.sha256(result).hexdigest() == self.options.get('unchanged'):
            return bytes(result)
        return self.finish(bytes(result))

    def finish(self, result: bytes) -> bytes:
        """Check a changed image, and update its integrity data. Each kind of BIOS does this in its own way."""
        raise NotImplementedError

    @cached_property
    def used(self) -> set[str]:
        """Return the names of the parts that another part refers to."""
        found = set()
        for item in self.items:
            for part in item.parts:
                for value in part.symbols:
                    if value.name in self.names and self.names[value.name][0] is not item:
                        found.add(self.names[value.name][0].name)
        return found

    def unnamed(self, item: Item) -> str:
        """Return the name of data that nothing refers to by name: this part, or another table of its numbered series."""
        def series(other: Item) -> str:
            return re.sub(r'_\d{1,2}$', '', other.name) if other.kind == 'table' else other.name

        return next((other.name for other in self.items if item.kind != 'code' and other.name not in self.used
                     and series(other) == series(item)), '')

    def emit(self, item: Item, result: bytearray) -> None:
        for part, offset in zip(item.parts, self.offsets[item.name]):
            at = self.placed[item.name] + offset
            try:
                raw = self.encode(part, at)
            except BiosError as error:
                raise fail(part.line, str(error)) from None
            result[at:at + len(raw)] = raw

    def describe(self, moved: Item) -> list[str]:
        """List what refers to a part that moved, and the numbers that perhaps should."""
        users, suspects, ends = [], [], []
        old = range(moved.address, moved.address + self.slots[moved.name] + 1)  # Loops also use the end as a number.
        for item in self.items:
            for part in item.parts:
                values = [part.target, *part.symbols]
                if part.value == moved.address or part.code is None and not item.kind.startswith(('script', 'free')) \
                        and moved.address.to_bytes(2, 'little') in part.data:
                    suspects.append(f'line {part.line}: {part.text}')
                if part.code is not None:
                    if any(_refers(part.code, value, old) for value in part.code.operands):
                        suspects.append(f'line {part.line}: {part.text}')
                    if part.code.name == 'mov' and any(isinstance(value, Symbol) and value.name == moved.name
                                                       and value.offset >= self.slots[moved.name] for value in values):
                        ends.append(f'line {part.line}: {part.text}')
                if item is not moved and any(isinstance(value, Symbol) and self.names[value.name][0] is moved for value in values):
                    users.append(item.name)
        notes = [f'{moved.name} moved from {moved.address:#06x} to {self.placed[moved.name]:#06x} ({self.offsets[moved.name][-1]} '
                 f'bytes). Updated: {", ".join(dict.fromkeys(users)) or "nothing"}']
        if ends:
            notes.append(f'These now use the new end of {moved.name}. Check that they do not need what followed it in the old place:')
            notes += ['  ' + end for end in ends]
        if suspects:
            notes.append(f'These numbers can be addresses in the old place of {moved.name}. Check them:')
            notes += ['  ' + suspect for suspect in suspects]
        return notes


def _falls_through(item: Item) -> bool:
    last = item.parts[-1].code if item.parts else None
    return last is None or last.falls_through


def _refers(code: Code, value: str | int | Symbol | Memory, old: range) -> bool:
    if isinstance(value, Memory):  # Other segments have their own variables, such as those of the system BIOS below 0x500.
        return isinstance(value.offset, int) and value.offset & 0xffff in old and (
            value.segment == 'cs' or not value.base and value.offset >= 0x500)
    return isinstance(value, int) and code.width > 1 and code.name in ('mov', 'add', 'sub', 'cmp', 'push') and value in old \
        and code.operands[0] != 'sp'
