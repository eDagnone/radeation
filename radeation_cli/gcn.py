"""Independent full-image JSON and fixed-width edits for GCN ATOM BIOSes."""
import base64
import binascii
from datetime import datetime
import hashlib
from itertools import repeat
import json
from types import NoneType

from .binary import BiosError, Image
from .gcn_fields import Fields
from .gcn_tables import STRUCTURAL
from . import powerplay, vbe7

SCHEMA = 'atombios-bios-v2'


def supports(data: bytes) -> bool:
    image = Image(data, strict=False)
    tables = {(table['kind'], table['index']): table for table in image.tables}
    pp = tables.get(('data', 15), {})
    vram = tables.get(('data', 28), {})
    return ((pp.get('format'), pp.get('revision')) in ((6, 1), (7, 1))
            and (vram.get('format'), vram.get('revision')) in ((2, 1), (2, 2)))


def pci_images(data: bytes | bytearray) -> list[dict[str, int | bool]]:
    result = []
    offset = 0
    while True:
        if offset + 26 > len(data) or data[offset:offset + 2] != b'\x55\xaa':
            raise BiosError(f'Invalid PCI image header at {offset:#x}')
        pcir = offset + int.from_bytes(data[offset + 24:offset + 26], 'little')
        if pcir < offset + 26 or pcir + 24 > len(data) or data[pcir:pcir + 4] != b'PCIR':
            raise BiosError(f'Invalid PCI image directory at {pcir:#x}')
        size = int.from_bytes(data[pcir + 16:pcir + 18], 'little') * 512
        if not size or offset + size > len(data) or pcir + 24 > offset + size:
            raise BiosError('PCI image length exceeds its containing ROM')
        last = bool(data[pcir + 21] & 128)
        result.append(dict(offset=offset, size=size, pcir=pcir,
                           code_type=data[pcir + 20], last=last))
        if last:
            return result
        offset += size


def export_document(data: bytes) -> dict:
    return _export(data)


def _export(data: bytes, previous: tuple[bytes, dict] | None = None) -> dict:
    """Export a ROM. previous is another ROM and its export, which then shares its VRAM fields if they are the same."""
    from . import gcn_commands, gcn_tables, gcn_vram, atom_command_fields
    if not supports(data):
        raise BiosError('Unsupported GCN PowerPlay/VRAM table revisions')
    image = Image(data)
    images = pci_images(data)
    if images[0]['code_type'] != 0:
        raise BiosError('The first ATOM image must be a legacy PCI image')
    legacy_end = images[0]['size']
    ranges = [(image.header, image.u16(image.header))]
    for slot in (30, 32):
        master = image.u16(image.header + slot)
        if master:
            ranges.append((master, image.u16(master)))
    ranges.extend((table['offset'], table['size']) for table in image.tables)
    if any(offset + size > legacy_end for offset, size in ranges):
        raise BiosError('ATOM table or directory extends outside the legacy PCI image')
    fields = Fields(data)
    gcn_tables.parse(image, fields)
    pp = vbe7.append_fields(data, fields)
    if previous and gcn_vram.inputs(image) == gcn_vram.inputs(Image(previous[0])):
        fields.reuse([field for field in previous[1]['fields'] if field['path'].startswith('vram/')])
    else:
        gcn_vram.parse(image, fields)
    gcn_commands.parse(image, fields)
    decompiler = atom_command_fields.append_fields(data, fields)
    atom_command_fields.constrain_fields(data, fields.items)
    if max([field['offset'] + field['size'] for field in fields.items]) > legacy_end:
        raise BiosError('Decoded field extends outside the legacy PCI image')
    tables = [dict(table, name=gcn_tables.table_name(table), raw_hex=image.span(table['offset'], table['size']).hex())
              for table in image.tables]
    return dict(format=SCHEMA, backend='independent',
                source=dict(sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                            image_base64=base64.b64encode(data).decode()),
                pci_images=images, tables=tables, fields=fields.items, decompiler=decompiler,
                powerplay=pp or powerplay.read_document(data))


def source_bytes(document: dict) -> bytes:
    if not isinstance(document, dict) or document.get('format') != SCHEMA:
        raise BiosError(f'Expected an {SCHEMA} document')
    source = document.get('source')
    if not isinstance(source, dict):
        raise BiosError('Missing BIOS source identity')
    try:
        data = base64.b64decode(source['image_base64'], validate=True)
    except (KeyError, TypeError, ValueError, binascii.Error) as error:
        raise BiosError('Invalid embedded BIOS image') from error
    if len(data) != source.get('size') or hashlib.sha256(data).hexdigest() != source.get('sha256'):
        raise BiosError('Embedded BIOS does not match source identity')
    return data


