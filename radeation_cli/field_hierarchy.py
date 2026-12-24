"""Semantic paths for BIOS fields."""
from collections import defaultdict
from collections.abc import Sequence
from functools import lru_cache
import re

from .binary import BiosError

FORMAT = 'atombios-json'


@lru_cache(maxsize=8192)
def _slug(value: str) -> str:
    return re.sub(r'[^a-z0-9]+', '_', value.lower()).strip('_') or 'field'


def _group(tab: str, section: str) -> tuple[str, ...]:
    section = section.strip()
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
    if tab == 'Decompiled':
        return ('Firmware', 'Commands', section)
    if tab == 'Compare':
        return ('Diagnostics', {'Compare bios': 'Comparison', 'Verify Golden Settings': 'Register comparison'}.get(section, section))
    if tab == 'Adjust':
        return ('Output', 'Save settings')
    return ('Other', section or tab)


@lru_cache(maxsize=8192)
def _semantic(tab: str, function: str, name: str) -> tuple[str, tuple[str, ...]]:
    group = _group(tab, function)
    return '/'.join(_slug(part) for part in (*group, name)), group


def _layout(fields: Sequence[dict]) -> list[tuple[str, tuple[str, ...]]]:
    """Keep every field, including repeated names and unavailable controls."""
    semantic = [_semantic(field['tab'], field['function'], field['name']) for field in fields]
    identities = []
    occurrences = defaultdict(list)
    for field, (base, _) in zip(fields, semantic):
        path = field['path']
        if not isinstance(path, list) or [*map(type, path)] != [int, int, int]:
            raise BiosError('Invalid legacy field identity')
        identity = tuple(path)
        identities.append(identity)
        occurrences[base].append(identity)
    ranks = {(base, identity): index for base, repeated in occurrences.items() if len(repeated) > 1
             for index, identity in enumerate(sorted(repeated), 1)}
    paths = [f'{base}~{ranks[base, identity]}' if (base, identity) in ranks else base
             for (base, _), identity in zip(semantic, identities)]
    if len(set(paths)) != len(paths) or len(set(identities)) != len(fields):
        raise BiosError('Duplicate field identities')
    return [(path, group) for path, (_, group) in zip(paths, semantic)]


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
