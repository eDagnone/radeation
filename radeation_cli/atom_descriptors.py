"""Evidence-bounded descriptors and entry contracts for observed ATOM consumers.

These records describe ROM bytes and interpreter preconditions. They do not
certify a register value, module, or configuration for physical hardware.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
import json
from typing import Any

from .binary import BiosError, Image
from .atom_capabilities import Capability, ConsumerMatch, SchemaEvidence, recognize, supported


# Original Hawaii command hashes retained as historical evidence. Recognition
# uses independent typed instruction/CFG templates, not these hashes.
CONSUMER_SHA256 = {
    0: '315fe7c4256d5dc9a762ab8482030825930ee5e7915d82b0edc0460124167fd0',
    5: '16ceadea5558b14a4ad14199a574a70c5d8bc0b21801254380a42326ad88d2d5',
    18: 'b39f399be80ad82242e6acc18f7858e5724887ce11bff220d291e25018c54655',
    27: '195da8c143bb80d0f74c1cfb6f62c239aadcbebc19144f890de4e29c0c088725',
    30: 'ea48d70bf6fd633fea678edac29be0c6d75aac8deff6b68f1f1a1856d15bbd01',
    38: 'b4ebdf1a67a4bffb78b7f8bb4afc19e8405ed0bf17eee49ffabcaf4af9f96f61',
    47: 'db8a638d9b00afe1ed57b8942d7b1aaef61ca43513956054e44e7ebc87e193c0',
    62: '7b00f8d325a1156e85cbddf226e932bab31e4be7ff67b753caf3a744d2686203',
    63: 'f60493f820c417dd40c99e617f8e6c28f941d0f7d77639e320f151863964a28c',
    69: '448a6efff03bffc0769ddd58c4515d0a747f08ae572767f05a3fe133dd094a86',
}
REFERENCE = 'Linux v6.12 amdgpu/atombios.h'


@dataclass(frozen=True)
class RawRange:
    rom_offset: int
    size: int
    raw: str
    sha256: str


@dataclass(frozen=True)
class ConsumerEvidence:
    table: int
    table_offsets: tuple[int, ...]
    command: RawRange
    claim: str


@dataclass(frozen=True)
class DecodedDescriptor:
    id: str
    kind: str
    source: RawRange
    schema: str
    fields: dict[str, Any]
    consumers: tuple[ConsumerEvidence, ...]
    confidence: str = 'bounded-schema; consumer support recorded independently'
    unknown_ranges: tuple[RawRange, ...] = ()


@dataclass(frozen=True)
class EntryRequirement:
    id: str
    table: int
    condition: str
    evidence: tuple[ConsumerEvidence, ...]
    scope: str = 'interpreter-input; hardware support unverified'


@dataclass(frozen=True)
class InputAssessment:
    classification: str
    findings: tuple[dict, ...]
    scope: str = 'observed IR execution and ROM descriptors, not physical hardware'
    hardware_support: str = 'unverified'


@dataclass(frozen=True)
class StopReason:
    kind: str
    diagnostic: str | None
    last_visit: dict | None


def stop_reason(result) -> StopReason:
    kind = {'complete': 'complete', 'undefined-behavior': 'reference-undefined-behavior',
            'truncated': 'execution-limit'}.get(result.classification, 'execution-error')
    return StopReason(kind, result.error, result.visits[-1] if result.visits else None)


@dataclass
class DescriptorReport:
    source_sha256: str
    applicability: str
    descriptors: list[DecodedDescriptor] = field(default_factory=list)
    requirements: list[EntryRequirement] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    consumers: list[ConsumerEvidence] = field(default_factory=list)
    schema: str = 'atombios-descriptors-v1'
    pci_vendor_id: int | None = None
    pci_device_id: int | None = None
    capabilities: tuple[Capability, ...] = ()
    consumer_matches: tuple[ConsumerMatch, ...] = ()
    indirect_source: RawRange | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def decode_descriptors(data: bytes) -> DescriptorReport:
    report = DescriptorReport(sha256(data).hexdigest(), 'unsupported-consumer')
    try:
        image = Image(data)
        report.pci_vendor_id = image.u16(image.pcir + 4)
        report.pci_device_id = image.u16(image.pcir + 6)
    except BiosError as error:
        report.applicability = 'invalid-rom'
        report.diagnostics.append(str(error))
        return report

    def span(offset: int, size: int) -> RawRange:
        raw = image.span(offset, size)
        return RawRange(offset, size, raw.hex(), sha256(raw).hexdigest())

    commands, matches = {}, {}
    for index in (*CONSUMER_SHA256, 11, 31, 48, 59):
        try:
            table = image.table('command', index)
            source = span(table['offset'], table['size'])
            commands[index] = source
            matches[index] = recognize(index, bytes.fromhex(source.raw))
        except BiosError as error:
            matches[index] = ConsumerMatch(index, 'unsupported', None, (), str(error))
    report.consumer_matches = tuple(matches.values())
    try:
        indirect = image.table("data", 23)
        report.indirect_source = span(indirect["offset"], indirect["size"])
    except BiosError:
        pass

    def finish() -> DescriptorReport:
        descriptors = {d.id: d for d in report.descriptors}
        caps = []
        def add(name: str, tables: tuple[int, ...] = (), dependencies: tuple[str, ...] = (),
                valid: bool = True, reason: str = '', schemas: tuple[DecodedDescriptor, ...] = (),
                unavailable_status: str = 'invalid') -> None:
            evidence = tuple(matches[t] for t in tables)
            deps = [next(c for c in caps if c.name == n) for n in dependencies]
            status = (unavailable_status if not valid else 'invalid' if any(m.status == 'invalid' for m in evidence) or
                      any(c.status == 'invalid' for c in deps) else 'supported' if
                      all(m.status == 'supported' for m in evidence) and
                      all(c.status == 'supported' for c in deps) else 'unsupported')
            variant = next((m.variant for m in evidence if m.variant), None)
            failures = ([f'command {m.table}: {m.reason}' for m in evidence if m.status != 'supported'] +
                        [f'dependency {c.name} is {c.status}' for c in deps if c.status != 'supported'] +
                        ([f'{name}: required schema or consumed prefix is unavailable'] if not valid else []))
            caps.append(Capability(name, status, variant, dependencies, evidence,
                reason or ('audited dependencies satisfied' if status == 'supported' else '; '.join(failures)),
                tuple(SchemaEvidence(d.id, d.source.rom_offset, d.source.size, d.source.sha256,
                    json.dumps(d.fields, sort_keys=True, separators=(',', ':'))) for d in schemas)))
        add('vram-schema', valid='vram-header' in descriptors,
            schemas=tuple(d for d in report.descriptors if d.kind in ('vram-header', 'vram-module')))
        add('module-traversal', (62,), ('vram-schema',),
            valid=any(d.kind == 'vram-module' for d in report.descriptors))
        add('table18', (18,))
        for name in ('memory-adjust', 'memory-clock-patch', 'memory-per-tile'):
            add(name + '-schema', valid=name in descriptors,
                schemas=(descriptors[name],) if name in descriptors else (),
                unavailable_status='invalid' if any(d.startswith(name + ':') for d in report.diagnostics) else 'unsupported')
            add(name, dependencies=('table18', name + '-schema'))
        add('table30-transport', (30,), ('module-traversal', 'memory-adjust'))
        add('table31-transport', (31,), ('module-traversal', 'memory-per-tile'),
            valid='vram-header' in descriptors and descriptors['vram-header'].fields['module_version'] == 8)
        clock = descriptors.get('memory-clock-patch')
        record_bytes = clock.fields['data_record_size'] if clock else 0
        add('table63-mode01', (63,), ('memory-clock-patch',),
            valid=record_bytes >= (4 if matches[63].variant == 'tonga' else 44))
        add('table38', (38,))
        from .atom_clock_routines import return_rows, indirect_methods
        row_error = ''
        if matches[48].status == 'supported' and matches[48].variant != 'tahiti':
            try:
                return_rows(commands[48])
            except ValueError as error:
                row_error = str(error)
        add('table48-return', (48,), valid=not row_error, reason=row_error,
            unavailable_status='unsupported')
        add('table59', (59,))
        iio_error = ''
        if matches[63].variant in ('hawaii', 'tonga') and report.indirect_source is not None:
            try:
                indirect_methods(report.indirect_source)
            except ValueError as error:
                iio_error = str(error)
        add('table63-mode3', (63,), ('table59',),
            valid=matches[63].variant in ('hawaii', 'tonga') and report.indirect_source is not None and not iio_error,
            reason=iio_error, unavailable_status='unsupported')
        report.diagnostics.extend(f'{name}: {reason}' for name, reason in
                                  (('table48-return', row_error), ('table63-mode3', iio_error)) if reason)
        add('table63-mode2', (63,), ('memory-clock-patch', 'table38'), valid=record_bytes >= 52)
        add('root-transport', (0, 5, 11))
        add('module-shift', (30,), ('module-traversal',),
            valid=matches[30].variant == 'hawaii' and
                  all(d.fields.get('module_version') == 7 for d in report.descriptors if d.kind == 'vram-module'),
            unavailable_status='unsupported')
        add('profiling', (27, 69), valid='profile-header' in descriptors,
            schemas=tuple(d for d in report.descriptors if d.kind.startswith('profiling-')),
            unavailable_status='unsupported' if any(d.startswith(('unsupported ASIC_ProfilingInfo', 'data table 31 is absent')) for d in report.diagnostics) else 'invalid')
        add('efuse-shifts', (69,))
        add('signed-mask-shift', (47,))
        report.capabilities = tuple(caps)
        required = {'module-ordinal':'module-traversal', 'module-shift':'module-shift',
                    'caller-data-block':'table18', 'profile-selector':'profiling',
                    'efuse-shifts':'efuse-shifts', 'signed-mask-shift':'signed-mask-shift'}
        report.requirements = [r for r in report.requirements if supported(report, required[r.id])]
        report.descriptors = [replace(d, consumers=tuple(c for c in d.consumers if matches[c.table].status == 'supported')) for d in report.descriptors]
        report.applicability = ('supported' if all(supported(report, n) for n in ('memory-adjust', 'memory-clock-patch'))
                                else 'unsupported-descriptor' if any(c.status == 'invalid' for c in caps[:7])
                                else 'unsupported-consumer')
        return report

    def consumer(table: int, offsets: Iterable[int], claim: str) -> ConsumerEvidence:
        if table == 30 and matches[30].variant == 'tonga':
            offsets = (9, 0xb8, 0xbb, 0xc0, 0xc2, 0xc7)
            claim = 'table62 module pointer; PS0=module[0x16]<<24 (tuning set ID); data28+u16(+4); calls table18'
        elif table == 30 and matches[30].variant == 'tahiti':
            offsets = (0x22, 0x29, 0x2e, 0x30, 0x35)
            claim = 'PS0=0xffffff | MMIO[0x5cd].byte2<<24; data28+u16(+4); calls table18; no module shift contract'
        elif table == 63 and matches[63].variant == 'tonga':
            offsets = (0x1e, 0x23, 0x27, 0x2b, 0x30, 0x32, 0x38, 0x3e, 0x44, 0x4b, 0x50, 0x54, 0x5f, 0xc6, 0xf0)
            claim = 'mode0/1 programs table18 then updates aab/a83 from fresh a81 reads and restores saved a2f bit29; mode2 queries table18 and converts record+44/+48 with nine table38 calls'
        source = commands.get(table, RawRange(0, 0, '', sha256(b'').hexdigest()))
        record = ConsumerEvidence(table, tuple(offsets), source, claim)
        if matches[table].status == 'supported':
            report.consumers.append(record)
        return record

    consumer(0, (0x81, 0x85, 0x89),
        'all calls pass PS+2 and local PS writes target PS2; root PS1 is preserved; '
        'PS2=PS1, PS2.byte3 |= 8, then table11 receives PS+2')
    for table in (5, 11, 48, 59):
        consumer(table, matches[table].instruction_offsets, 'complete typed routine and CFG for root caller transport')
    module_consumer = consumer(62, (9, 11, 16, 32),
        'data28+20; MMIO[0x5cd] bits16..23 select ordinal; stride is module u16+4')
    shift_consumer = consumer(30, (0xac, 0xb1, 0xb6),
        'u8(module[23]-module[29]) is an unmasked unsigned 32-bit shift count')
    caller_consumer = consumer(30, (0x22, 0x29, 0x2e, 0x30, 0x35),
        'PS0=0x00ffffff | (MMIO[0x5cd].byte2 << 24); data_block=data28+u16(data28+4); calls table18')
    init_consumer = consumer(18, (0x15, 0x1a, 0x1f, 0x24, 0x2c, 0x3b, 0x49, 0x5b, 0x75, 0x7a, 0x82,
                                 0x8b, 0x9a, 0xad, 0xd1, 0xda, 0xf0, 0xfe, 0x104),
        'two u16 lengths, three-byte register indices terminated by 0xffff, strided data blocks terminated by zero key; '
        'control low6=5 advances four bytes, low6=6 repeats the current value, other controls advance low5 bytes; '
        'bit7 skips the read only for the other controls; each value read consumes four bytes')
    clock_consumer = consumer(63, (0x1b, 0x20, 0x24, 0x26, 0x2b, 0x34, 0x40, 0x49,
                                  0x52, 0x58, 0x5e, 0x64, 0x6a, 0x70, 0x76, 0x7c, 0x82, 0x88, 0x8e),
        'queries table18 using module MMIO[0x5cd].byte2 and data28+u16(data28+6); '
        'mode0/1 consumes selected record+4..40 as direct and masked MMIO writes; '
        'final two updates read volatile MMIO[0xa81], not a cached payload word; '
        'mode2 consumes bytes of record+44/+48 via nine calls to table38, updates 0x9dd/0x9de, '
        'subtracts 0x10101 from a fresh 0x9de read and clamps/scales the last result into 0xa02')
    consumer(31, (0xc2, 0xee, 0xf3, 0xf7, 0xfa, 0xfe, 0x102, 0x106, 0x108, 0x10d, 0x13d, 0x141, 0x145),
        'Tonga mode8: module tuning byte times six plus tile ordinal selects the per-tile block; six loop iterations from entry low16=8')
    consumer(38, (6, 0xa, 0xd, 0x11, 0x16, 0x19, 0x1d),
        'PS0.byte3 = low8(u32(low24(PS0) * PS0.byte3) / low24(ROM32[data_block])); '
        'zero divisor yields zero; low24 PS0 is preserved')
    profile_consumer = consumer(27, (6, 8, 0xd, 0x42, 0x47, 0x50, 0x55),
        'data31 + 12*(PS0 & 0xffff) + 36; request, encoding range, minimum/average; calls table69')
    efuse_consumer = consumer(69, (0xc, 0x13, 0x17, 0x22, 0x33, 0x37, 0x43, 0x59),
        'PS0 low16 is efuse index; byte2 is shift LSB; byte3 is length; length31 has signed-shift UB')
    mask_consumer = consumer(47, (9, 0xe, 0x12),
        'MMIO[0xaf0] low byte feeds Linux signed expression 1 << shift; defined only for 0..30')
    report.requirements = [
        EntryRequirement('module-ordinal', 62, 'MMIO[0x5cd].byte2 must name a decoded module ordinal', (module_consumer,)),
        EntryRequirement('module-shift', 30, 'u8(module[23]-module[29]) < 32', (shift_consumer,)),
        EntryRequirement('caller-data-block', 18, 'ctx.data_block must identify a decoded ATOM_INIT_REG_BLOCK even for pointer queries: length reads and key scans precede the PS0 bit31 test; caller supplies selection and register context', (caller_consumer, init_consumer)),
        EntryRequirement('profile-selector', 27, 'PS0 low16 selects one of the five schema-declared profiling records', (profile_consumer,)),
        EntryRequirement('efuse-shifts', 69, 'LSB < 32, length != 31, and crossing read must not shift by 32; meaningful field widths are 1..32', (efuse_consumer,)),
        EntryRequirement('signed-mask-shift', 47, 'MMIO[0xaf0] low byte <= 30 for reference-defined signed mask construction', (mask_consumer,)),
    ]

    def within(table: dict, offset: int, size: int) -> RawRange:
        if offset < table['offset'] or offset + size > table['offset'] + table['size']:
            raise BiosError(f'descriptor range {offset:#x}+{size:#x} exceeds data table {table["index"]}')
        return span(offset, size)

    try:
        vram = image.table('data', 28)
        base = vram['offset']
        if (vram['format'], vram['revision']) not in ((2, 1), (2, 2)):
            raise BiosError('unsupported VRAM_Info schema; expected 2.1 or 2.2')
        header = within(vram, base, 20)
        version = 7 if vram['revision'] == 1 else 8
        if data[base + 18] != version:
            raise BiosError('VRAM module version does not match header schema')
        count, cursor = data[base + 16], base + 20
        report.descriptors.append(DecodedDescriptor('vram-header', 'vram-header', header,
            REFERENCE + f': ATOM_VRAM_INFO_HEADER_V2_{vram["revision"]}',
            dict(module_count=count, module_version=version, first_module_offset=cursor), (module_consumer,)))
        boundary_fields = (4, 6, 8) if version == 7 else (4, 6, 8, 10, 12)
        block_offsets = [base + image.u16(base + field) for field in boundary_fields
                         if image.u16(base + field)]
        if any(p < base + 20 or p >= base + vram['size'] for p in block_offsets):
            raise BiosError('VRAM subtable offset exceeds header bounds')
        module_end = min([base + vram['size'], *block_offsets])
        module_table = dict(vram, size=module_end - base)
        for ordinal in range(count):
            # V8's fixed struct prefix ends at byte44; the part-number suffix
            # varies in the supplied length-delimited modules (45 and56 bytes).
            minimum = 33 if version == 7 else 44
            within(module_table, cursor, minimum)
            size = image.u16(cursor + 4)
            if size < minimum:
                raise BiosError('VRAM module is shorter than its schema prefix')
            raw = within(module_table, cursor, size)
            fields = dict(ordinal=ordinal, module_size=size, module_version=version,
                ext_memory_id=data[cursor + 10], memory_type=data[cursor + 11],
                channel_count=data[cursor + 12], channel_width=data[cursor + 13])
            if version == 7:
                fields['seq_setting_relative_offset'] = image.u16(cursor + 21)
                if matches[30].variant == 'hawaii':
                    fields.update(shift_minuend=data[cursor + 23], shift_subtrahend=data[cursor + 29],
                        shift_count=(data[cursor + 23] - data[cursor + 29]) & 255)
            else:
                fields['tuning_set_id'] = data[cursor + 0x16]
            report.descriptors.append(DecodedDescriptor(f'module-{ordinal}', 'vram-module', raw,
                REFERENCE + f': ATOM_VRAM_MODULE_V{version} (length-delimited ROM variant)', fields,
                tuple(c for c in (module_consumer, shift_consumer) if matches[c.table].status == 'supported' and (c.table != 30 or version == 7 and matches[30].variant == 'hawaii')),
                unknown_ranges=(span(cursor, 4), span(cursor + 6, 4),
                    *((span(cursor + 14, 8), span(cursor + 23, size - 23)) if version == 8 else
                      (span(cursor + 14, 7), span(cursor + 24, 5), span(cursor + 30, size - 30))
                      if matches[30].variant == 'hawaii' else
                      (span(cursor + 14, 7), span(cursor + 23, size - 23))))))
            cursor += size
        blocks_to_decode = [(4, 'memory-adjust'), (6, 'memory-clock-patch')]
        if version == 8:
            blocks_to_decode.append((8, 'memory-per-tile'))
        for header_offset, name in blocks_to_decode:
            try:
                relative = image.u16(base + header_offset)
                if not relative:
                    continue
                start = base + relative
                if start < cursor:
                    raise BiosError('initialization block overlaps the module records')
                end = min([base + vram['size'], *[p for p in block_offsets if p > start]])
                block = dict(vram, offset=start, size=end - start)
                within(block, start, 4)
                index_size, record_size = image.u16(start), image.u16(start + 2)
                if index_size < 3 or index_size % 3 or record_size < 4 or record_size % 4:
                    raise BiosError('invalid ATOM_INIT_REG_BLOCK lengths')
                within(block, start + 4, index_size)
                entries = [dict(register=image.u16(p), data_offset=data[p + 2])
                           for p in range(start + 4, start + 4 + index_size, 3)]
                if entries[-1]['register'] != 0xffff or any(e['register'] == 0xffff for e in entries[:-1]):
                    raise BiosError('invalid register index terminator')
                data_cursor, required_bytes = 0, 4
                for entry in entries[:-1]:
                    control = entry['data_offset']
                    mode = control & 0x3f
                    if mode == 5:
                        data_cursor += 4
                    elif mode != 6:
                        data_cursor += control & 0x1f
                    if mode in (5, 6) or not control & 0x80:
                        required_bytes = max(required_bytes, data_cursor + 4)
                if required_bytes > record_size:
                    raise BiosError('register index program reads outside its setting record')
                records, position = [], start + 4 + index_size
                while True:
                    within(block, position, 4)
                    key = int.from_bytes(data[position:position + 4], 'little')
                    if key == 0:
                        if not records:
                            raise BiosError('empty register data list has no preceding fallback record')
                        terminator = position
                        break
                    raw = within(block, position, record_size)
                    records.append(dict(source=asdict(raw), selection=key, module_id=key >> 24,
                                        clock_range=key & 0xffffff,
                                        unknown_payload=asdict(span(position + 4, record_size - 4))))
                    position += record_size
                report.descriptors.append(DecodedDescriptor(name, 'init-register-block',
                    span(start, terminator + 4 - start), REFERENCE + ': ATOM_INIT_REG_BLOCK / ATOM_MEMORY_SETTING_DATA_BLOCK',
                    dict(header_offset=header_offset, index_table_size=index_size, data_record_size=record_size,
                         required_data_bytes=required_bytes,
                         register_indices=entries, data_records=records, terminator_offset=terminator,
                         selection_fallback='table18 returns the preceding record at zero key, even if no module ID matched'),
                    tuple(c for c in report.consumers if c.table in (18, 31 if name == 'memory-per-tile' else 63 if name == 'memory-clock-patch' else 30)), unknown_ranges=()))

            except BiosError as error:
                report.diagnostics.append(f'{name}: {error}')

    except BiosError as error:
        report.diagnostics.append(str(error))
        report.descriptors.clear()

    try:
        profile = image.table('data', 31)
        if (profile['format'], profile['revision']) != (3, 1):
            raise BiosError('unsupported ASIC_ProfilingInfo schema; expected 3.1')
        within(profile, profile['offset'], 148)
        report.descriptors.append(DecodedDescriptor('profile-header', 'profiling-header',
            span(profile['offset'], profile['size']), REFERENCE + ': ATOM_ASIC_PROFILING_INFO_V3_1',
            dict(record_count=5, record_size=12, first_record_relative_offset=36), (profile_consumer,),
            unknown_ranges=(span(profile['offset'] + 4, 32), span(profile['offset'] + 96, profile['size'] - 96))))
        start = profile['offset'] + 4 + 8 * 4
        for selector, name in enumerate(('sCACm', 'sCACb', 'sKt_b', 'sKv_m', 'sKv_b')):
            position = start + selector * 12
            raw = within(profile, position, 12)
            packed = int.from_bytes(data[position:position + 4], 'little')
            report.descriptors.append(DecodedDescriptor(f'profile-{selector}', 'profiling-record', raw,
                REFERENCE + ': ATOM_ASIC_PROFILING_INFO_V3_1.' + name,
                dict(selector=selector, name=name, packed_request=packed, efuse_index=packed & 0xffff,
                     lsb=(packed >> 16) & 255, length=packed >> 24,
                     encode_range=int.from_bytes(data[position + 4:position + 8], 'little'),
                     minimum_or_average=int.from_bytes(data[position + 8:position + 12], 'little')),
                (profile_consumer, efuse_consumer)))
    except BiosError as error:
        report.diagnostics.append(str(error))
        report.descriptors[:] = [d for d in report.descriptors if not d.kind.startswith('profiling-')]
    return finish()


def assess_inputs(report: DescriptorReport, result, reference) -> InputAssessment:
    prefix = len(reference.visits)
    if not prefix or result.visits[:prefix] != reference.visits:
        return InputAssessment('unknown', (dict(reason='IR instruction prefix differs from reference or is absent'),))
    modules = {d.fields['ordinal']: d for d in report.descriptors if d.kind == 'vram-module'}
    profiles = {d.fields['selector']: d for d in report.descriptors if d.kind == 'profiling-record'}
    blocks = {d.source.rom_offset for d in report.descriptors if d.kind == 'init-register-block'}
    findings = []
    requirements = {r.id for r in report.requirements}
    def record(requirement: str, value: int | dict[str, int], supported: bool, evidence: dict) -> None:
        if requirement not in requirements:
            return
        findings.append(dict(requirement=requirement, value=value,
                             assessment='satisfied' if supported else 'unsupported-input', evidence=evidence))
    for read in result.reads:
        if read['visit_index'] >= prefix:
            continue
        if read['domain'] == 'MMIO' and read['table'] == 62 and read['address'] == 0x5cd:
            selection = (read['value'] >> 16) & 255
            record('module-ordinal', selection, selection in modules, read)
            if selection in modules and 'module-shift' in requirements:
                descriptor = modules[selection]
                record('module-shift', descriptor.fields['shift_count'], descriptor.fields['shift_count'] < 32,
                       dict(descriptor=descriptor.id, source=asdict(descriptor.source)))
        if read['domain'] == 'MMIO' and read['table'] == 47 and read['address'] == 0xaf0:
            shift = read['value'] & 255
            record('signed-mask-shift', shift, shift < 31, read)
    for entry in result.entries:
        if entry['visit_index'] >= prefix:
            continue
        if entry['table'] == 18:
            record('caller-data-block', entry['data_block'], entry['data_block'] in blocks, entry)
        elif entry['table'] == 27:
            record('profile-selector', entry['parameter0'] & 0xffff, (entry['parameter0'] & 0xffff) in profiles, entry)
        elif entry['table'] == 69:
            packed = entry['parameter0']
            lsb, length = (packed >> 16) & 255, packed >> 24
            defined = lsb < 32 and length != 31 and not (lsb == 0 and length > 32)
            record('efuse-shifts', dict(lsb=lsb, length=length), defined and 1 <= length <= 32, entry)
    classification = ('unsupported-input' if any(f['assessment'] == 'unsupported-input' for f in findings)
                      else 'satisfies-observed-requirements' if findings else 'unknown')
    return InputAssessment(classification, tuple(findings))


def target_visited(result, path: list[int], offset: int | None = None) -> bool:
    """Check the actual invocation ancestry, including incomplete prefixes."""
    stack, seen = [], set()
    for visit in result.visits:
        call = visit['call']
        if call not in seen:
            stack.append((call, visit['table']))
            seen.add(call)
        else:
            while stack and stack[-1][0] != call:
                stack.pop()
        if [table for _, table in stack] == path and (offset is None or visit['offset'] == offset):
            return True
    return False
