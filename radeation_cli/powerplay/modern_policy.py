"""Bounded read-only PowerPlay fields from AMD's MIT Linux structures.

Policy versions are independent of ATOM table versions: an identified wrapper
never licenses decoding an unknown SMU payload. All bytes remain available raw.
"""
import json
import math
import struct
from pathlib import Path

from ..binary import BiosError

_LAYOUT_DATA = json.loads(Path(__file__).with_name('modern_policy_layouts.json').read_text())
LAYOUTS = {item['family']: item for item in _LAYOUT_DATA['layouts']}
REFERENCE = _LAYOUT_DATA['reference']
REASON = 'Read-only modern firmware; signed policy editing is not implemented'


def _record_field(sections, field) -> None:
    parts = field['name'].split('/')
    array_at = next((i for i, part in enumerate(parts) if part.isdecimal()), None)
    if array_at is None:
        section = '.'.join(parts[:-1]) or 'wrapper'
        index, name = 0, parts[-1]
    else:
        section = '.'.join(parts[:array_at])
        index = int(parts[array_at])
        name = '.'.join(parts[array_at + 1:]) or 'value'
    records = sections.setdefault(section, {'records': []})['records']
    while len(records) <= index:
        records.append({'fields': {}})
    record = records[index]['fields']
    if name in record:
        raise BiosError(f'Duplicate PowerPlay record field {section}/{index}/{name}')
    record[name] = field


def decode(data, descriptors, fields, *, _legacy: bool = False):
    result = []
    for descriptor in descriptors:
        start, size = descriptor['offset'], descriptor['size']
        if start < 0 or size < 4 or start + size > len(data):
            raise BiosError('PowerPlay payload exceeds source bounds')
        raw = data[start:start + size]
        if int.from_bytes(raw[:2], 'little') != size:
            raise BiosError('PowerPlay header size does not match payload')
        revision = list(raw[2:4])
        table = dict(descriptor, format=revision[0], revision=revision[1],
                     raw_hex=raw.hex(), sections={}, decoded_sections=[], limitations=[])
        result.append(table)
        layout = next((item for item in LAYOUTS.values() if revision in item.get('revisions', [item['revision']])
                       and (not _legacy or item.get('legacy', True) and revision == item['revision'])), None)
        if not layout:
            table['limitations'].append('Unsupported PowerPlay table revision; retained raw.')
            continue
        family = layout.get('revision_families', {}).get('.'.join(map(str, revision)), layout['family'])
        table['family'] = family
        expected_wrapper = layout['wrapper_revision']
        if size < 5 or raw[4] != expected_wrapper:
            table['limitations'].append('Unsupported wrapper revision; retained raw.')
            continue

        def add_layout(definition, relative=0, prefix='', select=lambda field: True) -> None:
            for member in definition['fields']:
                if not select(member) or _legacy and not member.get('legacy', True):
                    continue
                offset = relative + member['offset']
                if offset < 0 or offset + member['size'] > size:
                    raise BiosError('PowerPlay field exceeds its payload')
                name = prefix + member['name']
                description = member['description'] or f"{definition['structure']}.{member['name']}: stored firmware encoding."
                field = fields.add(f'powerplay/{start:x}/{name}', f'PowerPlayInfo/{family}', name,
                                   start + offset, member['size'], editable=False, reason=REASON,
                                   signed=member['type'].startswith(('int8_t','int16_t','int32_t','int64_t')),
                                   description=description)
                field['definition'] = dict(structure=definition['structure'], member=member['name'], relative_offset=offset,
                                           reference=member.get('reference') or (definition['smu_reference'] if member['name'].startswith('smc_pptable/') else definition['reference']))
                if member['type']=='float':
                    # Preserve bits, including NaNs, rather than inserting non-JSON numeric values.
                    field['description'] += ' IEEE-754 float32; value preserves the raw 32-bit encoding.'
                if 'bit_names' in member and not _legacy:
                    field['bit_names'] = dict(member['bit_names'])
                if member.get('encoding') == 'float32' and not _legacy:
                    number = struct.unpack('<f', raw[offset:offset + 4])[0]
                    field['encoding'] = 'float32'
                    field['decoded_value'] = ('NaN' if math.isnan(number) else
                                              '+Infinity' if number == math.inf else
                                              '-Infinity' if number == -math.inf else number)
                _record_field(table['sections'], field)

        if family == 'vega10':
            if size < layout['size']:
                raise BiosError('Truncated Vega PowerPlay header')
            add_layout(layout)
            table['decoded_sections'].append('header')
            _vega(raw, layout, add_layout, table)
        else:
            smu_fields = [member for member in layout['fields'] if member['name'].startswith('smc_pptable/')]
            smu_start = layout['sections']['smc_pptable']['offset']
            if size < smu_start:
                raise BiosError('Truncated PowerPlay wrapper')
            excluded=[]
            for revision_name, expected in layout['nested_revisions'].items():
                revision_field = next(m for m in layout['fields'] if m['name'] == revision_name)
                if raw[revision_field['offset']] != expected:
                    section = revision_name.rsplit('/', 1)[0]
                    excluded.append(section + '/')
                    table['limitations'].append(f'{section}: unsupported revision; retained raw.')
            add_layout(layout, select=lambda member: member['offset'] < smu_start and not any(member['name'].startswith(prefix) and member['name'] != prefix+'revision' for prefix in excluded))
            table['decoded_sections'].append('wrapper')
            version_member = next(member for member in smu_fields if member['name'] in
                                  ('smc_pptable/Version','smc_pptable/SkuTable/Version'))
            version_at = version_member['offset']
            if version_at + 4 > size:
                raise BiosError('Truncated SMU policy version')
            actual_version = int.from_bytes(raw[version_at:version_at+4], 'little')
            table['smu_version'] = actual_version
            table['supported_smu_version'] = layout['smu_version']
            if 'smu_versions' in layout:
                table['supported_smu_versions'] = list(layout['smu_versions'])
            expected_offsets={}
            if family=='navi48':
                for key, section in [('pptable','smc_pptable'),('sku_table','smc_pptable.SkuTable'),
                                     ('board_table','smc_pptable.BoardTable'),('custom_sku_table','smc_pptable.CustomSkuTable')]:
                    expected_offsets['pmfw_'+key+'_start_offset']=layout['sections'][section]['offset']
                    expected_offsets['pmfw_'+key+'_size']=layout['sections'][section]['size']
            else:
                expected_offsets[layout['table_size_field']] = (layout['size'] if layout.get('table_size_kind') == 'total' else smu_start)
            offsets_match=all(int.from_bytes(raw[m['offset']:m['offset']+m['size']], 'little')==expected_offsets[m['name']]
                              for m in layout['fields'] if m['name'] in expected_offsets)
            if actual_version in layout.get('smu_versions', [layout['smu_version']]) and size == layout['size'] and offsets_match:
                add_layout(layout, select=lambda member: member['offset'] >= smu_start)
                table['decoded_sections'].append('smc_pptable')
            else:
                table['limitations'].append('SMU policy version, size, or section offsets differ from the pinned AMD layout; SMU payload retained raw.')
    return result


