from __future__ import annotations

from dataclasses import dataclass

from .atom_ir import Source


def classify_spans(raw: bytes, table: dict, report: dict) -> tuple[list[dict], list[dict]]:
    """Recognize bounded frames at known boundaries; leave arbitrary suffixes unknown."""
    classified, unknown = [], []

    def container(start: int, size: int, reachable: bool) -> None:
        payload = start + 3
        classified.append(dict(
            id=f"t{table['index']}+{start:#x}", table_index=table['index'],
            offset=start, rom_offset=table['offset'] + start, size=size,
            raw=raw[start:start + size].hex(), classification='process_ds_container',
            confidence='structural',
            evidence='0x7a followed by a little-endian u16 payload length within the span',
            reachable=reachable,
            reachability_scope='decoded entry only; alternate entries are not excluded',
            payload=dict(offset=payload, rom_offset=table['offset'] + payload,
                         size=size - 3, raw=raw[payload:start + size].hex(),
                         classification='unknown')))

    for instruction in report['instructions']:
        if instruction['name'] == 'PROCESS_DS':
            container(instruction['offset'], instruction['size'], True)
    uncovered = sorted({offset for span in report.get('uncovered_ranges', [])
                        for offset in range(max(6, span['offset']),
                                            min(len(raw), span['offset'] + span['size']))})
    runs = []
    for offset in uncovered:
        if runs and offset == runs[-1][1]:
            runs[-1][1] += 1
        else:
            runs.append([offset, offset + 1])
    for cursor, end in runs:
        while cursor + 3 <= end and raw[cursor] == 0x7a:
            size = 3 + int.from_bytes(raw[cursor + 1:cursor + 3], 'little')
            if cursor + size > end:
                break
            container(cursor, size, False)
            cursor += size
        if cursor < end:
            unknown.append(dict(offset=cursor, rom_offset=table['offset'] + cursor,
                                size=end - cursor, raw=raw[cursor:end].hex(),
                                classification='unknown'))
    return sorted(classified, key=lambda s: s['offset']), unknown


@dataclass(frozen=True)
class RomRead:
    source: Source
    source_sha256: str
    rom_offset: int
    size: int
    raw: str
    value: int
    containers: tuple[str, ...] = ()
    purpose: str = 'rom_read32le'
    claim: str = 'conditional-may-read'

    @property
    def source_key(self) -> str:
        return f't{self.source.table_index}+{self.source.table_offset:#x}'

    @property
    def key(self) -> str:
        return f'{self.source_key}:{self.purpose}:rom{self.rom_offset:#x}+{self.size}'


def merge_reads(*groups: tuple[RomRead, ...]) -> tuple[RomRead, ...]:
    if not any(groups):
        return ()
    return tuple(sorted({r for group in groups for r in group},
                        key=lambda r: (r.source.table_index, r.source.table_offset,
                                       r.rom_offset, r.size, r.purpose)))
