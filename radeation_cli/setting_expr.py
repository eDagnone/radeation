"""Pure expressions for independent ROM-setting predictions, with unknown bits.

This evaluator has no command operations, execution context, or hardware IO.
The supplied binding map is the only source of parameter or volatile-read values.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from .atom_ir import Expr, binary, constant, intrinsic

if TYPE_CHECKING:
    from .atom_descriptors import RawRange

MASK = 0xffffffff


def op(operator: str, left: Expr, right: Expr | int) -> Expr:
    return binary(operator, left, right if isinstance(right, Expr) else constant(right))


def low(expression: Expr, mask: int = 0xffffff) -> Expr:
    return op('&', expression, mask)


def choose(condition: Expr, yes: Expr, no: Expr) -> Expr:
    return Expr('select', '', (condition, yes, no))


def rom_word(source: RawRange) -> Expr:
    return intrinsic('rom_u32', constant(source.rom_offset),
                     constant(int.from_bytes(bytes.fromhex(source.raw), 'little')))


def evaluate(expression: Expr, bindings: Mapping[str, int] | None = None) -> tuple[int, int]:
    """Return (known mask, known value); never fill an unknown bit with evidence."""
    bindings = {} if bindings is None else bindings
    width = (1 << expression.bits) - 1
    if expression.kind == 'constant':
        return width, int(expression.value) & width
    if expression.kind == 'variable':
        value = bindings.get(expression.value)
        return (0, 0) if value is None else (width, value & width)
    if expression.kind == 'intrinsic' and expression.value == 'rom_u32':
        return evaluate(expression.args[1], bindings)
    args = [evaluate(arg, bindings) for arg in expression.args]
    if expression.kind == 'select':
        (ck, cv), (ak, av), (bk, bv) = args
        if ck == (1 << expression.args[0].bits) - 1:
            return (ak, av) if cv else (bk, bv)
        known = ak & bk & ~(av ^ bv) & width
        return known, av & known
    if expression.kind != 'binary' or len(args) != 2:
        raise ValueError(f'unsupported setting expression {expression.kind}/{expression.value}')
    (ak, av), (bk, bv) = args
    operator = expression.value
    if operator == '&':
        known = (ak & bk) | (ak & ~av) | (bk & ~bv)
        value = av & bv
    elif operator == '|':
        known = (ak & bk) | (ak & av) | (bk & bv)
        value = av | bv
    elif operator in ('<<', '>>') and bk == MASK:
        if not 0 <= bv < 32:
            raise ValueError('setting expression has an undefined shift')
        if operator == '<<':
            known, value = (ak << bv) | ((1 << bv) - 1), av << bv
        else:
            known, value = (ak >> bv) | (MASK ^ (MASK >> bv)), av >> bv
    elif ak == MASK and bk == MASK:
        if operator == '+': value = av + bv
        elif operator == '-': value = av - bv
        elif operator == '*': value = av * bv
        elif operator == '/': value = av // bv if bv else 0
        elif operator == '%': value = av % bv if bv else 0
        elif operator == '==': value = int(av == bv)
        elif operator == '>': value = int(av > bv)
        elif operator == '<': value = int(av < bv)
        else: raise ValueError(f'unsupported setting operator {operator}')
        known = MASK
    else:
        return 0, 0
    return known & width, value & known & width


def render(expression: Expr) -> str:
    if expression.kind == 'constant': return hex(expression.value)
    if expression.kind == 'variable': return str(expression.value)
    if expression.kind == 'intrinsic' and expression.value == 'rom_u32':
        return f'ROM32[{expression.args[0].value:#x}]={expression.args[1].value:#x}'
    if expression.kind == 'select':
        return '(' + render(expression.args[0]) + ' ? ' + render(expression.args[1]) + ' : ' + render(expression.args[2]) + ')'
    return '(' + render(expression.args[0]) + ' ' + str(expression.value) + ' ' + render(expression.args[1]) + ')'


def variables(expression: Expr) -> tuple[str, ...]:
    if expression.kind == 'variable': return (str(expression.value),)
    return tuple(dict.fromkeys(name for arg in expression.args for name in variables(arg)))
