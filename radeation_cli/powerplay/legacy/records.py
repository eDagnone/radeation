"""Packed thermal, dependency, voltage-limit, and leakage records."""
from collections.abc import Iterable, Sequence
from typing import TypeVar
from dataclasses import dataclass
from .binary import PowerPlayError, pack, read


@dataclass(frozen=True)
class RecordLayout:
    widths: tuple[int, ...]

    @property
    def size(self) -> int:
        return sum(self.widths)

    def decode(self, data: bytes | bytearray) -> list[list[int]]:
        if len(data) % self.size:
            raise PowerPlayError("Truncated record")
        records = []
        for start in range(0, len(data), self.size):
            record = []
            for width in self.widths:
                record.append(read(data, start, width))
                start += width
            records.append(record)
        return records

    def encode(self, records: Iterable[Sequence[int]]) -> bytes:
        output = bytearray()
        for record in records:
            if len(record) != len(self.widths):
                raise PowerPlayError("Incorrect record field count")
            for value, width in zip(record, self.widths):
                output.extend(pack(value, width))
        return bytes(output)


THERMAL = RecordLayout((1, 1, 1))
DEPENDENCY = RecordLayout((3, 2))
LIMIT = RecordLayout((3, 3, 2, 2))
class LeakageLayout(RecordLayout):
    def decode(self, data: bytes | bytearray) -> list[list[int]]:
        return [[voltage, leakage & 0xffffff] for voltage, leakage in super().decode(data)]

    def encode(self, records: Iterable[Sequence[int]]) -> bytes:
        output = bytearray(super().encode(records))
        for offset in range(5, len(output), 6):
            output[offset] = 0
        return bytes(output)


LEAKAGE = LeakageLayout((2, 4))


_Record = TypeVar("_Record")


def remove_records(records: Sequence[_Record], indices: list[int]) -> list[_Record]:
    if not isinstance(indices, list):
        raise PowerPlayError("Record indices must be a list")
    if any(type(i) is not int or not 0 <= i < len(records) for i in indices):
        raise PowerPlayError("Record index out of range")
    removed = set(indices)
    return [record for i, record in enumerate(records) if i not in removed]
