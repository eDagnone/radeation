"""Decoder and assembler for the 16-bit x86 code in video BIOSes. They cover the instructions that their code uses."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache

REG8 = ('al', 'cl', 'dl', 'bl', 'ah', 'ch', 'dh', 'bh')
REG16 = ('ax', 'cx', 'dx', 'bx', 'sp', 'bp', 'si', 'di')
REG32 = tuple('e' + name for name in REG16)
SEGMENTS = ('es', 'cs', 'ss', 'ds', 'fs', 'gs')
BASES = ('bx+si', 'bx+di', 'bp+si', 'bp+di', 'si', 'di', 'bp', 'bx')
ARITHMETIC = ('add', 'or', 'adc', 'sbb', 'and', 'sub', 'xor', 'cmp')
SHIFTS = ('rol', 'ror', 'rcl', 'rcr', 'shl', 'shr', 'shl', 'sar')
CONDITIONS = ('o', 'no', 'b', 'ae', 'e', 'ne', 'be', 'a', 's', 'ns', 'p', 'np', 'l', 'ge', 'le', 'g')
STRINGS = {0xa4: 'movs', 0xa6: 'cmps', 0xaa: 'stos', 0xac: 'lods', 0xae: 'scas', 0x6c: 'ins', 0x6e: 'outs'}
PREFIXES = {0x26: 'es', 0x2e: 'cs', 0x36: 'ss', 0x3e: 'ds', 0x64: 'fs', 0x65: 'gs'}
SIMPLE = {0x27: 'daa', 0x2f: 'das', 0x37: 'aaa', 0x3f: 'aas', 0x90: 'nop', 0x9c: 'pushf', 0x9d: 'popf',
          0x9e: 'sahf', 0x9f: 'lahf', 0xc3: 'ret', 0xc9: 'leave', 0xcb: 'retf', 0xcf: 'iret', 0xd7: 'xlat',
          0xf4: 'hlt', 0xf5: 'cmc', 0xf8: 'clc', 0xf9: 'stc', 0xfa: 'cli', 0xfb: 'sti', 0xfc: 'cld', 0xfd: 'std'}
JUMPS = frozenset(['jmp', 'loop', 'loope', 'loopne', 'jcxz', *('j' + condition for condition in CONDITIONS)])

# How C writes conditions, calculations and sizes
UNSIGNED = {'b': '<', 'ae': '>=', 'e': '==', 'ne': '!=', 'be': '<=', 'a': '>'}
SIGNED = {'l': '<', 'ge': '>=', 'le': '<=', 'g': '>'}
FLAGS = {'o': 'overflow', 'no': '!overflow', 'b': 'carry', 'ae': '!carry', 'e': 'zero', 'ne': '!zero',
         'be': 'carry || zero', 'a': '!carry && !zero', 's': 'negative', 'ns': '!negative', 'p': 'parity',
         'np': '!parity', 'l': 'negative != overflow', 'ge': 'negative == overflow',
         'le': 'zero || negative != overflow', 'g': '!zero && negative == overflow'}
CONDITIONAL = frozenset('j' + kind for kind in CONDITIONS)
ASSIGN = {'add': '+=', 'sub': '-=', 'and': '&=', 'or': '|=', 'xor': '^=', 'shl': '<<=', 'shr': '>>='}
TYPES = {1: 'u8', 2: 'u16', 4: 'u32', 8: 'u64'}


@dataclass(frozen=True)
class Memory:
    segment: str  # The segment that the instruction uses, explicit or not.
    base: str
    offset: int
    size: int


@dataclass(frozen=True)
class Code:
    """One instruction. An operand is a register name, a number or a memory location. `target` is a branch target."""
    offset: int
    size: int
    name: str
    operands: tuple[str | int | Memory, ...] = ()
    target: int | None = None
    width: int = 2
    repeat: str = ''

    @property
    def end(self) -> int:
        return self.offset + self.size

    @property
    def falls_through(self) -> bool:
        return self.name not in ('jmp', 'ret', 'retf', 'iret', 'hlt')


def registers(width: int) -> tuple[str, ...]:
    return {1: REG8, 2: REG16, 4: REG32}[width]


def decode(data: bytes | bytearray, offset: int) -> Code | None:
    """Decode one instruction. Return None for an instruction that BIOS code does not use, or at the end of data."""
    position, segment, repeat, width, address = offset, '', '', 2, 2

    def read(size: int, signed: bool = False) -> int:
        nonlocal position
        if position + size > len(data):
            raise IndexError
        position += size
        return int.from_bytes(data[position - size:position], 'little', signed=signed)

    def memory(base: str, displacement: int, size: int) -> Memory:
        default = 'ss' if base.startswith(('bp', 'ebp', 'esp')) else 'ds'
        return Memory(segment or default, base, displacement, size)

    def modrm(size: int) -> tuple[int, str | Memory]:
        """Return the register number and the other operand."""
        value = read(1)
        mode, number, low = value >> 6, value >> 3 & 7, value & 7
        if mode == 3:
            return number, registers(size)[low]
        if address == 4:
            base = REG32[low]
            if low == 4:
                scale = read(1)
                index = REG32[scale >> 3 & 7]
                parts = [] if scale & 7 == 5 and not mode else [REG32[scale & 7]]
                if index != 'esp':
                    parts.append(index + (f'*{1 << (scale >> 6)}' if scale >> 6 else ''))
                base, direct = '+'.join(parts), scale & 7 == 5 and not mode
            else:
                direct = low == 5 and not mode
                base = '' if direct else base
            shift = read(4) if direct or mode == 2 else read(1, True) if mode else 0
            return number, memory(base, shift, size)
        if not mode and low == 6:
            return number, memory('', read(2), size)
        return number, memory(BASES[low], read(mode, True) if mode else 0, size)

    def code(name: str, *operands: str | int | Memory, target: int | None = None, size: int | None = None) -> Code:
        return Code(offset, position - offset, name, operands, target, size or width, repeat)

    def branch(name: str, distance: int, *operands: str) -> Code:
        return code(name, *operands, target=position + distance & 0xffff)

    try:
        while (opcode := read(1)) in PREFIXES or opcode in (0x66, 0x67, 0xf2, 0xf3, 0xf0):
            if opcode in PREFIXES:
                segment = PREFIXES[opcode]
            elif opcode == 0x66:
                width = 4
            elif opcode == 0x67:
                address = 4
            elif opcode == 0xf0:
                return None
            else:
                repeat = 'repne' if opcode == 0xf2 else 'rep'
        size = width if opcode & 1 else 1
        if opcode < 0x40 and opcode & 7 < 6:
            name = ARITHMETIC[opcode >> 3]
            if opcode & 4:
                return code(name, registers(size)[0], read(size), size=size)
            number, other = modrm(size)
            pair = other, registers(size)[number]
            return code(name, *(pair[::-1] if opcode & 2 else pair), size=size)
        if opcode < 0x20 and opcode != 0x0f:
            return code('pop' if opcode & 1 else 'push', SEGMENTS[opcode >> 3])
        if opcode in SIMPLE:
            return code(SIMPLE[opcode] + ('d' if width == 4 and opcode in (0x9c, 0x9d) else ''))
        if 0x40 <= opcode < 0x60:
            return code(('inc', 'dec', 'push', 'pop')[opcode - 0x40 >> 3], registers(width)[opcode & 7])
        if opcode in (0x60, 0x61):
            return code(('pusha', 'popa')[opcode & 1] + ('d' if width == 4 else ''))
        if opcode in (0x68, 0x6a):
            return code('push', read(width) if opcode == 0x68 else read(1, True) & (1 << 8 * width) - 1)
        if opcode in (0x69, 0x6b):
            number, other = modrm(width)
            return code('imul', registers(width)[number], other, read(width if opcode == 0x69 else 1, True))
        if 0x70 <= opcode < 0x80:
            return branch('j' + CONDITIONS[opcode & 15], read(1, True))
        if 0x80 <= opcode < 0x84:
            number, other = modrm(size)
            value = read(1, True) & (1 << 8 * size) - 1 if opcode == 0x83 else read(size)
            return code(ARITHMETIC[number], other, value, size=size)
        if 0x84 <= opcode < 0x8c:
            number, other = modrm(size)
            pair = other, registers(size)[number]
            return code('test' if opcode < 0x86 else 'xchg' if opcode < 0x88 else 'mov',
                        *(pair[::-1] if opcode >= 0x8a else pair), size=size)
        if opcode in (0x8c, 0x8e):
            number, other = modrm(2)
            if number > 5 or opcode == 0x8e and number == 1:  # CS
                return None
            pair = other, SEGMENTS[number]
            return code('mov', *(pair[::-1] if opcode == 0x8e else pair), size=2)
        if opcode in (0x8d, 0xc4, 0xc5):
            number, other = modrm(width)
            if isinstance(other, str):
                return None
            return code({0x8d: 'lea', 0xc4: 'les', 0xc5: 'lds'}[opcode], registers(width)[number], other)
        if opcode == 0x8f:
            number, other = modrm(width)
            return None if number else code('pop', other)
        if 0x91 <= opcode < 0x98:
            return code('xchg', registers(width)[0], registers(width)[opcode & 7])
        if opcode in (0x98, 0x99):
            return code((('cbw', 'cwde'), ('cwd', 'cdq'))[opcode & 1][width == 4])
        if opcode in (0x9a, 0xea):
            target, part = read(width), read(2)
            return code('callf' if opcode == 0x9a else 'jmpf', part, target)
        if 0xa0 <= opcode < 0xa4:
            pair = registers(size)[0], memory('', read(address), size)
            return code('mov', *(pair[::-1] if opcode & 2 else pair), size=size)
        if opcode & 0xfe in STRINGS:
            return code(STRINGS[opcode & 0xfe] + {1: 'b', 2: 'w', 4: 'd'}[size],
                        *([segment or 'ds'] if opcode & 0xfe in (0xa4, 0xa6, 0xac, 0x6e) else []), size=size)
        if opcode in (0xa8, 0xa9):
            return code('test', registers(size)[0], read(size), size=size)
        if 0xb0 <= opcode < 0xc0:
            size = width if opcode & 8 else 1
            return code('mov', registers(size)[opcode & 7], read(size), size=size)
        if opcode in (0xc0, 0xc1, 0xd0, 0xd1, 0xd2, 0xd3):
            number, other = modrm(size)
            return code(SHIFTS[number], other, read(1) if opcode < 0xd0 else 'cl' if opcode & 2 else 1, size=size)
        if opcode in (0xc2, 0xca):
            return code('ret' if opcode == 0xc2 else 'retf', read(2))
        if opcode in (0xc6, 0xc7):
            number, other = modrm(size)
            return None if number else code('mov', other, read(size), size=size)
        if opcode == 0xc8:
            return code('enter', read(2), read(1))
        if opcode == 0xcd:
            return code('int', read(1))
        if opcode in (0xd4, 0xd5):
            return code('aam' if opcode == 0xd4 else 'aad', read(1))
        if 0xe0 <= opcode < 0xe4:
            return branch(('loopne', 'loope', 'loop', 'jcxz')[opcode & 3], read(1, True), *['ecx'] * (address == 4))
        if opcode in (0xe4, 0xe5, 0xe6, 0xe7, 0xec, 0xed, 0xee, 0xef):
            pair = registers(size)[0], 'dx' if opcode & 8 else read(1)
            return code('out' if opcode & 2 else 'in', *(pair[::-1] if opcode & 2 else pair), size=size)
        if opcode in (0xe8, 0xe9):
            return branch('call' if opcode == 0xe8 else 'jmp', read(width, True))
        if opcode == 0xeb:
            return branch('jmp', read(1, True))
        if opcode in (0xf6, 0xf7):
            number, other = modrm(size)
            if number < 2:
                return code('test', other, read(size), size=size)
            return code(('not', 'neg', 'mul', 'imul', 'div', 'idiv')[number - 2], other, size=size)
        if opcode in (0xfe, 0xff):
            number, other = modrm(size)
            if number > (1 if opcode == 0xfe else 6) or number in (3, 5) and isinstance(other, str):
                return None
            return code(('inc', 'dec', 'call', 'callf', 'jmp', 'jmpf', 'push')[number], other, size=size)
        if opcode == 0x0f:
            opcode = read(1)
            if opcode == 0x01:
                number, other = modrm(width)
                return code(('sgdt', 'sidt', 'lgdt', 'lidt')[number], other) \
                    if number < 4 and isinstance(other, Memory) else None
            if opcode in (0x20, 0x22):
                value = read(1)
                width = 4
                pair = REG32[value & 7], f'cr{value >> 3 & 7}'
                return code('mov', *(pair[::-1] if opcode == 0x22 else pair)) if value >> 6 == 3 and value >> 3 & 7 in (0, 2, 3, 4) else None
            if 0x80 <= opcode < 0x90:
                return branch('j' + CONDITIONS[opcode & 15], read(width, True))
            if opcode in (0xa0, 0xa1, 0xa8, 0xa9):
                return code('pop' if opcode & 1 else 'push', 'gs' if opcode & 8 else 'fs')
            if opcode in (0xa4, 0xa5, 0xac, 0xad):
                number, other = modrm(width)
                return code('shrd' if opcode & 8 else 'shld', other, registers(width)[number],
                            'cl' if opcode & 1 else read(1))
            if opcode in (0xa3, 0xab, 0xb3, 0xbb, 0xba, 0xaf, 0xbc, 0xbd):
                number, other = modrm(width)
                if opcode == 0xba:
                    return code(('bt', 'bts', 'btr', 'btc')[number - 4], other, read(1)) if number > 3 else None
                name = {0xa3: 'bt', 0xab: 'bts', 0xb3: 'btr', 0xbb: 'btc', 0xaf: 'imul', 0xbc: 'bsf', 0xbd: 'bsr'}[opcode]
                pair = other, registers(width)[number]
                return code(name, *(pair[::-1] if opcode in (0xaf, 0xbc, 0xbd) else pair))
            if opcode in (0xb6, 0xb7, 0xbe, 0xbf):
                number, other = modrm(1 + (opcode & 1))
                return code('movzx' if opcode < 0xb8 else 'movsx', registers(width)[number], other)
    except IndexError:
        pass
    return None


def text(value: str | int | Memory) -> str:
    """Return an operand in Intel syntax."""
    if isinstance(value, Memory):
        location = '+'.join(filter(None, (value.base, '' if value.offset < 0 or value.base and not value.offset
                                          else f'{value.offset:#x}')))
        location += f'-{-value.offset:#x}' if value.offset < 0 else ''
        return f'{ {1: "byte", 2: "word", 4: "dword"}[value.size]} {value.segment}:[{location}]'
    return value if isinstance(value, str) else f'{value:#x}'


def assembly(code: Code) -> str:
    operands = [text(value) for value in code.operands] + ([f'{code.target:#06x}'] if code.target is not None else [])
    return ' '.join(filter(None, (code.repeat, code.name, ', '.join(operands))))


def string(name: str) -> str:
    """Return the name of a string instruction without its size, or nothing for other instructions."""
    return name[:-1] if name[:-1] in STRINGS.values() and name != 'movsx' else ''


def _shape(code: Code) -> tuple:
    """Return what the opcode and the mode byte decide: everything but the numbers and prefixes."""
    segment = isinstance(code.operands[0], str) and bool(string(code.name)) if code.operands else False
    return code.name, code.width, code.target is not None, ('ds',) if segment else tuple(
        '#' if isinstance(value, int) else (value.base, value.size) if isinstance(value, Memory) else value
        for value in code.operands)


@lru_cache(maxsize=2)
def _forms(wide: bool = False) -> dict[tuple, list[tuple[bytes, int, int]]]:
    """Run the decoder on every opcode. Return the first bytes, address size and constant size for each shape.

    `wide` selects 32-bit addresses. Those with an index register are not supported.
    """
    zeros, forms = bytes(12), defaultdict(list)
    opcodes = [bytes([value]) for value in range(256)
               if value not in PREFIXES and value not in (0x0f, 0x66, 0x67, 0x82, 0xf0, 0xf2, 0xf3)]  # 82h equals 80h.
    for head in (address + width + opcode for address in ([b'\x67'] if wide else [b'']) for width in (b'', b'\x66')
                 for opcode in (*opcodes, *(b'\x0f' + bytes([value]) for value in range(256)))):
        opcode = head[-1] if head[-2:-1] != b'\x0f' else 0
        plain, other = decode(head + zeros, 0), decode(head + b'\xc0' + zeros, 0)
        if plain and other and _shape(plain) == _shape(other):  # There is no mode byte.
            address = 2 + 2 * wide if opcode & 0xfc == 0xa0 else 0
            forms[_shape(plain)].append((head, address, plain.size - len(head) - address))
            continue
        for mode in range(256):
            code, number = decode(head + bytes([mode]) + zeros, 0), mode >> 3 & 7
            # Other numbers for SHL and TEST, which assemblers do not use.
            if wide and (mode >> 6 == 3 or mode & 7 == 4):
                continue
            if code and not (opcode in (0xc0, 0xc1, 0xd0, 0xd1, 0xd2, 0xd3) and number == 6
                             or opcode in (0xf6, 0xf7) and number == 1):
                address = (4 if mode & 7 == 5 else 0, 1, 4)[mode >> 6] if wide else (2 if mode & 7 == 6 else 0, 1, 2, 0)[mode >> 6]
                forms[_shape(code)].append((head + bytes([mode]), address, code.size - len(head) - 1 - address))
    return forms


@lru_cache(maxsize=1 << 16)
def assemble(code: Code) -> tuple[bytes, ...]:
    """Return the encodings of an instruction at offset 0, with the one that ATI's assembler chose first.

    The decoder checks every result. The size of the instruction is ignored.
    """
    memory = next((value for value in code.operands if isinstance(value, Memory)), None)
    shape, prefix, segment, default = _shape(code), b'', None, 'ds'
    if memory:
        segment, default = memory.segment, 'ss' if memory.base.startswith(('bp', 'ebp', 'esp')) else 'ds'
    elif shape[3] == ('ds',) and code.name not in ('push', 'pop'):
        segment = code.operands[0]
    if segment and segment not in SEGMENTS:
        return ()
    if segment and segment != default:
        prefix = bytes([next(value for value, name in PREFIXES.items() if name == segment)])
    if code.repeat:
        prefix = (b'\xf3' if code.repeat == 'rep' else b'\xf2') + prefix
    found = []
    for head, address, constant in _forms(memory.base.startswith('e') if memory else code.operands[:1] == ('ecx',) and code.target is not None).get(shape, ()):
        sizes = len(head) - len(head.lstrip(b'\x66\x67'))
        head = head[:sizes] + prefix + head[sizes:]
        size = len(head) + address + constant
        numbers = [value for value in code.operands if isinstance(value, int)] if code.target is None else [code.target - size]
        sizes = [constant] if len(numbers) < 2 else [2, 1] if code.name == 'enter' else [constant - 2, 2]
        fields = [*([(memory.offset, address)] if memory else []), *(zip(numbers, sizes) if constant else ())]
        raw = head + b''.join((value & (1 << 8 * width) - 1).to_bytes(width, 'little') for value, width in fields)
        if decode(raw, 0) == replace(code, offset=0, size=size, target=code.target if code.target is None else code.target & 0xffff):
            found.append(raw)
    # The assembler picked the form with the register first, except when it compared bytes.
    reverse = -1 if code.name == 'cmp' and code.width == 1 else 1
    return tuple(sorted(found, key=lambda raw: (len(raw), [-reverse * value for value in raw])))
