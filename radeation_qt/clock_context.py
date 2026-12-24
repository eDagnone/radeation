"""ROM relationships and explicit edit plans for PPLib clock records."""
from collections.abc import Collection
from dataclasses import dataclass
import re

from .document import EditorDocument


def state_roles(fields: dict[str, dict]) -> list[str]:
    values = {name: entry['value'] for name, entry in fields.items()}
    classification = values.get('Classification', 0)
    roles = []
    ui = {1: 'Battery', 3: 'Balanced', 5: 'Performance'}.get(classification & 7)
    if ui:
        roles.append(ui)
    for bit, role in ((0x8, 'Boot'), (0x10, 'Thermal'), (0x20, 'Limited Power'),
                      (0x40, 'Rest'), (0x80, 'Forced'), (0x100, '3D Performance'),
                      (0x200, 'Overdrive template'), (0x400, 'UVD Video'), (0x800, '3D Low'),
                      (0x1000, 'ACPI'),
                      (0x2000, 'HD MPEG2 Video'), (0x4000, 'HD Video'), (0x8000, 'SD Video')):
        if classification & bit:
            roles.append(role)
    for bit, role in ((1, 'Limited Power'), (2, 'Ultra Low Voltage'), (4, 'MVC Video')):
        if values.get('Classification2', 0) & bit and role not in roles:
            roles.append(role)
    if roles and values.get('CapsAndSettings', 0) & 1:
        roles.append('Single display')
    return roles


_CLOCK_LABEL_SHORTENINGS = {
    'performance': 'Perf', 'high': 'Hi', 'low': 'Lo', 'video': 'Vid', 'power': 'Pwr',
}
_CLOCK_LABEL_PATTERN = re.compile('|'.join(_CLOCK_LABEL_SHORTENINGS), re.IGNORECASE)


def shorten_clock_label(label: str) -> str:
    return _CLOCK_LABEL_PATTERN.sub(lambda match: _CLOCK_LABEL_SHORTENINGS[match[0].lower()], label)


def clock_record_labels(document: EditorDocument) -> dict[int, str]:
    pp = document.data.get('powerplay', {})
    sections = pp.get('sections', {})
    nonclock = sections.get('nonclock', {}).get('records', [])
    labels = {i: [] for i in range(len(sections.get('clocks', {}).get('records', [])))}
    if pp.get('table', {}).get('format_revision') not in (3, 4, 5, 6):
        return {index: '' for index in labels}
    for state in sections.get('states', {}).get('records', []):
        fields = state['fields']
        reference = fields.get('NonClockInfoIndex')
        if reference is None or not 0 <= reference['value'] < len(nonclock):
            continue
        roles = state_roles(nonclock[reference['value']]['fields'])
        if not roles:
            continue
        references = {name: entry['value'] for name, entry in fields.items() if re.fullmatch(r'ClockInfoIndex\d+', name)}
        levels = ('Low', 'Medium', 'High') if set(references) == {'ClockInfoIndex0', 'ClockInfoIndex1', 'ClockInfoIndex2'} else ()
        for index in dict.fromkeys(references.values()):
            if index not in labels:
                continue
            usage = ' / '.join(roles)
            positions = [i for i in range(len(levels)) if references[f'ClockInfoIndex{i}'] == index]
            if levels and len(positions) != len(levels):
                usage += ' · ' + '/'.join(levels[i] for i in positions)
            elif not levels and len(references) > 1:
                positions = [name.removeprefix('ClockInfoIndex') for name, value in references.items() if value == index]
                usage += ' · Level ' + '/'.join(positions)
            usage = shorten_clock_label(usage)
            if usage not in labels[index]:
                labels[index].append(usage)
    for state in sections.get('vce_states', {}).get('records', []):
        reference = state['fields'].get('ClockInfoIndex')
        if reference and reference['value'] & 0x3f in labels:
            index = reference['value'] & 0x3f
            if 'VCE Vid encoding' not in labels[index]:
                labels[index].append('VCE Vid encoding')
    return {index: '\n'.join(usages) for index, usages in labels.items()}


DEPENDENCIES = {
    'vddc_sclk_dependency': 'EngineClock',
    'vddc_mclk_dependency': 'MemoryClock',
    'vddci_mclk_dependency': 'MemoryClock',
    'mvdd_mclk_dependency': 'MemoryClock',
}


def records(document: EditorDocument, section: str) -> list[dict]:
    return document.data.get('powerplay', {}).get('sections', {}).get(section, {}).get('records', [])


def supported(document: EditorDocument) -> bool:
    clocks = records(document, 'clocks')
    return (document.data.get('powerplay', {}).get('table', {}).get('format_revision') in (3, 4, 5, 6)
            and bool(clocks) and all({'EngineClock', 'MemoryClock'} <= row['fields'].keys() for row in clocks))


def voltage_text(value: int) -> str:
    return f'Virtual ID 0x{value:04X} (unresolved)' if value >= 0xff00 else f'{value} mV stored'


def consumers(document: EditorDocument, index: int) -> list[str]:
    result = []
    for number, state in enumerate(records(document, 'states')):
        fields = state['fields']
        refs = sorted((name for name in fields if re.fullmatch(r'ClockInfoIndex\d+', name)),
                      key=lambda name: int(name.removeprefix('ClockInfoIndex')))
        for level, name in enumerate(refs):
            if fields[name]['value'] == index:
                position = ('Low', 'Medium', 'High')[level] if len(refs) == 3 else f'Level {level}'
                nonclock_index = fields.get('NonClockInfoIndex', {}).get('value', -1)
                nonclock = records(document, 'nonclock')
                roles = state_roles(nonclock[nonclock_index]['fields']) if 0 <= nonclock_index < len(nonclock) else []
                role = ' / '.join(roles) or 'unknown classification'
                result.append(f'State {number} / {role} / {position} (pp/states/{number}/{name})')
    for number, state in enumerate(records(document, 'vce_states')):
        fields = state['fields']
        reference = fields.get('ClockInfoIndex')
        if reference and reference['value'] & 0x3f == index:
            result.append(f'VCE state {number}, video clock {fields["VCEClockInfoIndex"]["value"]}, memory P-state bits 0x{reference["value"] & 0xc0:02X} (pp/vce_states/{number}/ClockInfoIndex)')
    return result


