"""Independent predictions from structurally audited ATOM memory-setting bytes.

Prediction never executes command IR or consumes an observed write. Caller
observations are inputs to a separate explanation adapter, not static inference.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json

from .atom_descriptors import DecodedDescriptor, DescriptorReport, RawRange
from .binary import Image
from .atom_capabilities import require, supported
from .atom_ir import Expr, constant, variable
from .atom_clock_routines import ClockEffect, Mode3Effects
from .setting_expr import choose, evaluate, low, op, render, rom_word, variables


MASK = 0xffffffff
MAX_WRITES = 65536


@dataclass(frozen=True)
class SelectionStep:
    key_source: RawRange
    key: int
    module_matches: bool
    packed_request_at_most_key: bool


@dataclass(frozen=True)
class Selection:
    request: int
    module: int
    clock: int
    query: bool
    selected_record: RawRange
    selected_key: int
    reason: str
    predicate: str
    scan: tuple[SelectionStep, ...]


@dataclass(frozen=True)
class PhysicalWrite:
    domain: str
    address: int
    value: int
    table_offset: int


@dataclass(frozen=True)
class RegisterField:
    name: str
    mask: int
    shift: int
    value: int


@dataclass(frozen=True)
class SettingWrite:
    domain: str
    address: int
    value: int
    physical_writes: tuple[PhysicalWrite, ...]
    index_source: RawRange
    control_source: RawRange
    data_source: RawRange
    control: int
    ignored_control_bits: int
    name: str | None
    fields: tuple[RegisterField, ...]
    unknown_mask: int
    unknown_value: int


@dataclass(frozen=True)
class IndexControl:
    source: RawRange
    register: int
    control: int
    mode: int
    data_offset: int
    skipped: bool
    write_count: int


@dataclass(frozen=True)
class SettingsPrediction:
    descriptor: str
    source_sha256: str
    block_source: RawRange
    reg_block: int
    selection: Selection
    writes: tuple[SettingWrite, ...]
    controls: tuple[IndexControl, ...]
    profile_sha256: str | None
    definition_sources: tuple[tuple[str, str, str], ...]
    scope: str = 'modeled descriptor prediction; hardware support unverified'

    def to_dict(self):
        return asdict(self)

    def physical_sequence(self) -> list[tuple]:
        return [(18, p.table_offset, p.domain, p.address, p.value)
                for write in self.writes for p in write.physical_writes]


@dataclass(frozen=True)
class SelectionCondition:
    modules: tuple[int, ...]
    clock_min: int
    clock_max: int
    reason: str


@dataclass(frozen=True)
class ConditionalSetting:
    descriptor: str
    record_source: RawRange
    selection_key: int
    conditions: tuple[SelectionCondition, ...]
    prediction: SettingsPrediction
    caller_payload_writes: tuple[CallerSettingWrite, ...] = ()
    mode2_payload_writes: tuple[CallerSettingWrite, ...] = ()
    mode2_conversions: tuple[ClockConversion, ...] = ()
    scope: str = 'conditional-static; valid descriptor context and reg_block=0; query selects but writes nothing'


@dataclass(frozen=True)
class CallerExplanation:
    call: int
    ancestry: tuple[tuple[int, int], ...]
    entry_context: tuple[tuple[str, int], ...]
    entry_visit_index: int
    prediction: SettingsPrediction
    input_evidence: str = 'observed IR call-entry parameters and inherited context'
    payload_evidence: str = 'independently modeled from bounded ROM descriptor bytes'
    scope: str = 'observed caller inputs plus modeled writes; hardware support unverified'


@dataclass(frozen=True)
class CallerSettingWrite:
    table_offset: int
    domain: str
    address: int
    known_mask: int
    known_value: int
    value: int | None
    data_source: RawRange | None
    read_inputs: tuple[tuple[int, int], ...]
    name: str | None
    fields: tuple[RegisterField, ...]
    unknown_mask: int
    expression: Expr | None = None
    rom_sources: tuple[RawRange, ...] = ()
    dependencies: tuple[str, ...] = ()
    mode: str = 'mode0/1'
    field_known_bits: tuple[dict, ...] = ()


@dataclass(frozen=True)
class ClockConversion:
    callsite: int
    factor_source: RawRange | None
    key_source: RawRange
    expression: Expr
    value: int | None
    parameter_expression: Expr
    consumer_source: RawRange


@dataclass(frozen=True)
class ClockCallerExplanation:
    call: int
    selection_call: int | None
    ancestry: tuple[tuple[int, int], ...]
    entry_context: tuple[tuple[str, int], ...]
    selection: Selection | None
    consumer_source: RawRange
    source_sha256: str
    writes: tuple[CallerSettingWrite | ClockEffect, ...]
    conversions: tuple[ClockConversion, ...] = ()
    mode: int = 0
    scope: str = 'table63 modeled ROM payload with explicitly observed parameters and volatile read inputs; hardware support unverified'
    effect_summary: Mode3Effects | None = None


def _range(source: RawRange, offset: int, size: int) -> RawRange:
    raw = bytes.fromhex(source.raw)
    if len(raw) != source.size or sha256(raw).hexdigest() != source.sha256:
        raise ValueError('descriptor source bytes/hash do not match')
    if offset < 0 or offset + size > len(raw):
        raise ValueError('setting read exceeds its bounded ROM source')
    value = raw[offset:offset + size]
    return RawRange(source.rom_offset + offset, size, value.hex(), sha256(value).hexdigest())


def _word(source: RawRange, offset: int, size: int = 4) -> int:
    return int.from_bytes(bytes.fromhex(_range(source, offset, size).raw), 'little')


def _block(descriptor: DecodedDescriptor) -> tuple:
    source = descriptor.source
    if descriptor.kind != 'init-register-block':
        raise ValueError('not an initialization register block')
    index_size, record_size = _word(source, 0, 2), _word(source, 2, 2)
    if index_size < 3 or index_size % 3 or record_size < 4 or record_size % 4:
        raise ValueError('invalid setting block lengths')
    indices = tuple((_word(source, p, 2), _word(source, p + 2, 1), p)
                    for p in range(4, 4 + index_size, 3))
    if indices[-1][0] != 0xffff or any(i[0] == 0xffff for i in indices[:-1]):
        raise ValueError('invalid setting index terminator')
    records, cursor = [], 4 + index_size
    while _word(source, cursor):
        records.append(_range(source, cursor, record_size))
        cursor += record_size
    if not records:
        raise ValueError('empty setting list has no preceding fallback record')
    if source.rom_offset < 0 or source.rom_offset + cursor + 4 > 0x10000:
        raise ValueError('setting source requires unmodeled 16-bit ROM-pointer wrapping')
    return indices[:-1], tuple(records), _range(source, cursor, 4)


def _select(records, terminator, request):
    if not 0 <= request <= MASK:
        raise ValueError('request must be a u32')
    packed, seen, previous, scan = request & 0x7fffffff, False, None, []
    module, clock = packed >> 24, packed & 0xffffff
    for record in records:
        key = _word(record, 0)
        match, at_most = module == key >> 24, packed <= key
        scan.append(SelectionStep(_range(record, 0, 4), key, match, at_most))
        if match:
            seen = True
            if at_most:
                return Selection(request, module, clock, bool(request & 0x80000000), record, key,
                    'first-matching-module-threshold',
                    'first scanned record with matching module and masked packed request <= record key', tuple(scan))
        elif seen:
            return Selection(request, module, clock, bool(request & 0x80000000), previous,
                _word(previous, 0), 'previous-record-at-module-transition',
                'a module matched; all its scanned keys were below the request; next record has a different module', tuple(scan))
        previous = record
    scan.append(SelectionStep(terminator, 0, False, False))
    return Selection(request, module, clock, bool(request & 0x80000000), previous,
        _word(previous, 0), 'terminal-previous-record' if seen else 'terminal-fallback-without-module-match',
        'zero key returns the preceding record, including when no module matched', tuple(scan))


def validate_profile(data: bytes, profile: dict | None) -> None:
    if profile is None:
        return
    image = Image(data)
    vendor, device = image.u16(image.pcir + 4), image.u16(image.pcir + 6)
    if (vendor != profile.get('pci_vendor_id') or device not in profile.get('pci_device_ids', []) or
            profile.get('source_sha256', sha256(data).hexdigest()) != sha256(data).hexdigest()):
        raise ValueError('register profile identity does not cover this ROM')


def _predict(descriptor, source_hash, indices, selection, reg_block, profile):
    if not 0 <= reg_block <= 0xffff:
        raise ValueError('reg_block must be a known u16')
    writes, controls, cursor, current_register = [], [], 0, 0
    if not selection.query:
        for register, control, offset in indices:
            mode, before = control & 0x3f, len(writes)
            if mode == 5:
                cursor += 4
                registers = (register,)
                current_register = register
            elif mode == 6:
                # Table18 increments before testing <= endpoint and revisits
                # this same three-byte entry. It does not reread the prior word.
                first = (current_register + 1) & 0xffff
                registers = range(first, register + 1)
                current_register = (register + 1) & 0xffff if first <= register else first
            else:
                cursor += control & 0x1f
                registers = () if control & 0x80 else (register,)
                current_register = register
            if len(writes) + len(registers) > MAX_WRITES:
                raise ValueError('setting register expansion exceeds write bound')
            for address in registers:
                data_source = _range(selection.selected_record, cursor, 4)
                value = int.from_bytes(bytes.fromhex(data_source.raw), 'little')
                alternate = bool(control & 0x40)
                pair = (0xa91, 0xa92) if alternate else (0, 1)
                ports = tuple(reg_block + p for p in pair)
                sites = (0xf9, 0xfe) if alternate else (0xeb, 0xf0)
                physical = (PhysicalWrite('MMIO', ports[0], (address << 2) & MASK if ports[0] == 0 else address, sites[0]),
                            PhysicalWrite('MMIO', ports[1], value, sites[1]))
                domain = ('MC_SEQ' if alternate else 'MMIO') if reg_block == 0 else 'unresolved-indirect-port'
                definition = (profile or {}).get('registers', {}).get(domain, {}).get(str(address), {})
                fields, covered = [], 0
                for item in definition.get('fields', []):
                    mask, shift = item['mask'], item['shift']
                    if not 0 <= mask <= MASK or not 0 <= shift < 32:
                        raise ValueError('invalid register definition mask/shift')
                    fields.append(RegisterField(item['name'], mask, shift, (value & mask) >> shift))
                    covered |= mask
                unknown = MASK & ~covered
                writes.append(SettingWrite(domain, address, value, physical,
                    _range(descriptor.source, offset, 2), _range(descriptor.source, offset + 2, 1),
                    data_source, control, (control & 0x80) if mode in (5, 6) else (control & 0x20),
                    definition.get('name'), tuple(fields), unknown, value & unknown))
            controls.append(IndexControl(_range(descriptor.source, offset, 3), register, control,
                                         mode, cursor, mode not in (5, 6) and bool(control & 0x80), len(writes) - before))
    profile_hash = sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest() if profile else None
    sources = tuple((name, item.get('url', ''), item.get('sha256', ''))
                    for name, item in (profile or {}).get('sources', {}).items())
    return SettingsPrediction(descriptor.id, source_hash, descriptor.source, reg_block, selection,
                              tuple(writes), tuple(controls), profile_hash, sources)


def _supported(report) -> None:
    require(report, 'table18')


def _profile_identity(report, profile) -> None:
    if profile is not None and (profile.get('pci_vendor_id') != report.pci_vendor_id or
            report.pci_device_id not in profile.get('pci_device_ids', []) or
            profile.get('source_sha256', report.source_sha256) != report.source_sha256):
        raise ValueError('register profile identity does not cover descriptor ROM')


def predict_settings(report: DescriptorReport, data_block: int, request: int, *, reg_block: int,
                     profile: dict | None = None) -> SettingsPrediction:
    """Predict from descriptor bytes and explicit inputs, never execution writes.

    Call validate_profile at the ROM boundary before supplying profile names.
    A nonzero known reg_block preserves exact physical writes but leaves the
    logical target domain unresolved because it changes the indirect port pair.
    """
    _supported(report)
    _profile_identity(report, profile)
    descriptor = next((d for d in report.descriptors if d.kind == 'init-register-block'
                       and d.source.rom_offset == data_block), None)
    if descriptor is None:
        raise ValueError('data_block does not identify a decoded setting block')
    require(report, descriptor.id)
    indices, records, terminator = _block(descriptor)
    return _predict(descriptor, report.source_sha256, indices, _select(records, terminator, request), reg_block, profile)


def conditional_settings(report: DescriptorReport, *, profile: dict | None = None) -> tuple[ConditionalSetting, ...]:
    """Enumerate exact module/clock regions, including the terminal fallback."""
    if not supported(report, 'table18'):
        return ()
    _supported(report)
    _profile_identity(report, profile)
    summaries = []
    for descriptor in report.descriptors:
        if descriptor.kind != 'init-register-block':
            continue
        require(report, descriptor.id)
        indices, records, terminator = _block(descriptor)
        modules = {(_word(r, 0) >> 24) for r in records} & set(range(128))
        missing = tuple(m for m in range(128) if m not in modules)
        groups = [(m,) for m in sorted(modules)] + ([missing] if missing else [])
        cuts = sorted({0, 0x1000000, *[(_word(r, 0) & 0xffffff) + 1 for r in records]})
        conditions = {r.rom_offset: [] for r in records}
        selections = {}
        for group in groups:
            for low, stop in zip(cuts, cuts[1:]):
                selection = _select(records, terminator, (group[0] << 24) | low)
                position = selection.selected_record.rom_offset
                selections.setdefault(position, selection)
                items = conditions[position]
                if items and items[-1].modules == group and items[-1].clock_max + 1 == low and items[-1].reason == selection.reason:
                    last = items.pop()
                    items.append(SelectionCondition(group, last.clock_min, stop - 1, selection.reason))
                else:
                    items.append(SelectionCondition(group, low, stop - 1, selection.reason))
        for record in records:
            if record.rom_offset not in selections:
                continue
            prediction = _predict(descriptor, report.source_sha256, indices,
                                  selections[record.rom_offset], 0, profile)
            summaries.append(ConditionalSetting(descriptor.id, record, _word(record, 0),
                tuple(conditions[record.rom_offset]), prediction,
                predict_clock_payload(report, prediction.selection, reg_block=0, profile=profile)
                if descriptor.id == 'memory-clock-patch' and supported(report, 'table63-mode01') else (),
                predict_clock_payload(report, prediction.selection, reg_block=0, profile=profile, mode=2)
                if descriptor.id == 'memory-clock-patch' and supported(report, 'table63-mode2') else (),
                clock_conversions(report, prediction.selection)
                if descriptor.id == 'memory-clock-patch' and supported(report, 'table63-mode2') else ()))
    return tuple(summaries)


def explain_callers(report: DescriptorReport, result, *, profile=None) -> tuple:
    """Attach independent payloads to explicitly observed call-entry inputs."""
    ancestry, stack, seen = {}, [], set()
    for visit in result.visits:
        call = visit['call']
        if call not in seen:
            stack.append((call, visit['table']))
            seen.add(call)
            ancestry[call] = tuple(stack)
        else:
            while stack and stack[-1][0] != call:
                stack.pop()
    explanations = []
    for entry in result.entries:
        if entry['table'] != 18:
            continue
        if entry['call'] not in ancestry:
            raise ValueError('call entry has no instruction-visit evidence')
        prediction = predict_settings(report, entry['data_block'], entry['parameter0'],
                                      reg_block=entry['reg_block'], profile=profile)
        explanations.append(CallerExplanation(entry['call'], ancestry[entry['call']],
            tuple((k, entry[k]) for k in ('parameter0', 'parameter1', 'data_block', 'reg_block', 'parameter_base')),
            entry['visit_index'], prediction))
    return tuple(explanations)


def observe_invocation_writes(result, table):
    if len(result.write_events) != len(result.writes):
        raise ValueError('write count differs from invocation attribution')
    by_call = {v['call']: [] for v in result.visits if v['table'] == table}
    for index, (event, write) in enumerate(zip(result.write_events, result.writes)):
        if event['write_index'] != index or not 0 <= event['visit_index'] < len(result.visits):
            raise ValueError('write attribution is missing or reordered')
        visit = result.visits[event['visit_index']]
        if visit['call'] != event['call'] or (visit['table'], visit['offset']) != tuple(write[:2]):
            raise ValueError('write source differs from attributed instruction visit')
        if visit['table'] == table:
            by_call[visit['call']].append(tuple(write))
    return by_call


def observe_setting_writes(result):
    return observe_invocation_writes(result, 18)


CLOCK_PAYLOAD_SITES = (0x40, 0x49, 0x52, 0x58, 0x5e, 0x64, 0x6a, 0x70, 0x76, 0x7c, 0x82, 0x88, 0x8e)


def _clock_context(report, selection, reg_block, profile, mode):
    _supported(report)
    _profile_identity(report, profile)
    contract = require(report, 'table63-mode2' if mode == 2 else 'table63-mode01')
    descriptor = next((d for d in report.descriptors if d.id == 'memory-clock-patch'), None)
    if descriptor is None or selection.selected_record not in _block(descriptor)[1]:
        raise ValueError('clock selection does not belong to decoded clock block')
    if not 0 <= reg_block <= 0xffff:
        raise ValueError('reg_block must be a known u16')
    return contract.variant


def clock_conversions(report, selection, *, request=None, scope='table63') -> tuple:
    """Nine table38 output bytes, independently derived from ROM and PS0."""
    variant = _clock_context(report, selection, 0, None, 2)
    delta = -0x3f if variant == 'tonga' else 0
    if request is not None and (not isinstance(request, int) or not 0 <= request <= MASK):
        raise ValueError('clock request must be a u32')
    key = _range(selection.selected_record, 0, 4)
    clock = low(variable(f'{scope}.PS0'))
    consumer = next(c.command for c in report.consumers if c.table == 38)
    bindings = {} if request is None else {f'{scope}.PS0': request}
    conversions = []
    for index, site in enumerate((0x9e, 0xaa, 0xb6, 0xc2, 0xce, 0xda, 0xe6, 0xf2, 0x105)):
        source = _range(selection.selected_record, 44 + index // 4 * 4, 4) if index < 8 else None
        factor = low(op('>>', rom_word(source), (index % 4) * 8), 255) if source else constant(8)
        expression = low(op('/', op('*', clock, factor), low(rom_word(key))), 255)
        known, value = evaluate(expression, bindings)
        conversions.append(ClockConversion(site + delta, source, key, expression,
            value if known == MASK else None, op('|', clock, op('<<', factor, 24)), consumer))
    return tuple(conversions)


def predict_clock_payload(report, selection, *, reg_block, reads=(), profile=None,
                          mode=0, request=None, scope='table63') -> tuple:
    """Build ROM/PS/read expressions, then optionally bind observed input values.

    Reads are (instruction offset, MMIO address, value) triples local to one
    invocation. A missing read remains unknown even after an earlier write.
    Mode2 selection uses entry PS1; conversion uses entry PS0, supplied as request.
    """
    variant = _clock_context(report, selection, reg_block, profile, mode)
    delta = -0x3f if variant == 'tonga' else 0
    if mode == 3:
        raise ValueError('table63 mode3 has no descriptor payload model')
    if request is not None and (not isinstance(request, int) or not 0 <= request <= MASK):
        raise ValueError('clock request must be a u32')
    bindings = {} if request is None else {f'{scope}.PS0': request}
    inputs = {}
    def read(site, address):
        return variable(f'{scope}.t63+{site:#x}.MMIO[{address:#x}]')
    for site, address, value in reads:
        if (site, address) in inputs:
            raise ValueError('duplicate clock read input')
        if not isinstance(value, int) or not 0 <= value <= MASK:
            raise ValueError('clock read input must be a u32')
        inputs[site, address] = value
        bindings[read(site, address).value] = value
    payload, layouts = selection.selected_record, []
    if mode != 2 and variant == 'tonga':
        for site, address, shift in ((0x32, 0xaab, 0), (0x38, 0xa83, 16)):
            address += reg_block
            expression = op('|', low(read(site, address), 0xffff0000),
                low(op('>>', read(site, reg_block + 0xa81), shift), 0xffff))
            layouts.append((site, address, expression, None, ()))
        saved = low(read(0x1e, reg_block + 0xa2f), 0x20000000)
        for site, address in ((0x3e, 0xa2f), (0x44, 0xa30)):
            address += reg_block
            expression = op('|', low(read(site, address), 0xdfffffff), saved)
            layouts.append((site, address, expression, None, ()))
    elif mode != 2:
        for site, address, offset, mask in [
                (0x40, 0xa2f, 4, 0x80c0f0ff), (0x49, 0xa30, 4, 0x80c0f0ff),
                *[(s, a, o, MASK) for s, a, o in zip(CLOCK_PAYLOAD_SITES[2:11],
                    (0xad5, 0xa28, 0xa29, 0xa2a, 0xa2b, 0xa2c, 0xa81, 0xa8b, 0xa5f), range(8, 44, 4))],
                (0x88, 0xaab, None, 0), (0x8e, 0xa83, None, 0)]:
            address += reg_block
            source = _range(payload, offset, 4) if offset is not None else None
            if source:
                expression = low(rom_word(source), mask)
                if mask != MASK:
                    expression = op('|', expression, low(read(site, address), MASK ^ mask))
            else:
                expression = op('|', low(read(site, address), 0xffff0000),
                    low(op('>>', read(site, reg_block + 0xa81), 16 if site == 0x8e else 0), 0xffff))
            layouts.append((site, address, expression, source, (source,) if source else ()))
    else:
        conversions = clock_conversions(report, selection, scope=scope)
        for index, site in enumerate((0xa0, 0xac, 0xb8, 0xc4, 0xd0, 0xdc, 0xe8, 0xf4)):
            site += delta
            conversion = conversions[index]
            address, shift = reg_block + (0x9dd if index < 4 else 0x9de), (index % 4) * 8
            expression = op('|', low(read(site, address), MASK ^ (255 << shift)),
                            op('<<', conversion.expression, shift))
            layouts.append((site, address, expression, conversion.factor_source,
                            (conversion.factor_source, conversion.key_source)))
        layouts.append((0xf9 + delta, reg_block + 0x9de,
            op('-', read(0xf9 + delta, reg_block + 0x9de), 0x10101), None, ()))
        last = conversions[-1]
        q = last.expression
        clamped = choose(op('>', q, 4), q, constant(4))
        half = op('>>', clamped, 1)
        encoded = choose(op('>', clamped, 8),
            choose(op('<', half, 18), half, constant(18)), op('-', clamped, 4))
        expression = op('|', low(read(0x12f + delta, reg_block + 0xa02), 0xffffffe0), encoded)
        layouts.append((0x12f + delta, reg_block + 0xa02, expression, None, (last.key_source,)))
    writes = []
    for site, address, expression, source, sources in layouts:
        known, value = evaluate(expression, bindings)
        dependencies = variables(expression)
        supplied = tuple((a, v) for (s, a), v in inputs.items()
                         if str(read(s, a).value) in dependencies)
        definition = (profile or {}).get('registers', {}).get('MMIO', {}).get(str(address), {})
        fields, covered, field_bits = [], 0, []
        for item in definition.get('fields', []):
            covered |= item['mask']
            field_bits.append(dict(name=item['name'], mask=item['mask'],
                                   known_mask=known & item['mask'], known_value=value & item['mask']))
            if known & item['mask'] == item['mask']:
                fields.append(RegisterField(item['name'], item['mask'], item['shift'],
                                            (value & item['mask']) >> item['shift']))
        writes.append(CallerSettingWrite(site, 'MMIO', address, known, value,
            value if known == MASK else None, source, supplied, definition.get('name'), tuple(fields),
            MASK & ~covered, expression, sources, dependencies, 'mode2' if mode == 2 else 'mode0/1', tuple(field_bits)))
    return tuple(writes)


def explain_clock_callers(report, result, selections, *, profile=None) -> tuple:
    """Observe mode and read inputs; independently model the caller payload."""
    entries = {e['call']: e for e in result.entries}
    explanations = []
    for selected in selections:
        if len(selected.ancestry) < 2 or selected.ancestry[-2][1] != 63:
            continue
        call = selected.ancestry[-2][0]
        entry = entries[call]
        mode = entry['parameter0'] >> 24
        if mode == 3:
            continue
        reads = []
        for read in result.reads:
            visit = result.visits[read['visit_index']]
            if visit['call'] == call and read['domain'] == 'MMIO':
                reads.append((read['offset'], read['address'], read['value']))
        writes = predict_clock_payload(report, selected.prediction.selection, reg_block=entry['reg_block'],
                                       reads=reads, profile=profile, mode=mode, request=entry['parameter0'], scope=f'call{call}')
        consumer = next(c.command for c in report.consumers if c.table == 63)
        explanations.append(ClockCallerExplanation(call, selected.call, selected.ancestry[:-1],
            tuple((k, entry[k]) for k in ('parameter0', 'parameter1', 'data_block', 'reg_block', 'parameter_base')),
            selected.prediction.selection, consumer, report.source_sha256, writes,
            clock_conversions(report, selected.prediction.selection, request=entry['parameter0'], scope=f'call{call}')
            if mode == 2 else (), mode))
    from .atom_clock_routines import mode3_effects, bind_reads
    from dataclasses import replace
    ancestry = invocation_ancestry(result)
    for entry in result.entries:
        if entry['table'] != 63 or entry['parameter0'] >> 24 != 3:
            continue
        call = entry['call']
        summary = mode3_effects(report, scope=f'call{call}', reg_block=entry['reg_block'], profile=profile)
        descendants = {c for c, path in ancestry.items() if (call, 63) in path}
        reads = [(r['table'], r['offset'], r['address'], r['value']) for r in result.reads
                 if result.visits[r['visit_index']]['call'] in descendants and r['domain'] == 'MMIO']
        bindings = bind_reads(summary, reads)
        summary = mode3_effects(report, scope=f'call{call}', reg_block=entry['reg_block'], profile=profile, bindings=bindings)
        explanations.append(ClockCallerExplanation(call, None, ancestry[call],
            tuple((k, entry[k]) for k in ('parameter0', 'parameter1', 'data_block', 'reg_block', 'parameter_base')),
            None, summary.source, report.source_sha256, summary.writes, (), 3, effect_summary=summary))
    return tuple(sorted(explanations, key=lambda e: e.call))


def invocation_ancestry(result):
    ancestry, stack = {}, []
    for visit in result.visits:
        call = visit['call']
        if call not in ancestry:
            stack.append((call, visit['table']))
            ancestry[call] = tuple(stack)
        else:
            while stack and stack[-1][0] != call:
                stack.pop()
    return ancestry


def observe_clock_writes(result):
    observed = observe_invocation_writes(result, 63)
    ancestry = invocation_ancestry(result)
    modes = {f['call']: f['parameters'][0] >> 24 for f in result.calls if f['table'] == 63}
    modes.update({e['call']: e['parameter0'] >> 24 for e in result.entries if e['table'] == 63})
    for call in observed:
        if modes.get(call) != 3:
            continue
        descendants = {c for c, path in ancestry.items() if (call, 63) in path}
        observed[call] = [tuple(w) for event, w in zip(result.write_events, result.writes)
                          if event['call'] in descendants]
    return observed


def render_clock_callers(explanations):
    lines = ['/* Clock payload callers and mode3 physical effects.']
    for item in explanations:
        if item.mode == 3:
            lines.append(f' * Observed table63 mode3 call {item.call}; no descriptor selection; {len(item.writes)} ordered physical writes including table59')
            for write in item.writes:
                lines.append(f' * @t{write.table}+{write.table_offset:#x} MMIO[{write.address:#x}] = {write.known_value:#x}/{write.known_mask:#x}; source ROM {write.source.rom_offset:#x}; expression {render(write.expression)}; register {write.name}; fields {write.field_known_bits}; unknown field mask {write.unknown_mask:#x}')
            continue
        lines.append(f' * Observed table63 mode{item.mode} call {item.call}; selection via table18 call {item.selection_call}; '
                     f'record ROM {item.selection.selected_record.rom_offset:#x}; {item.scope}')
        for write in item.writes:
            origin = f'ROM {write.data_source.rom_offset:#x}+4' if write.data_source else 'volatile read inputs'
            fields = ', '.join(f'{f.name}={f.value:#x}' for f in write.fields)
            lines.append(f' * @t63+{write.table_offset:#x} MMIO[{write.address:#x}] {write.name or "unknown-register"} '
                         f'= {write.known_value:#x}/{write.known_mask:#x}; {origin}; {fields}; '
                         f'observed reads {write.read_inputs}; unknown field mask {write.unknown_mask:#x}')
    lines.append(' */')
    return '\n'.join(lines)


def render_settings(explanations):
    lines = ['/* Memory settings. Conditional ROM catalogue; caller applicability is listed separately. Predictions use ROM bytes; hardware support unverified.']
    for item in explanations:
        if isinstance(item, CallerExplanation):
            prediction = item.prediction
            lines.append(f' * Observed call {item.call}; ancestry ' + ' -> '.join(str(t) for _, t in item.ancestry))
            lines.append(' * ' + item.input_evidence + '; ' + ', '.join(f'{k}={v:#x}' for k, v in item.entry_context))
        else:
            prediction = item.prediction
            for condition in item.conditions:
                modules = ','.join(map(str, condition.modules))
                lines.append(f' * Conditional {item.descriptor}: module in {{{modules}}}, clock {condition.clock_min:#x}..{condition.clock_max:#x}; {condition.reason}')
        selection = prediction.selection
        lines.append(f' * {prediction.descriptor}; selected ROM {selection.selected_record.rom_offset:#x}+{selection.selected_record.size:#x}, '
                     f'key {selection.selected_key:#x}; {selection.reason}; query={selection.query}; '
                     f'{len(prediction.writes)} modeled writes; ROM SHA256 {prediction.source_sha256}')
        for write in prediction.writes:
            fields = ', '.join(f'{f.name}={f.value:#x}' for f in write.fields)
            lines.append(f' *   {write.domain}[{write.address:#x}] {write.name or "unknown-register"} = {write.value:#010x}; '
                         f'{fields + "; " if fields else ""}unknown bits {write.unknown_value:#x}/{write.unknown_mask:#x}; '
                         f'index ROM {write.index_source.rom_offset:#x}+2; control ROM {write.control_source.rom_offset:#x}+1 '
                         f'={write.control:#x}; data ROM {write.data_source.rom_offset:#x}+4')
        for write in (*getattr(item, 'caller_payload_writes', ()), *getattr(item, 'mode2_payload_writes', ())):
            source = f'ROM {write.data_source.rom_offset:#x}+4' if write.data_source else 'volatile MMIO inputs'
            lines.append(f' *   conditional table63 {write.mode} @+{write.table_offset:#x}: MMIO[{write.address:#x}] '
                         f'{write.name or "unknown-register"} known {write.known_value:#x}/{write.known_mask:#x}; {source}; '
                         f'expression {render(write.expression)}; unknown inputs {write.dependencies}')
    lines.append(' */')
    return '\n'.join(lines)
