"""Write the bytecode of ATOMBIOS command tables as statements, and compile them again."""
from __future__ import annotations

from collections.abc import Callable
import re

from ...binary import BiosError
from ...combios.compiler.source import Part, Symbol
from ..disasm import _CONDITIONS, _DESTINATIONS, _DST_ALIGN, _GROUPS, _LOW, _SPACES, _WIDTH, decode_instruction

THIS = 0xff  # The number of the data block that is the command table itself
DATA_POINTER = 0x42  # The workspace register with the address of the data block
IMMEDIATE = _SPACES.index('IMM')
SUFFIXES = ('', '.w0', '.w1', '.w2', '.b0', '.b1', '.b2', '.b3')  # The parts of a 32-bit value
ASSIGN = {'MOVE': '=', 'AND': '&=', 'OR': '|=', 'XOR': '^=', 'ADD': '+=', 'SUB': '-=', 'SHIFT_LEFT': '<<=', 'SHIFT_RIGHT': '>>='}
FUNCTIONS = ('MUL', 'DIV', 'SHL', 'SHR', 'COMPARE', 'TEST', 'CLEAR', 'MUL32', 'DIV32')
# The number of bytes of the operand
SIMPLE = {'set_port_ati': (55, 2), 'set_port_pci': (56, 1), 'set_port_sysio': (57, 1), 'set_reg_block': (58, 2), 'delay_ms': (80, 1),
          'delay_us': (81, 1), 'call': (82, 1), 'nop': (90, 0), 'return': (91, 0), 'post_card': (98, 1), 'beep': (99, 0),
          'set_data_block': (102, 1), 'debug': (121, 1), 'process_ds': (122, 2)}
OPCODES = {code: name for name, (code, _) in SIMPLE.items()}
BASES = {name: code for code, name in _GROUPS.items()}
COMPARISONS = {'EQUAL': '==', 'BELOW': '<', 'ABOVE': '>', 'BELOW_OR_EQUAL': '<=', 'ABOVE_OR_EQUAL': '>=', 'NOT_EQUAL': '!='}
FLAGS = {'EQUAL': 'equal', 'BELOW': 'below', 'ABOVE': 'above', 'BELOW_OR_EQUAL': 'below || equal', 'ABOVE_OR_EQUAL': 'above || equal',
         'NOT_EQUAL': '!equal'}
OPERAND = re.compile(r'(REG|PS|WS|FB|ID|PLL|MC)\[(\w+|&\w+(?:[+-]\w+)?-&\w+)\](|\.w[0-2]|\.b[0-3])')
Encoded = tuple[bytes, tuple[tuple[int, int, Symbol], ...]]  # Like in a Part
Reference = Callable[[dict, dict], 'str | None']  # Names the number of an operand


# ---- Writing ----

def _operand(operand: dict, name: str | None = None) -> str:
    if operand['space'] == 'IMM':
        return name or f'{operand["value"]:#x}'
    alignment = next(index for index in range(8) if (8 * _WIDTH[index], _LOW[index]) == (operand['bits'], operand['low']))
    return f'{operand["space"]}[{name or format(operand["value"], "#04x")}]{SUFFIXES[alignment]}'


def statement(instruction: dict, reference: Reference, label: Callable[[int], str], compared: dict | None = None) -> list[str]:
    """Write one instruction, or a comparison and the jump after it. A switch has several lines."""
    name = instruction['name']
    values = [_operand(operand, reference(instruction, operand)) for operand in instruction['operands']]
    if name == 'JUMP':
        condition = instruction['condition']
        if condition == 'ALWAYS':
            return [f'goto {label(instruction["target"])};']
        text = FLAGS[condition]
        if compared:
            left, right = (_operand(operand, reference(compared, operand)) for operand in compared['operands'])
            text = f'{left} {COMPARISONS[condition]} {right}' if compared['name'] == 'COMPARE' else \
                f'{left} & {right}' if condition == 'NOT_EQUAL' else f'!({left} & {right})'
        return [f'if ({text}) goto {label(instruction["target"])};']
    if name == 'SWITCH':
        return [f'switch ({values[0]});', *(f'case {case["value"]:#x}: goto {label(case["target"])};' for case in instruction['cases']),
                'end_switch;']
    if name == 'MASK':
        return [f'{values[0]} = ({values[0]} & {values[1]}) | {values[2]};']
    if name in ASSIGN:
        return [f'{values[0]} {ASSIGN[name]} {values[1]};']
    if name == 'EOT':
        return ['return;']
    if name == 'PROCESS_DS':
        return [f'process_ds({reference(instruction, {}) or hex(instruction["payload"]["size"])});']
    if name == 'SET_FB_BASE':
        return [f'set_fb_base({values[0]});']
    if name == 'CALL_TABLE' and not values[0].startswith('0x'):
        return [f'{values[0]}();']
    return [f'{OPCODES.get(instruction["opcode"], name.lower())}({", ".join(values)});']


