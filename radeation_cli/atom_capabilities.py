"""Typed instruction/CFG contracts with fixed local sites, relocatable in ROM.

Local instruction layout remains exact because prediction events cite those sites.
Branch targets are also normalized by instruction identity. Only unreachable
trailing bytes and the command table ROM location may vary.
"""
from dataclasses import dataclass
from pathlib import Path
from functools import lru_cache
from hashlib import sha256
import json

from .atom_disasm import disassemble_table
from .binary import BiosError


@dataclass(frozen=True)
class ConsumerMatch:
    table: int
    status: str
    variant: str | None
    instruction_offsets: tuple[int, ...]
    reason: str


@dataclass(frozen=True)
class SchemaEvidence:
    descriptor: str
    rom_offset: int
    size: int
    sha256: str
    fields_json: str


@dataclass(frozen=True)
class Capability:
    name: str
    status: str
    variant: str | None
    dependencies: tuple[str, ...]
    evidence: tuple[ConsumerMatch, ...]
    reason: str
    schema_evidence: tuple[SchemaEvidence, ...] = ()


def semantic_template(raw):
    decoded = disassemble_table(raw)
    if decoded['errors']:
        raise BiosError('reachable command decoding failed')
    instructions = decoded['instructions']
    identities = {i['offset']: n for n, i in enumerate(instructions)}
    def target(offset):
        if offset not in identities:
            raise BiosError('branch does not name an instruction boundary')
        return identities[offset]
    records = []
    for i in instructions:
        item = dict(offset=i['offset'], size=i['size'], name=i['name'], opcode=i['opcode'], operands=[
            {k: a[k] for k in ('space', 'value', 'bits', 'low')} for a in i['operands']],
            successors=[target(t) for t in i['successors']])
        if 'condition' in i:
            item['condition'] = i['condition']
        if 'target' in i:
            item['target'] = target(i['target'])
        if 'cases' in i:
            item['cases'] = [dict(value=c['value'], target=target(c['target'])) for c in i['cases']]
        if 'payload' in i:
            p = i['payload']
            item['payload'] = raw[p['offset']:p['offset'] + p['size']].hex()
        records.append(item)
    return dict(header=list(raw[2:6]), instructions=records), tuple(identities)


@lru_cache(maxsize=1)
def templates():
    return json.loads(Path(__file__).with_name("atom_consumer_templates.json").read_text())


@lru_cache(maxsize=256)
def recognize(table, raw):
    try:
        actual, offsets = semantic_template(raw)
    except BiosError as error:
        return ConsumerMatch(table, 'invalid', None, (), str(error))
    for item in templates().get(str(table), []):
        if actual == item['semantics']:
            return ConsumerMatch(table, 'supported', item['variant'], offsets,
                                 'exact typed operands, metadata, local instruction layout and normalized reachable CFG')
    return ConsumerMatch(table, 'unsupported', None, offsets, 'no audited semantic template matches')


def capability(report, name):
    return next((c for c in report.capabilities if c.name == name), None)


def supported(report, name):
    item = capability(report, name)
    return item is not None and item.status == 'supported'


def require(report, name):
    item = capability(report, name)
    if item is None or item.status != 'supported':
        raise ValueError(f'{name} capability is unavailable: {item.reason if item else "absent"}')
    for source in item.schema_evidence:
        descriptors = [d for d in report.descriptors if d.id == source.descriptor]
        if len(descriptors) != 1:
            raise ValueError(f'{name} schema source is missing or duplicated')
        descriptor = descriptors[0]
        raw = bytes.fromhex(descriptor.source.raw)
        if ((descriptor.source.rom_offset, descriptor.source.size, descriptor.source.sha256) !=
                (source.rom_offset, source.size, source.sha256) or len(raw) != source.size or
                sha256(raw).hexdigest() != source.sha256 or
                json.dumps(descriptor.fields, sort_keys=True, separators=(',', ':')) != source.fields_json):
            raise ValueError(f'{name} schema source bytes/hash or decoded fields differ from evidence')
    for dependency in item.dependencies:
        require(report, dependency)
    for evidence in item.evidence:
        source = next((c.command for c in report.consumers if c.table == evidence.table), None)
        if source is None:
            raise ValueError(f'{name} has no command source evidence')
        raw = bytes.fromhex(source.raw)
        if len(raw) != source.size or sha256(raw).hexdigest() != source.sha256:
            raise ValueError(f'{name} command source bytes/hash do not match')
        actual = recognize(evidence.table, raw)
        if actual != evidence:
            raise ValueError(f'{name} command source does not match capability evidence')
    return item
