"""Semantic paths for BIOS fields."""
from collections import Counter, defaultdict
from collections.abc import Sequence
from functools import lru_cache
import re

from .binary import BiosError

FORMAT = 'atombios-json'


@lru_cache(maxsize=8192)
def _slug(value: str) -> str:
    return re.sub(r'[^a-z0-9]+', '_', value.lower()).strip('_') or 'field'


def _group(field: dict) -> tuple[str, ...]:
    tab = field['tab']
    section = field['function'].strip()
    if tab == 'ID':
        return ('Identification', {'BIOS Identifications': 'BIOS', 'Device IDs': 'Device',
                                   'Subsystem IDs': 'Subsystem'}.get(section, section))
    if tab == 'Performance':
        if 'fan' in section.lower():
            return ('Cooling', {'Internal fan speed controller adjustment': 'Fan curve',
                                'Internal fan speed controller control registers': 'Fan registers',
                                'Early internal fan control': 'Fan parameters'}.get(section, section))
        if section in ('Default clocks', 'ASIC clock limits'):
            return ('Clocks', {'Default clocks': 'Boot', 'ASIC clock limits': 'Limits'}[section])
        return ('Power', 'States' if section == 'Power states info' else section)
    if tab in ('MemInfo', 'MemAdjustment'):
        module = re.search(r'block\s*#\s*(\d+)', section, re.I)
        if module:
            branch = ('Modules' if tab == 'MemInfo' else
                      'Clock timings' if section.lower().startswith('clock') else 'Vendor timings')
            return ('Memory', branch, f'Module {module[1]}')
        return ('Memory', 'Configuration' if tab == 'MemInfo' else 'Controller')
    if tab == 'Voltage':
        index = re.search(r'#\s*(\d+)', section)
        return ('Voltage', f'Object {index[1]}' if index else section)
    if tab == 'Displays':
        return ('Displays', {'Connectors parameters': 'Connectors', 'Encoders parameters': 'Encoders',
                             'Displays parameters': 'Devices', 'Displays support': 'Support'}.get(section, section))
    if tab == 'LCDPanels':
        return ('Displays', 'Panels')
    if tab == 'Tables On/Off':
        return ('Firmware', 'Tables', 'Commands' if 'command tables' in section else 'Data')
    if tab == 'Shader':
        return ('Shader',)
    if tab == 'Decompiled':
        return ('Firmware', 'Commands', section)
    if tab == 'Compare':
        return ('Diagnostics', {'Compare bios': 'Comparison', 'Verify Golden Settings': 'Register comparison'}.get(section, section))
    if tab == 'Adjust':
        return ('Output', 'Save settings')
    return ('Other', section or tab)


def _layout(fields: Sequence[dict]) -> list[tuple[str, tuple[str, ...]]]:
    """Keep every field, including repeated names and unavailable controls."""
    groups = [_group(field) for field in fields]
    bases = ['/'.join(_slug(part) for part in (*group, field['name']))
             for group, field in zip(groups, fields)]
    counts = Counter(bases)
    occurrences = defaultdict(list)
    for field, base in zip(fields, bases):
        path = field['path']
        if (not isinstance(path, list) or len(path) != 3
                or any(type(part) is not int for part in path)):
            raise BiosError('Invalid legacy field identity')
        occurrences[base].append(tuple(path))
    ranks = {base: {path: index for index, path in enumerate(sorted(paths), 1)}
             for base, paths in occurrences.items()}
    paths = [base if counts[base] == 1 else f'{base}~{ranks[base][tuple(field["path"])]}'
             for base, field in zip(bases, fields)]
    if len(set(paths)) != len(paths) or len({tuple(f['path']) for f in fields}) != len(fields):
        raise BiosError('Duplicate field identities')
    return list(zip(paths, groups))


def export_fields(fields: list[dict]) -> list[dict]:
    result = [dict(field) for field in fields]
    for field, (path, group) in zip(result, _layout(fields)):
        field['path'] = path
        field['group'] = ' / '.join(group)
        field['category'] = ('Memory timings' if group[0] == 'Memory' else
                             'PowerPlay' if group[0] in ('Clocks', 'Cooling', 'Power') else 'Other fields')
        del field['tab'], field['function']
    return result


def field_paths(schema_fields: Sequence[dict]) -> dict[str, list[int]]:
    """Map every exported path of the source ROM to its internal identity."""
    return {path: field['path'] for field, (path, _) in zip(schema_fields, _layout(schema_fields))}


def resolve_fields(fields: list[dict], paths: dict[str, list[int]]) -> list[dict]:
    """Resolve exported paths to internal identities from the source ROM.

    The input fields are untouched, but nested metadata is shared with them.
    """
    if not isinstance(fields, list):
        raise BiosError('fields must be an array')
    result = []
    for field in fields:
        if not isinstance(field, dict) or not isinstance(field.get('path'), str):
            raise BiosError('Field path must be a semantic string')
        if field['path'] not in paths:
            raise BiosError(f'Unknown field path {field["path"]}')
        result.append(dict(field, path=list(paths[field['path']])))
    return result
