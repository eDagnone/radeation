from __future__ import annotations

import base64
from collections.abc import Callable, Iterable
import copy
import binascii
import datetime as dt
from functools import lru_cache
import hashlib
from itertools import chain
import json
import os
from pathlib import Path

from .binary import BiosError, Image, normalize_save
from . import codec, object_edit, object_schema, powerplay, table_status
from .table_edit import replace_table
from .part_number import refresh_fields as refresh_strings

SCHEMAS = Path(__file__).resolve().parents[1] / 'bios/json'


def _refresh_schema(data: bytes, image: Image, schema: dict) -> dict:
    from .powerplay.early_fan import refresh_fields as refresh_fan
    from .legacy import refresh_firmware_fields
    refresh_fan(image, schema['fields'], schema['tables'])
    refresh_firmware_fields(image, schema['fields'])
    obj=next((t for t in image.tables if (t['kind'],t['index'])==('data',22)),None)
    if obj:
        payload=image.span(obj['offset'],obj['size'])
        if schema.get('object_layout') != repr(object_schema.locations(payload)):
            schema['fields']=object_schema.refresh_fields(payload,obj['offset'],schema['fields'])
        object_schema.refresh_access(payload, obj['offset'], schema['fields'])
    else:
        for field in schema['fields']:
            if field.get('object_owner'):
                field.update(supported=False,unsupported_reason='Object table is absent')
    for field in schema['fields']:
        if field['kind']=='table_status':
            current=table_status.read(data,field)
            labels=['Disabled'] if current=='Disabled' else [current,'Disabled']
            field['choices']=[{'label':label,'value':label} for label in labels]
    if image.invalid_tables:
        for field in schema['fields']:
            if field.get('anchor', [''])[0] == 'command':
                field.update(supported=False, unsupported_reason='Command fields are unavailable in a damaged ROM')
            if field['kind'] == 'table_status' or field.get('internal_flags', 0) & 8:
                field['read_only'] = True
    refresh_strings(data,schema['fields'])
    return schema