def merges(instruction: dict, following: dict | None) -> bool:
    """Check if a comparison and a jump have a common statement."""
    condition = following.get('condition', 'ALWAYS') if following else 'ALWAYS'
    return condition != 'ALWAYS' and (instruction['name'] == 'COMPARE' or instruction['name'] == 'TEST' and condition in ('EQUAL', 'NOT_EQUAL'))


# ---- Reading ----

def _number(text: str, size: int) -> tuple[bytes, Symbol | None]:
    """Read a number or an address, which normally is relative to the table."""
    if match := re.fullmatch(r'&(\w+)(?:([+-])(\d\w*))?(?:-&(\w+))?', text):
        distance = int(match[3] or '0', 0)
        if size < 2:
            raise BiosError('an address needs 16 bits')
        return bytes(size), Symbol(match[1], -distance if match[2] == '-' else distance, match[4] or '')
    value = int(text, 0)
    if not -1 << 8 * size - 1 <= value < 1 << 8 * size:
        raise BiosError(f'{text} does not fit into {8 * size} bits')
    return (value & (1 << 8 * size) - 1).to_bytes(size, 'little'), None


def _build(*pieces: tuple[bytes, Symbol | None]) -> Encoded:
    data, patches = b'', []
    for raw, symbol in pieces:
        if symbol:
            patches.append((len(data), len(raw), symbol))
        data += raw
    return data, tuple(patches)


def _alignment(text: str) -> int | None:
    match = OPERAND.fullmatch(text)
    return SUFFIXES.index(match[3]) if match else None


def _location(text: str) -> tuple[int, tuple[bytes, Symbol | None]]:
    """Return the address space of an operand and its encoded number."""
    match = OPERAND.fullmatch(text)
    if not match:
        raise BiosError(f'{text!r} is not a location, such as REG[0x10] or WS[0x00].b1')
    return _SPACES.index(match[1]), _number(match[2], 2 if match[1] in ('REG', 'ID') else 1)


def _grouped(name: str, *texts: str) -> Encoded:
    """Encode an instruction with a destination, like the assembler of ATI does."""
    if len(texts) != {'CLEAR': 1, 'MASK': 3}.get(name, 2):
        raise BiosError(f'{name.lower()} has a wrong number of operands')
    space, target = _location(texts[0])
    if space not in _DESTINATIONS:
        raise BiosError(f'{texts[0]} is read-only')
    into, source = _alignment(texts[0]), texts[-1]
    if name in ('MUL32', 'DIV32'):
        if space not in (1, 2):
            raise BiosError(f'{name.lower()} can only change PS and WS')
        opcode = (123 if name == 'MUL32' else 125) + space - 1
    else:
        opcode = BASES[name] + _DESTINATIONS.index(space)
    if name in ('CLEAR', 'SHIFT_LEFT', 'SHIFT_RIGHT'):
        shift = name != 'CLEAR'
        return _build((bytes([opcode, into << 3 | IMMEDIATE * shift]), None), target, *([_number(source, 1)] if shift else []))
    aligned = _alignment(source)
    if aligned is None:
        space, aligned = IMMEDIATE, 0 if into == 0 else 1 if into < 4 else 4
        value = _number(source, _WIDTH[aligned])
    else:
        space, value = _location(source)
    if into not in _DST_ALIGN[aligned]:
        raise BiosError(f'{texts[0]} and {source} have different sizes')
    attribute = _DST_ALIGN[aligned].index(into) << 6 | aligned << 3 | space
    return _build((bytes([opcode, attribute]), None), target, *([_number(texts[1], _WIDTH[aligned])] if name == 'MASK' else []), value)


def _jump(condition: str, target: str, table: str) -> Encoded:
    return bytes([67 + _CONDITIONS.index(condition), 0, 0]), ((1, 2, Symbol(target, 0, table)),)