def _vega(raw, layout, add, table) -> None:
    # Exact observed revisions also match the Linux driver's revision dispatch.
    subtables = {
        'StateArray': (2, 'State', True),
        'SocclkDependencyTable': (0, 'CLK_Dependency_Record', True),
        'MclkDependencyTable': (1, 'MCLK_Dependency_Record', True),
        'GfxclkDependencyTable': (0, 'GFXCLK_Dependency_Record', True),
        'DcefclkDependencyTable': (0, 'CLK_Dependency_Record', True),
        'PixclkDependencyTable': (0, 'CLK_Dependency_Record', True),
        'DispClkDependencyTable': (0, 'CLK_Dependency_Record', True),
        'PhyClkDependencyTable': (0, 'CLK_Dependency_Record', True),
        'VddcLookupTable': (1, 'Voltage_Lookup_Record', True),
        'VddmemLookupTable': (1, 'Voltage_Lookup_Record', True),
        'VddciLookupTable': (1, 'Voltage_Lookup_Record', True),
        'MMDependencyTable': (1, 'MM_Dependency_Record', True),
        'HardLimitTable': (2, 'Hard_Limit_Record', True),
        'PCIETable': (2, 'PCIE_Record', True),
        'FanTable': (11, 'Fan_Table_V2', False),
        'PowerTuneTable': (6, 'PowerTune_Table_V2', False),
        'ThermalController': (1, 'Thermal_Controller', False),
        'VCEStateTable': (None, None, False),
    }
    offsets = {m['name'][2:-6]: int.from_bytes(raw[m['offset']:m['offset'] + 2], 'little')
               for m in layout['fields'] if m['name'].startswith('us') and m['name'].endswith('Offset')
               and m['name'][2:-6] in subtables}
    for child, relative in offsets.items():
        if not relative:
            continue
        if relative < layout['size'] or relative >= len(raw):
            raise BiosError('Vega PowerPlay subtable offset is outside its payload')
        end=min([value for value in offsets.values() if value>relative]+[len(raw)])
        revision, structure, is_array = subtables[child]
        if raw[relative] != revision:
            table['limitations'].append(f'{child}: unsupported subtable revision; retained raw.')
            continue
        definition=LAYOUTS['vega10/'+structure]
        if is_array:
            if relative+2>end: raise BiosError('Truncated Vega PowerPlay entry count')
            count=raw[relative+1]
            if relative+2+count*definition['size']>end:
                raise BiosError('Vega PowerPlay entries exceed their payload')
            for index in range(count):
                add(definition,relative+2+index*definition['size'],f'{child}/entries/{index}/')
        else:
            if relative+definition['size']>end: raise BiosError('Truncated Vega PowerPlay subtable')
            add(definition,relative,child+'/')
        table['decoded_sections'].append(child)