def _schema_files() -> tuple[tuple, ...]:
    """List captured schemas with everything that shows a file was replaced or rewritten."""
    try:
        with os.scandir(SCHEMAS) as entries:
            files = [entry for entry in entries if entry.name.endswith(('.rom.json', '.bin.json'))]
    except OSError:
        return ()
    stats = [(entry.path, entry.stat()) for entry in files]
    return tuple(sorted((path, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
                        for path, stat in stats))


_CONTAINERS = {dict, list}


def _copy_json(value: object) -> object:
    if type(value) is dict:
        return {key: _copy_json(item) for key, item in value.items()}
    if type(value) is list:
        return [_copy_json(item) for item in value]
    return value


def _copy_records(value: list[dict]) -> list[dict]:
    return [item.copy() for item in value]


def _flat(items: Iterable) -> bool:
    return _CONTAINERS.isdisjoint(map(type, items))


def _copier(value: dict | list) -> Callable:
    """Choose the cheapest full copy of a JSON container."""
    if type(value) is dict:
        return dict.copy if _flat(value.values()) else _copy_json
    if _flat(value):
        return list.copy
    if {*map(type, value)} == {dict} and _flat(chain.from_iterable(map(dict.values, value))):
        return _copy_records
    return _copy_json


class _Template:
    """A schema that hands out independent copies.

    Choosing how to copy each value once makes a copy many times faster than
    copy.deepcopy, which repeats that work for every value.
    """

    def __init__(self, schema: dict) -> None:
        self._schema = schema
        self._containers = [[(key, _copier(value)) for key, value in field.items() if type(value) in _CONTAINERS]
                            for field in schema['fields']]

    def copy(self) -> dict:
        fields = []
        for original, containers in zip(self._schema['fields'], self._containers):
            field = original.copy()
            for key, copier in containers:
                field[key] = copier(field[key])
            fields.append(field)
        return {key: fields if key == 'fields' else _copy_json(value) for key, value in self._schema.items()}


@lru_cache(maxsize=2)
def _schema_template(file: tuple, variant: int | None) -> _Template:
    schema = json.loads(Path(file[0]).read_text())
    variants = schema.pop('variants', [])
    return _Template(schema if variant is None else dict(schema, **variants[variant]))


def _identify(path: str) -> dict:
    """Read a captured schema without its fields, which are nearly all of the file.

    Each part is accepted only if it parses as a complete object on its own, so
    an unexpected key order falls back to parsing the whole file.
    """
    raw = Path(path).read_bytes()
    head, _, tail = raw.partition(b'"fields"')
    try:
        schema = json.loads(head.rstrip().rstrip(b',') + b'}')
        _, variants, last = tail.rpartition(b'"variants"')
        if variants:
            schema.update(json.loads(b'{' + variants + last))
        if {'layout', 'sample', 'header', 'pcir', 'tables'} <= schema.keys():
            return schema
    except ValueError:
        pass
    return json.loads(raw)


def _shape(tables: list[dict]) -> frozenset[tuple]:
    return frozenset((t['kind'],t['index'],t['size'],t['format'],t['revision']) for t in tables
                     if (t['kind'],t['index']) not in (('data',15),('data',22)))


@lru_cache(maxsize=2)
def _schema_index(files: tuple[tuple, ...]) -> tuple[dict, ...]:
    """Identify every captured schema, so a ROM only parses the one it uses."""
    index = []
    for file in files:
        captured = _identify(file[0])
        variants = captured.pop('variants', [])
        for variant in (None, *range(len(variants))):
            schema = captured if variant is None else dict(captured, **variants[variant])
            index.append(dict(source=(file, variant), layout=schema['layout'], sample=schema['sample'],
                              header=schema['header'], pcir=schema.get('pcir'), shape=_shape(schema['tables'])))
    return tuple(index)


def _schema_for(data: bytes, files: tuple[tuple, ...]) -> dict:
    image = Image(data, strict=False)
    layout = image.layout()
    index = _schema_index(files)
    for entry in index:
        if entry['layout']==layout:
            return _refresh_schema(data,image,_schema_template(*entry['source']).copy())

    current_shape=_shape(image.tables)
    candidates=[(len(entry['shape']-current_shape),entry) for entry in index
                if entry['header']==image.header and entry['pcir']==image.pcir
                and current_shape <= entry['shape']]
    if not candidates:
        from .legacy import firmware_sample, firmware_schema
        from .powerplay.early_fan import refresh_fields as refresh_fan
        from .legacy import refresh_firmware_fields
        sample = firmware_sample(image)
        source = next((entry['source'] for entry in index if entry['sample']==sample), None)
        if source is None:
            raise BiosError('Unsupported FirmwareInfo revision')
        schema = firmware_schema(image, _schema_template(*source).copy())
        refresh_fan(image, schema['fields'], schema['tables'])
        refresh_firmware_fields(image, schema['fields'])
        if image.invalid_tables:
            for field in schema['fields']:
                if field.get('anchor', [''])[0] == 'command':
                    field.update(supported=False, unsupported_reason='Command fields are unavailable in a damaged ROM')
        return schema
    score=min(item[0] for item in candidates)
    closest=[entry for distance,entry in candidates if distance==score]
    if len(closest)!=1:
        raise BiosError('ROM matches multiple supported field layouts')
    schema=_schema_template(*closest[0]['source']).copy()
    original={(t['kind'],t['index']):t for t in schema['tables']}
    current={(t['kind'],t['index']):t for t in image.tables}
    for field in schema['fields']:
        if 'anchor' not in field:
            continue
        kind,index,relative=field['anchor']
        if kind.endswith('_directory'):
            field['offset']=image.u16(image.header+(30 if kind=='command_directory' else 32))+relative
        elif (kind,index) in current:
            field['offset']=current[kind,index]['offset']+relative
            width=field['high_bit']//8+1 if field['kind']=='bits' else codec.WIDTHS.get(field['kind'],field.get('length',0))
            if relative+width>current[kind,index]['size'] and (kind,index)!=('data',22):
                field.update(supported=False,unsupported_reason='Field exceeds its containing table')
        else:
            field.update(supported=False,unsupported_reason='Containing table is absent')
    old_ranges={(t['offset'],t['size']) for t in original.values()}
    new_ranges={(t['offset'],t['size']) for t in current.values()}
    schema['used_length']+=sum(size for _,size in new_ranges)-sum(size for _,size in old_ranges)
    return _refresh_schema(data,image,schema)


# Exports, imports and edits revisit the same few images.
@lru_cache(maxsize=4)
def _schema(data: bytes, files: tuple[tuple, ...]) -> _Template:
    from .atom_command_fields import append_legacy
    from .identification import refresh_fields as refresh_identification
    from .vesa import append_fields
    return _Template(append_fields(data, append_legacy(data, refresh_identification(data, _schema_for(data, files)))))


def schema_for(data: bytes) -> dict:
    """Return the fields of a legacy ROM. The caller owns the result."""
    return _schema(bytes(data), _schema_files()).copy()


def _powerplay_document(data: bytes) -> dict | None:
    table = next((table for table in Image(data, strict=False).tables
                  if (table['kind'], table['index']) == ('data', 15)), None)
    if table is None or 6 <= table['size'] <= 10:
        return None
    if (table['format'], table['revision']) not in ((3, 1), (4, 1), (5, 1), (6, 1), (7, 1)):
        return None
    return powerplay.read_document(data)


def export_document(data: bytes) -> dict:
    from . import gcn, modern, rabit
    if rabit.supports(data):
        return rabit.export_document(data)
    if modern.supports(data):
        return modern.export_document(data)
    if gcn.supports(data):
        return gcn.export_document(data)
    return _export_legacy(data, schema_for(data))


def _export_legacy(data: bytes, schema: dict) -> dict:
    fields = []
    for field in schema['fields']:
        supported = field['supported']
        value = codec.read(data, field) if supported else None
        entry = {key: field[key] for key in ('path', 'tab', 'function', 'name', 'kind', 'choices')}
        entry.update(value=value, editable=supported and not field['read_only'])
        for key in ('unit', 'description', 'bits', 'source', 'optional', 'allowed_values', 'reason'):
            if key in field:
                entry[key] = field[key]
        if not supported:
            entry['unavailable_reason'] = field['unsupported_reason']
        fields.append(entry)
    from .field_hierarchy import FORMAT, export_fields
    document = dict(format=FORMAT, backend='independent',
                    source_sha256=hashlib.sha256(data).hexdigest(),
                    image_base64=base64.b64encode(data).decode(), fields=export_fields(fields),
                    decompiler=schema['decompiler'])
    diagnostics = Image(data, strict=False).diagnostics
    if diagnostics:
        document['diagnostics'] = diagnostics
    pp = _powerplay_document(data)
    if pp is not None:
        document['powerplay'] = pp
    return document


def source_bytes(document: dict) -> bytes:
    if not isinstance(document, dict) or document.get('format') != 'atombios-json':
        raise BiosError('Expected an atombios-json document')
    try:
        data = base64.b64decode(document['image_base64'], validate=True)
    except (KeyError, ValueError, TypeError, binascii.Error) as exc:
        raise BiosError('Invalid image_base64') from exc
    if hashlib.sha256(data).hexdigest() != document.get('source_sha256'):
        raise BiosError('Embedded source image does not match source_sha256')
    Image(data, strict=False)
    return data


def changes(document: dict, baseline: dict) -> list[tuple[list[int], object]]:
    incoming = document.get('fields')
    if not isinstance(incoming, list):
        raise BiosError('fields must be an array')
    expected = {tuple(field['path']): field for field in baseline['fields']}
    seen = set()
    edits = []
    for field in incoming:
        if not isinstance(field, dict) or 'value' not in field:
            raise BiosError('Every field needs path and value')
        path = field.get('path')
        if not isinstance(path, list) or [*map(type, path)] != [int, int, int]:
            raise BiosError('Field path must contain three integer indices')
        key = tuple(path)
        if key in seen:
            raise BiosError(f'Duplicate field path {path}')
        seen.add(key)
        original = expected.get(key)
        if original is None:
            raise BiosError(f'Unknown field path {path}')
        if field['value'] != original['value'] or type(field['value']) != type(original['value']):
            if not original['editable']:
                raise BiosError(f"{original['name']} is read-only or unsupported")
            edits.append((path, field['value']))
    if set(expected) - seen - {key for key, field in expected.items() if field.get('optional')
                                   and not ('decompiler' in document and key[0] == 99)}:
        raise BiosError('Fields are missing; edit values in a complete exported document')
    return edits


def _changed_offsets(before: bytes, after: bytes | bytearray) -> set[int]:
    """Compare whole blocks first. An edit changes a few bytes of the image."""
    block = 512
    return {offset for start in range(0, len(before), block)
            if before[start:start + block] != after[start:start + block]
            for offset in range(start, min(start + block, len(before)))
            if before[offset] != after[offset]}


def import_document(document: dict, *, save_mode: str = 'lossless',
                    timestamp: dt.datetime | None = None, baseline: dict | None = None) -> bytes:
    """Apply a document's edits to its embedded ROM.

    baseline is export_document() of that ROM, for callers that already hold it.
    It decides what may change, so never take it from the document being imported.
    """
    from . import gcn, modern, rabit
    if isinstance(document, dict) and document.get('format') == rabit.SCHEMA:
        return rabit.import_document(document, save_mode=save_mode, timestamp=timestamp, baseline=baseline)
    if isinstance(document, dict) and document.get('format') == modern.SCHEMA:
        return modern.import_document(document, save_mode=save_mode, timestamp=timestamp, baseline=baseline)
    if isinstance(document, dict) and document.get('format') == gcn.SCHEMA:
        return gcn.import_document(document, save_mode=save_mode, timestamp=timestamp, baseline=baseline)
    data = source_bytes(document)
    schema = schema_for(data)
    if baseline is None:
        baseline = _export_legacy(data, schema)
    from .field_hierarchy import field_paths, resolve_fields
    paths = field_paths(schema['fields'])
    document = dict(document, fields=resolve_fields(document.get('fields'), paths))
    baseline = dict(baseline, fields=resolve_fields(baseline['fields'], paths))
    edits = changes(document, baseline)
    by_path = {tuple(field['path']): field for field in schema['fields']}
    mirrored = {}
    for path, value in edits:
        field = by_path[tuple(path)]
        if field.get('mirror_offsets'):
            try:
                numeric = codec._numeric(value, field)
            except ValueError as exc:
                raise BiosError(f"{field['name']}: {exc}") from exc
            owner = tuple(field['mirror_offsets'])
            if owner in mirrored and mirrored[owner] != numeric:
                raise BiosError('Conflicting PCI Device ID aliases')
            mirrored[owner] = numeric
    pp_payload = None
    pp_ranges = set()
    if 'powerplay' in document:
        if 'powerplay' not in baseline:
            raise BiosError('This ROM has no supported PowerPlay table')
        pp_payload = powerplay.write_table(data, document['powerplay'])
        pp_start = baseline['powerplay']['source']['table_offset']
        for name, section in baseline['powerplay']['sections'].items():
            incoming = document['powerplay']['sections'][name]
            pairs = [(section.get('header'), incoming.get('header'))]
            pairs.extend(zip(section['records'], incoming['records']))
            for original, candidate in pairs:
                if original is None:
                    continue
                for field_name, field in original['fields'].items():
                    if candidate['fields'][field_name]['value'] != field['value']:
                        start = pp_start + field['offset']
                        pp_ranges.update(range(start, start + field['bits'] // 8))
    result = bytearray(data)
    table_edits=[(path,value) for path,value in edits if by_path[tuple(path)]['kind']=='table_status']
    graph_edits=[(path,value) for path,value in edits if by_path[tuple(path)].get('internal_flags',0)&8]
    if pp_ranges and (graph_edits or table_edits):
        raise BiosError('Apply PowerPlay edits separately from structural table changes, then export again')
    if len(graph_edits)+len(table_edits)>1:
        raise BiosError('Apply one structural table or display graph change per import, then export again')
    edits=[(path,value) for path,value in edits if not by_path[tuple(path)].get('internal_flags',0)&8 and by_path[tuple(path)]['kind']!='table_status']+graph_edits
    if graph_edits or table_edits:
        Image(data)
        result.extend(b'\xff'*max(0,0x19000-len(result)))
    edits.sort(key=lambda edit: not by_path[tuple(edit[0])].get('required_prefix'))
    assigned = {}
    output_size=schema.get('save_size', 0)
    for path, value in edits:
        field = by_path[tuple(path)]
        if field.get('runtime')=='save_size':
            size=codec._numeric(value,field)
            if size not in (0,64):
                raise BiosError('BIOS size adjustment must be Original size (0) or 64K (64)')
            if save_mode!='atombios':
                raise BiosError('BIOS size adjustment requires --save-mode atombios')
            output_size=size*1024
            continue
        before = bytes(result)
        try:
            codec.write(result, field, value)
            if field.get('required_prefix')=='113-':
                refresh_strings(result,schema['fields'])
                from .identification import refresh_fields as refresh_identification
                refresh_identification(result, schema)
        except (ValueError, OverflowError, UnicodeError) as exc:
            raise BiosError(f"{field['name']}: {exc}") from exc
        masks = {}
        if field['kind'] in codec.WIDTHS:
            width = codec.WIDTHS[field['kind']]
            mask = ((1 << (field['high_bit'] - field['low_bit'] + 1)) - 1) << field['low_bit'] if field['kind'] == 'bits' else (1 << (8 * width)) - 1
            masks = {field['offset'] + i: (mask >> (8 * i)) & 255 for i in range(width)}
        for offset in sorted(masks.keys() | _changed_offsets(before, result)):
            old, new = before[offset], result[offset]
            if field.get('required_prefix') and not field['offset']<=offset<field['offset']+len(value.encode('latin1'))+1:
                continue
            mask = masks.get(offset, old ^ new)
            if mask:
                if offset in pp_ranges:
                    raise BiosError(f'Conflicting overlapping PowerPlay and field edits at {offset:#x}')
                previous_mask, previous_value = assigned.get(offset, (0, 0))
                if (previous_value ^ new) & previous_mask & mask:
                    raise BiosError(f'Conflicting overlapping edits at {offset:#x}')
                assigned[offset] = (previous_mask | mask, (previous_value & ~mask) | (new & mask))
    if pp_ranges:
        # Only apply changed bytes; independent scalar edits elsewhere in this table survive.
        original_payload = bytes.fromhex(baseline['powerplay']['table']['raw_hex'])
        for index, (old, new) in enumerate(zip(original_payload, pp_payload)):
            if old != new:
                result[pp_start + index] = new
    if graph_edits:
        image=Image(data)
        obj=image.table('data',22)
        start,size=obj['offset'],obj['size']
        original=bytearray(result[start:start+size])
        field=by_path[tuple(graph_edits[0][0])]
        width=codec.WIDTHS[field['kind']]
        relative=field['offset']-start
        original[relative:relative+width]=data[field['offset']:field['offset']+width]
        try:
            payload=object_edit.rebuild(bytes(original),bytes(result[start:start+size]))
            result, schema['used_length']=replace_table(result,'data',22,payload,schema['used_length'])
        except (ValueError,StopIteration) as exc:
            raise BiosError(f'Display graph edit: {exc}') from exc
    if table_edits:
        path,value=table_edits[0]
        result,schema['used_length']=table_status.apply(result,by_path[tuple(path)],value,schema['used_length'])
    if save_mode == 'lossless':
        if graph_edits or table_edits:
            length=max(len(data),((schema['used_length']+511)//512)*512)
            return bytes(result[:length])
        if any(path[0] in (103, 104) or by_path[tuple(path)]['function'] == 'TV Standard'
               for path, _ in edits):
            size = Image(data, strict=False).image_size
            result[0x21] = (result[0x21] - sum(result[:size])) & 255
        return bytes(result)
    if save_mode != 'atombios':
        raise BiosError('Unknown save mode')
    if not all(key in schema for key in ('save_size', 'firmware_revision', 'used_length')):
        raise BiosError('Native normalization metadata is unavailable for this ROM layout; use lossless save mode')
    if schema.get('native_layout_repair'):
        from .native_repair import repair_commands
        result, schema['used_length'] = repair_commands(bytes(result))
    return normalize_save(bytes(result), timestamp or dt.datetime.now(),
                          output_size=output_size or ((schema['used_length']+511)//512)*512, firmware_revision=schema['firmware_revision'],
                          used_length=schema['used_length'])