def encode_field(field: dict, value: int | str, original: bytes) -> tuple[bytes, bytes]:
    kind = field['kind']
    size = field['size']
    if kind == 'int':
        bits, low, signed = field['bits'], field['low'], field['signed']
        minimum = -(1 << (bits - 1)) if signed else 0
        maximum = (1 << (bits - int(signed))) - 1
        if type(value) is not int or not minimum <= value <= maximum:
            raise BiosError(f"{field['path']} must be an integer in {minimum}..{maximum}")
        mask = ((1 << bits) - 1) << low
        encoded = (int.from_bytes(original, 'little') & ~mask) | ((value << low) & mask)
        return encoded.to_bytes(size, 'little'), mask.to_bytes(size, 'little')
    if type(value) is not str:
        raise BiosError(f"{field['path']} must be a string")
    if kind == 'bytes':
        try:
            encoded = bytes.fromhex(value)
        except ValueError as error:
            raise BiosError(f"{field['path']} requires hexadecimal bytes") from error
        if len(encoded) != size:
            raise BiosError(f"{field['path']} requires exactly {size} bytes")
    elif kind == 'string':
        try:
            encoded = value.encode('latin1')
        except UnicodeEncodeError as error:
            raise BiosError(f"{field['path']} requires Latin-1 text") from error
        limit = size - 1 if field['padding'] == 'spaces' else size
        if b'\0' in encoded or len(encoded) > limit:
            raise BiosError(f"{field['path']} requires at most {limit} bytes without NUL")
        if field['padding'] == 'spaces':
            encoded = encoded.ljust(size - 1, b' ') + b'\0'
        elif len(encoded) < size:
            encoded = encoded + b'\0' + original[len(encoded) + 1:]
    else:
        raise BiosError(f'Unknown field kind {kind}')
    return encoded, b'\xff' * size


def checksum(data: bytes | bytearray, images: list[dict[str, int | bool]]) -> bytes:
    result = bytearray(data)
    size = images[0]['size']
    result[0x21] = (result[0x21] - sum(result[:size])) & 255
    return bytes(result)


# The exported field keys that hold neither strings nor value, choices and allowed_values.
_KEY_TYPES = dict(offset=int, size=int, low=int, bits=int, editable=bool, signed=bool)


def _identical(proposed: dict, baseline: dict, edited: list[int]) -> bool:
    """Compare documents as JSON, given the indices of the fields that did not already equal the baseline's.

    == takes True and 1.0 for 1, so the numbers in every field also need the type that exports give them.
    Documents can differ here and still be the same JSON, so JSON has the last word on any difference.
    """
    fields, expected = proposed['fields'], baseline['fields']
    if (proposed.keys() == baseline.keys() and all(fields[index] == expected[index] for index in edited)
            and all(powerplay.identical(proposed[key], baseline[key]) for key in baseline if key != 'fields')
            and all({kind, NoneType}.issuperset(map(type, map(dict.get, fields, repeat(key))))
                    for key, kind in _KEY_TYPES.items())
            and powerplay.identical([field['source'] for field in fields if 'source' in field],
                                    [field['source'] for field in expected if 'source' in field])):
        return True
    return json.dumps(proposed, sort_keys=True) == json.dumps(baseline, sort_keys=True)


def import_document(document: dict, *, save_mode: str = 'lossless',
                    timestamp: datetime | None = None, baseline: dict | None = None) -> bytes:
    return apply_document(document, save_mode=save_mode, timestamp=timestamp, baseline=baseline)[0]


