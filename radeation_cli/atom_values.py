"""Finite 32-bit known-bit domain with bounded explanatory expressions."""
from __future__ import annotations

from dataclasses import dataclass

MASK = 0xffffffff


def expression(text: str) -> str:
    return text if len(text) <= 220 else 'unknown(expression bound)'


@dataclass(frozen=True)
class BitValue:
    known_mask: int = 0
    known_value: int = 0
    expression: str = 'unknown'

    def __post_init__(self) -> None:
        object.__setattr__(self, 'known_mask', self.known_mask & MASK)
        object.__setattr__(self, 'known_value', self.known_value & self.known_mask & MASK)
        object.__setattr__(self, 'expression', expression(self.expression))

    @classmethod
    def constant(cls, value: int) -> BitValue:
        return cls(MASK, value, hex(value & MASK))

    @classmethod
    def unknown(cls, label: str = 'unknown') -> BitValue:
        return cls(0, 0, label)

    @property
    def integer(self) -> int | None:
        return self.known_value if self.known_mask == MASK else None

    def json(self) -> dict:
        return dict(known_mask=self.known_mask, known_value=self.known_value,
                    constant=self.integer, expression=self.expression)

    def join(self, other: BitValue) -> BitValue:
        if self == other:
            return self
        mask = self.known_mask & other.known_mask & ~(self.known_value ^ other.known_value)
        value = self.known_value & mask
        if mask == MASK:
            return self.constant(value)
        return BitValue(mask, value, 'unknown(join)')

    def binary(self, op: str, other: BitValue) -> BitValue:
        a, b = self.integer, other.integer
        if ((b == MASK and op == '&')
                or (b == 0 and op in ('|', '^', '+', '-', '<<', '>>'))
                or (b == 1 and op == '*')):
            return self
        if (b == 0 and op in ('&', '*')) or (a == 0 and op in ('&', '*')):
            return self.constant(0)
        if a is not None and b is not None:
            if op in ('<<', '>>') and b >= 32:
                return self.unknown('undefined C shift count')
            result = {'&': lambda: a & b, '|': lambda: a | b, '^': lambda: a ^ b,
                      '+': lambda: a + b, '-': lambda: a - b, '*': lambda: a * b,
                      '/': lambda: a // b if b else 0, '%': lambda: a % b if b else 0,
                      '<<': lambda: a << b, '>>': lambda: a >> b}[op]()
            return self.constant(result)
        av, bv, am, bm = self.known_value, other.known_value, self.known_mask, other.known_mask
        if op == '&':
            ones = av & bv
            zeros = (am & ~av) | (bm & ~bv)
            mask, value = ones | zeros, ones
        elif op == '|':
            ones = av | bv
            zeros = (am & ~av) & (bm & ~bv)
            mask, value = ones | zeros, ones
        elif op == '^':
            mask, value = am & bm, av ^ bv
        elif op in ('<<', '>>') and b is not None and b < 32:
            if op == '<<':
                mask, value = (am << b) | ((1 << b) - 1), av << b
            else:
                mask, value = (am >> b) | (MASK ^ (MASK >> b)), av >> b
        else:
            mask, value = 0, 0
        if mask & MASK == MASK:
            return self.constant(value)
        return BitValue(mask, value, f'({self.expression} {op} {other.expression})')

    def extract(self, low: int, bits: int) -> BitValue:
        if low == 0 and bits == 32:
            return self
        return self.binary('>>', self.constant(low)).binary('&', self.constant((1 << bits) - 1))

    def replace(self, low: int, bits: int, value: BitValue) -> BitValue:
        if low == 0 and bits == 32:
            return value
        mask = ((1 << bits) - 1) << low
        return self.binary('&', self.constant(~mask)).binary('|', value.binary('<<', self.constant(low)).binary('&', self.constant(mask)))

    def zero(self) -> bool | None:
        if self.known_value:
            return False
        return True if self.integer == 0 else None