def _compile(text: str, table: str, before: list[Part]) -> list[Encoded]:
    """Return the instructions of a statement, each with the places that depend on addresses."""
    if match := re.fullmatch(r'goto (\w+)', text):
        return [_jump('ALWAYS', match[1], table)]
    if match := re.fullmatch(r'if \((.+)\) goto (\w+)', text):
        condition, target = match.groups()
        if kind := next((kind for kind, flag in FLAGS.items() if flag == condition), None):
            return [_jump(kind, target, table)]
        if found := re.fullmatch(r'(\S+) (==|!=|<=|>=|<|>) (\S+)', condition):
            kind = next(kind for kind, sign in COMPARISONS.items() if sign == found[2])
            return [_grouped('COMPARE', found[1], found[3]), _jump(kind, target, table)]
        if found := re.fullmatch(r'(!\()?(\S+) & (\S+?)(?(1)\))', condition):
            return [_grouped('TEST', found[2], found[3]), _jump('EQUAL' if found[1] else 'NOT_EQUAL', target, table)]
        raise BiosError(f'unknown condition {condition!r}')
    if match := re.fullmatch(r'(switch|set_fb_base) ?\((.+)\)', text):
        aligned = _alignment(match[2])
        space, value = (IMMEDIATE, _number(match[2], 4)) if aligned is None else _location(match[2])
        return [_build((bytes([66 if match[1] == 'switch' else 59, (aligned or 0) << 3 | space]), None), value)]
    if match := re.fullmatch(r'case (\w+): goto (\w+)', text):
        switch = next((part.text for part in reversed(before) if not part.text.startswith('case ')), '')
        found = re.fullmatch(r'switch \((.+)\)', switch)
        if not found:
            raise BiosError('case has to follow a switch')
        width = _WIDTH[_alignment(found[1]) or 0]
        return [_build((b'\x63', None), _number(match[1], width), (bytes(2), Symbol(match[2], 0, table)))]
    if text == 'end_switch':
        return [(b'\x5a\x5a', ())]
    if text == 'return':
        return [(b'\x5b', ())]
    if match := re.fullmatch(r'(\S+) = \((\S+) & (\S+)\) \| (\S+)', text):
        if match[1] != match[2]:
            raise BiosError('both sides of a masked write need the same location')
        return [_grouped('MASK', match[1], match[3], match[4])]
    if match := re.fullmatch(r'(\S+) (=|&=|\|=|\^=|\+=|-=|<<=|>>=) (\S+)', text):
        return [_grouped(next(name for name, sign in ASSIGN.items() if sign == match[2]), match[1], match[3])]
    if match := re.fullmatch(r'(\w+)\((.*)\)', text):
        name, values = match[1], [value.strip() for value in match[2].split(',') if value.strip()]
        if name.upper() in FUNCTIONS:
            return [_grouped(name.upper(), *values)]
        if name in SIMPLE:
            opcode, size = SIMPLE[name]
            if len(values) != bool(size):
                raise BiosError(f'{name} has a wrong number of arguments')
            if name == 'set_data_block' and values[0] == 'this':
                return [(bytes([opcode, THIS]), ())]
            if name == 'set_data_block' and not values[0][0].isdigit():
                return [(bytes([opcode, 0]), ((1, 1, Symbol(values[0], 0, '#data_directory')),))]
            if name == 'process_ds' and not values[0][0].isdigit():
                return [(bytes([opcode, 0, 0]), ((1, 2, Symbol(values[0], -3, '.')),))]
            return [_build((bytes([opcode]), None), *([_number(values[0], size)] if size else []))]
        if not values:
            return [(bytes([82, 0]), ((1, 1, Symbol(name, 0, '#command_directory')),))]
    raise BiosError(f'unknown statement {text!r}')


def compile_statement(text: str, table: str, hint: bytes, line: int, before: list[Part]) -> list[Part]:
    """Compile one statement. A hint has the bytes that ATI's assembler chose instead."""
    parts = [Part(text, line, data=data, patches=patches) for data, patches in _compile(text, table, before)]
    if hint:
        raw = b'\0' * 6 + hint
        known = [] if parts[0].patches else decode_instruction(raw, 6)
        if not known or known['size'] != len(hint) or statement(known, lambda *_: None, str) != [text + ';']:
            raise BiosError(f'the bytes {{{hint.hex()}}} do not match the statement. Remove them after an edit')
        parts[0].data = hint
    return parts