def apply_document(document: dict, *, save_mode: str = 'lossless', timestamp: datetime | None = None,
                   baseline: dict | None = None) -> tuple[bytes, dict]:
    """Import a document and also return export_document() of the output, which the import checks anyway.

    The export is read-only, because it can share fields with the baseline, or be the baseline itself.
    """
    if save_mode not in ('lossless', 'vbe7') or timestamp is not None:
        raise BiosError('GCN BIOS imports support lossless or vbe7 saves without timestamps')
    data = source_bytes(document)
    if baseline is None:
        baseline = export_document(data)
    # Neither the document nor the baseline may change: copy each field before modifying it.
    proposed = dict(document)
    incoming = proposed.get('fields')
    if isinstance(incoming, list):
        incoming = proposed['fields'] = list(incoming)
    older_document = 'decompiler' not in proposed
    proposed.setdefault('decompiler', baseline['decompiler'])
    if older_document and isinstance(incoming, list):
        supplied_paths = {field.get('path') for field in incoming if isinstance(field, dict)}
        incoming.extend(field for field in baseline['fields']
                        if field['path'].startswith('command_constants/') and field['path'] not in supplied_paths)
    if isinstance(incoming, list):
        supplied = {field.get('path') for field in incoming if isinstance(field, dict)}
        absent = [path for path in vbe7.PATHS if path not in supplied]
        for index, field in enumerate(baseline['fields'] if absent else ()):
            if field['path'] in absent:
                incoming.insert(index, field)
    if not isinstance(incoming, list) or len(incoming) != len(baseline['fields']):
        raise BiosError('Edit values in a complete exported fields array')
    result = bytearray(data)
    assigned = {}
    requested_voltage = {}
    shape = vbe7.layout(data, required=save_mode == 'vbe7', document=baseline['powerplay'])

    def assign(offset, encoded, masks) -> None:
        for index, (value, mask) in enumerate(zip(encoded, masks)):
            position = offset + index
            old_mask, old_value = assigned.get(position, (0, 0))
            if (old_value ^ value) & old_mask & mask:
                raise BiosError(f'Conflicting overlapping edits at {position:#x}')
            result[position] = (result[position] & ~mask) | (value & mask)
            assigned[position] = (old_mask | mask, (old_value & ~mask) | (value & mask))

    edited = [index for index, (field, candidate) in enumerate(zip(baseline['fields'], incoming))
              if candidate != field or type(candidate['value']) is not type(field['value'])]
    for index in edited:
        field, candidate = baseline['fields'][index], incoming[index]
        if not isinstance(candidate, dict) or 'value' not in candidate:
            raise BiosError('Every field requires its original metadata and a value')
        value = candidate['value']
        if value != field['value'] or type(value) is not type(field['value']):
            if not field['editable']:
                raise BiosError(f"{field['path']} is read-only")
            start, size = field['offset'], field['size']
            encoded, masks = encode_field(field, value, data[start:start + size])
            if field['path'] in vbe7.PATHS:
                requested_voltage[field['path']] = value
            else:
                assign(start, encoded, masks)
        candidate = incoming[index] = dict(candidate, value=field['value'])
        # Earlier exports marked the VESA refresh byte as structural.
        if (field['path'].startswith('board/tables/3/timings/')
                and field['name'] == 'refresh_rate' and field['editable']
                and candidate.get('editable') is False and candidate.get('reason') == STRUCTURAL):
            candidate['editable'] = True
            del candidate['reason']
        if (field['path'].startswith('board/strings/')
                and field['path'].rsplit('/', 1)[1] not in ('0', '4', '8')
                and candidate.get('editable') is False and field['editable']):
            candidate['editable'] = True
        if 'description' in field:
            candidate.setdefault('description', field['description'])
        for key in ('choices', 'allowed_values'):
            if key in field:
                candidate[key] = field[key]
            else:
                candidate.pop(key, None)
    payload = powerplay.write_table(data, proposed.get('powerplay'), voltage_data=bytes(result),
                                    original=baseline['powerplay'])
    start = baseline['powerplay']['source']['table_offset']
    for index, (old, new) in enumerate(zip(data[start:start + len(payload)], payload)):
        if old != new:
            assign(start + index, bytes([new]), bytes([old ^ new]))
    proposed['powerplay'] = baseline['powerplay']
    if not _identical(proposed, baseline, edited):
        raise BiosError('BIOS source or field metadata changed; edit values only')
    if shape is not None:
        vbe7.finish(data, result, shape, assign, compatibility=save_mode == 'vbe7')
        vbe7.validate_voltage_edits(data, result, shape, requested_voltage)
        for at, encoded in vbe7.voltage_patches(data, shape, requested_voltage, clock_data=result, normalize=save_mode == 'vbe7'):
            assign(at, encoded, b'\xff' * len(encoded))
    if bytes(result) == data and save_mode == 'lossless':
        return data, baseline
    if save_mode == 'vbe7':
        result[0x21] = (result[0x21] - sum(result[:data[2] * 512])) & 255
        output = bytes(result)
    else:
        output = checksum(result, baseline['pci_images'])
    refreshed = _export(output, (data, baseline))
    from .gcn_tables import has_references, validate_edits
    resized = len(baseline['fields']) != len(refreshed['fields'])
    changed = [pair for pair in zip(baseline['fields'], refreshed['fields']) if pair[0] != pair[1]]
    if resized or any(has_references(fields) for fields in zip(*changed)):
        validate_edits(baseline['fields'], refreshed['fields'])
    from .atom_command_fields import constrain_fields
    constraints = [dict(original) for original, _ in changed]
    constrain_fields(output, constraints)
    for (original, field), constraint in zip(changed, constraints):
        if (field['value'] != original['value'] and 'allowed_values' in constraint
                and field['value'] not in constraint['allowed_values']):
            raise BiosError(f"{field['path']} must be one of {constraint['allowed_values']}")
    before, after = [[{k: v for k, v in field.items() if k not in ('value', 'choices', 'allowed_values')}
                      for field in fields] for fields in zip(*changed)] or ([], [])
    expected_images = baseline['pci_images']
    if save_mode == 'vbe7' and result[expected_images[0]['pcir'] + 21] & 128:
        expected_images = [dict(expected_images[0], last=True)]
    if resized or before != after or expected_images != refreshed['pci_images']:
        raise BiosError('Edits change the discovered BIOS layout')
    return output, refreshed
