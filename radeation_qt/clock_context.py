"""PowerPlay state labels for clock record columns."""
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