@dataclass(frozen=True)
class Dependency:
    key: str
    clock_name: str
    value: int
    voltage: str
    relation: str
    sharing: str


@dataclass(frozen=True)
class ClockContext:
    index: int
    consumers: tuple[str, ...]
    stored: tuple[str, ...]
    dependencies: tuple[Dependency, ...]
    video_limits: tuple[str, ...]


def clock_context(document: EditorDocument, index: int) -> ClockContext:
    if not supported(document):
        raise ValueError('Combined editing is unavailable for this PowerPlay layout; use the raw tables.')
    clock = records(document, 'clocks')[index]['fields']
    dependencies = []
    for section, clock_name in DEPENDENCIES.items():
        rows = records(document, section)
        valid = [(i, row['fields']) for i, row in enumerate(rows)
                 if {'Clock', 'Voltage'} <= row['fields'].keys()]
        if not valid or clock_name not in clock:
            continue
        target = clock[clock_name]['value']
        ceiling = max(fields['Clock']['value'] for _, fields in valid)
        first_bound = next((i for i, fields in valid if fields['Clock']['value'] >= target), None)
        for i, fields in valid:
            value = fields['Clock']['value']
            relations = []
            if value == target:
                relations.append('matching frequency; not an explicit reference')
            if i == first_bound:
                relations.append('first bounding threshold in stored order')
            if value == ceiling:
                relations.append('table ceiling')
            if not relations:
                continue
            shared = []
            for other, row in enumerate(records(document, 'clocks')):
                if row['fields'].get(clock_name, {}).get('value') == value:
                    uses = consumers(document, other)
                    shared.append(f'Record {other}: ' + ('; '.join(uses) or 'no explicit state consumers'))
            sharing = 'Matching records: ' + (' | '.join(shared) or 'none')
            sharing += '. Independent table policy can affect other runtime consumers; matching is not ownership.'
            dependencies.append(Dependency(f'pp/{section}/{i}/Clock', clock_name, value,
                                           voltage_text(fields['Voltage']['value']), '; '.join(relations), sharing))
    limits = []
    for number, state in enumerate(records(document, 'vce_states')):
        fields = state['fields']
        if fields.get('ClockInfoIndex', {}).get('value', -1) & 0x3f != index:
            continue
        video_index = fields['VCEClockInfoIndex']['value']
        for row, limit in enumerate(records(document, 'vce_limits')):
            if limit['fields']['VCEClockInfoIndex']['value'] == video_index:
                text = f'VCE state {number}: pp/vce_limits/{row}/Voltage = {voltage_text(limit["fields"]["Voltage"]["value"])} (explicit video clock {video_index})'
                limits.append(text)
    stored = tuple(f'{name}: {voltage_text(clock[name]["value"])}' for name in ('VDDC', 'VDDCI') if name in clock)
    return ClockContext(index, tuple(consumers(document, index)), stored, tuple(dependencies), tuple(limits))


@dataclass(frozen=True)
class PlannedChange:
    key: str
    before: int
    after: int
    reason: str
    optional: bool = False


@dataclass
class ClockEditPlan:
    snapshot: dict
    changes: tuple[PlannedChange, ...]

    def apply(self, document: EditorDocument, selected: Collection[str] = ()) -> bool:
        if document.values() != self.snapshot:
            raise ValueError('The document changed after this preview. Create a new preview.')
        allowed = {change.key for change in self.changes if change.optional}
        if not set(selected) <= allowed:
            raise ValueError('Unknown dependency selection')
        proposals = {change.key: change.after for change in self.changes
                     if not change.optional or change.key in selected}
        for section in {key.split('/')[1] for key in selected}:
            keys = [f'pp/{section}/{i}/Clock' for i in range(len(records(document, section)))]
            before = [document.by_key[key].value for key in keys]
            after = [proposals.get(key, document.by_key[key].value) for key in keys]
            if before != sorted(before) or after != sorted(after):
                raise ValueError(f'{section}: selected changes would leave thresholds out of stored order. '
                                 'Choose only a suitable ceiling change or edit this dependency table explicitly in Raw fields.')
        return document.set_values(proposals, 'Edit clock record and selected dependencies')


def plan_clock_edit(document: EditorDocument, index: int, core: int | str,
                    memory: int | str) -> ClockEditPlan:
    context = clock_context(document, index)
    changes = []
    for name, value in (('EngineClock', core), ('MemoryClock', memory)):
        binding = document.by_key[f'pp/clocks/{index}/{name}']
        value = binding.parse(value)
        if value == binding.value:
            continue
        changes.append(PlannedChange(binding.key, binding.value, value,
                                     'Stored record only. Shared by ' + ('; '.join(context.consumers) or 'no explicit state consumers')))
        for dep in context.dependencies:
            if dep.clock_name != name or value <= binding.value:
                continue
            if dep.value == binding.value or ('table ceiling' in dep.relation and value > dep.value):
                changes.append(PlannedChange(dep.key, dep.value, value,
                    f'{dep.relation}. {dep.voltage} is preserved. {dep.sharing}', True))
    return ClockEditPlan(document.values(), tuple(changes))
