"""Typed, source-mapped semantic IR for ATOM command tables.

Expressions are pure. Every memory/hardware read is an explicit Operation, so
expression rewriting cannot accidentally duplicate a volatile access.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .atom_meaning import Meaning


@dataclass(frozen=True)
class Expr:
    kind: Literal['constant', 'variable', 'binary', 'unary', 'intrinsic', 'select']
    value: str | int
    args: tuple[Expr, ...] = ()
    bits: int = 32


# Leaves are immutable and repeat constantly, so equal ones share an object.
@lru_cache(maxsize=8192, typed=True)
def constant(value: int, bits: int = 32) -> Expr:
    return Expr('constant', value, bits=bits)


@lru_cache(maxsize=8192, typed=True)
def variable(name: str, bits: int = 32) -> Expr:
    return Expr('variable', name, bits=bits)


def binary(operator: str, left: Expr, right: Expr, bits: int = 32) -> Expr:
    return Expr('binary', operator, (left, right), bits)


def intrinsic(name: str, *args: Expr, bits: int = 32) -> Expr:
    return Expr('intrinsic', name, args, bits)


@dataclass(frozen=True)
class Source:
    table_index: int
    table_offset: int
    rom_offset: int
    size: int
    raw: str
    successors: tuple[int, ...]


@dataclass(frozen=True)
class Operation:
    kind: Literal['assign', 'read', 'write', 'call', 'effect', 'noop', 'unlifted']
    source: Source
    target: Expr | None = None
    value: Expr | None = None
    arguments: tuple[Expr, ...] = ()
    name: str = ''
    volatile: bool = False
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Terminator:
    kind: Literal['goto', 'branch', 'switch', 'return', 'invalid']
    targets: tuple[int, ...] = ()
    condition: Expr | None = None
    cases: tuple[tuple[int, int], ...] = ()
    source: Source | None = None


@dataclass
class BasicBlock:
    offset: int
    operations: list[Operation]
    terminator: Terminator
    instructions: tuple[Source, ...]


@dataclass
class Function:
    table: dict[str, Any]
    name: str
    workspace_dwords: int
    parameter_bytes: int
    blocks: list[BasicBlock]
    instructions: tuple[Source, ...]
    unknown_spans: list[dict[str, Any]]
    embedded_data: list[dict[str, Any]]
    errors: list[dict[str, Any]]
    unlifted: list[dict[str, Any]]
    alias_of: int | None = None
    coverage: dict[str, int] = field(default_factory=dict)
    classified_spans: list[dict[str, Any]] = field(default_factory=list)
    data_records: list[dict[str, Any]] | None = None  # None until atom_payload.resolve_data() runs.
    unread_spans: list[dict[str, Any]] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.errors and not self.unlifted


@dataclass
class Program:
    source_sha256: str
    functions: list[Function]
    call_graph: list[dict[str, Any]]
    aliases: list[dict[str, Any]]
    intrinsic_contract: list[str]
    symbolic_annotations: dict[str, Any]
    profile: dict[str, Any] | None = None
    schema: str = 'atombios-command-decompilation-v1'
    reference: str = 'Linux v6.12 amdgpu/atom.c and atom.h'
    coverage: dict[str, int] = field(default_factory=dict)
    meaning: Meaning | None = None
    invalid_tables: list[dict[str, Any]] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.invalid_tables and all(function.complete for function in self.functions)

    def to_dict(self) -> dict[str, Any]:
        result = asdict(replace(self, meaning=None))
        result['meaning'] = self.meaning.to_dict() if self.meaning is not None else None
        result['complete'] = self.complete
        for record, function in zip(result['functions'], self.functions):
            record['complete'] = function.complete
        return result
