from __future__ import annotations

from dataclasses import dataclass

from .atom_disasm import decode_instruction
from .atom_ir import Source
from .binary import BiosError


def _stamp(raw: bytes) -> dict | None:
    """Decode the nine-byte note that X700 to X1950 BIOS tools append to a table they patched."""
    if len(raw) < 9 or raw[0] != 0xfd or not all(0x20 <= c < 0x7f for c in raw[1:5]):
        return None
    day, month, year = raw[5], raw[6], int.from_bytes(raw[7:9], 'little')
    if not (1 <= day <= 31 and 1 <= month <= 12 and 1990 <= year < 2040):
        return None
    return dict(tag=raw[1:5].decode('ascii').rstrip(), date=f'{year}-{month:02}-{day:02}')


def _dead_code(raw: bytes, start: int, end: int, resume: bool, *, partial: bool = False) -> list[dict]:
    """Decode one straight run of instructions up to a return, a jump, or code at `end`.

    A run that stops anywhere else counts only when `partial`.
    """
    instructions, cursor = [], start
    while cursor < end:
        try:
            instruction = decode_instruction(raw[:end], cursor)
        except BiosError:
            return instructions if partial else []
        if instruction['name'] == 'PROCESS_DS':
            return instructions if partial else []
        instructions.append(instruction)
        cursor += instruction['size']
        if instruction['name'] == 'EOT' or instruction.get('condition') == 'ALWAYS':
            return instructions
    return instructions if resume or partial else []


def _resynchronize(raw: bytes, start: int, end: int, resume: bool) -> list[dict]:
    """Decode the code after bytes that a damaged dump has zeroed or erased.

    A wrong start can decode a few instructions before it falls into step, so the
    result begins where the decodings from all nearby offsets agree.
    """
    def decode(cursor: int) -> list[dict]:
        run = _dead_code(raw, cursor, end, resume, partial=True) if raw[cursor] not in (0, 0xff) else []
        return run if len(run) >= 4 else []

    first = next((cursor for cursor in range(start, end) if decode(cursor)), end)
    runs = [run for cursor in range(first, min(first + 16, end)) if (run := decode(cursor))]
    if not runs:
        return []
    last = max(run[-1]['offset'] for run in runs)
    agreed = set.intersection(*({i['offset'] for i in run} for run in runs if run[-1]['offset'] == last))
    return [i for i in next(run for run in runs if run[-1]['offset'] == last) if i['offset'] >= min(agreed)]


# Passes over the dead code of a table before all that is left counts as unknown. Real tables need one or two.
_PASSES = 8


def classify_spans(raw: bytes, table: dict, report: dict) -> tuple[list[dict], list[dict]]:
    """Recognize bounded frames, patch stamps and dead code; leave arbitrary suffixes unknown."""
    classified, unknown = [], []

    def span(start: int, size: int, classification: str, evidence: str, **details) -> dict:
        record = dict(
            id=f"t{table['index']}+{start:#x}", table_index=table['index'],
            offset=start, rom_offset=table['offset'] + start, size=size,
            raw=raw[start:start + size].hex(), classification=classification,
            confidence='structural', evidence=evidence, reachable=False,
            reachability_scope='decoded entry only; alternate entries are not excluded', **details)
        classified.append(record)
        return record

    def container(start: int, size: int, reachable: bool = False, *, tail: bool = False) -> None:
        payload = start + 3
        span(start, size, 'process_ds_tail' if tail else 'process_ds_container',
             '0x7a followed by the little-endian u16 table size; data runs to the end of the table' if tail else
             '0x7a followed by a little-endian u16 payload length within the span',
             payload=dict(offset=payload, rom_offset=table['offset'] + payload,
                          size=size - 3, raw=raw[payload:start + size].hex(),
                          classification='unknown'))['reachable'] = reachable

    def unclaimed(start: int, end: int) -> None:
        unknown.append(dict(offset=start, rom_offset=table['offset'] + start,
                            size=end - start, raw=raw[start:end].hex(), classification='unknown'))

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
    boundaries = {instruction['offset'] for instruction in report['instructions']}
    failures = {error['offset'] for error in report.get('errors', [])}
    islands, damaged = [], set()  # damaged holds the starts of islands.
    for cursor, end in runs:
        broken = cursor in failures
        while cursor < end:
            size = 3 + int.from_bytes(raw[cursor + 1:cursor + 3], 'little') if raw[cursor] == 0x7a else 0
            if size and cursor + 3 <= end and cursor + size <= end:
                container(cursor, size)
            elif size == len(raw) + 3 and cursor + 3 < end == len(raw):
                size = end - cursor
                container(cursor, size, tail=True)
            elif stamp := _stamp(raw[cursor:end]):
                size = 9
                span(cursor, size, 'patch_stamp', '0xfd, a four-character tag, day, month and u16 year', stamp=stamp)
            elif code := (_dead_code(raw, cursor, end, end in boundaries)
                          or broken and _resynchronize(raw, cursor, end, end in boundaries)):
                if code[0]['offset'] > cursor:
                    unclaimed(cursor, code[0]['offset'])
                size = code[-1]['offset'] + code[-1]['size'] - cursor
                islands.append(code)
                if broken:
                    damaged.add(code[0]['offset'])
            else:
                unclaimed(cursor, end)
                break
            cursor += size
    # Dead code may branch only to instructions. Dropping one island can invalidate another.
    for attempt in range(_PASSES + 1):
        starts = boundaries | {i['offset'] for code in islands for i in code}
        # Around damage, a target can also be a lost instruction, but never the middle of a decoded one.
        lost = set(uncovered) - {offset for code in islands for i in code
                                 for offset in range(i['offset'], i['offset'] + i['size'])}
        sound = [code for code in islands if attempt < _PASSES and all(
            target in starts or code[0]['offset'] in damaged and target in lost for i in code for target in i['successors'])]
        if len(sound) == len(islands):
            break
        kept = {code[0]['offset'] for code in sound}
        for code in islands:
            if code[0]['offset'] not in kept:
                unclaimed(code[0]['offset'], code[-1]['offset'] + code[-1]['size'])
        islands = sound
    for code in islands:
        start = code[0]['offset']
        kind, evidence = (('resynchronized_code', 'first bytes that decode after damaged ones; branches only to instructions')
                          if start in damaged else
                          ('unreachable_code', 'follows a return or jump; decodes completely; branches only to instructions'))
        span(start, code[-1]['offset'] + code[-1]['size'] - start, kind, evidence, instructions=code)
    return sorted(classified, key=lambda s: s['offset']), sorted(unknown, key=lambda s: s['offset'])


CODE_SPANS = 'unreachable_code', 'resynchronized_code'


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
