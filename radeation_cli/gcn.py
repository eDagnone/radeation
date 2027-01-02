"""Independent full-image JSON and fixed-width edits for GCN ATOM BIOSes."""
import base64
import binascii
from datetime import datetime
import hashlib
import json

from .binary import BiosError, Image
from .gcn_fields import Fields
from . import powerplay, vbe7

SCHEMA = 'atombios-bios-v2'
# The chip loads the subsystem ID from its boot straps at reset: the offset and lowest bit of the device and the vendor.
SUBSYSTEM_STRAPS = (((0x74, 1), (0x80, 1)),  # HD 7000
                    ((0x74, 1), (0x7c, 1)),  # R7 260, R9 290
                    ((0x78, 1), (0x80, 6)))  # R9 285 to RX 590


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
        # Dumps made through a driver often end after the legacy image, without the UEFI image that it announces.
        if result and offset >= len(data):
            return result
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
    from . import gcn_commands, gcn_tables, gcn_vram, memory_channels, shader_limits
    from .atombios import command_fields as atom_command_fields, regulators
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
    vbe7.append_fields(data, fields)
    regulators.append_gcn(image, fields)
    gcn_vram.parse(image, fields)
    memory_channels.append_fields(image, fields)
    shader_limits.append_fields(image, fields)
    gcn_commands.parse(image, fields)
    decompiler = atom_command_fields.append_fields(data, fields)
    atom_command_fields.constrain_fields(data, fields.items)
    if any(field['offset'] + field['size'] > legacy_end for field in fields.items):
        raise BiosError('Decoded field extends outside the legacy PCI image')
    tables = [dict(table, name=gcn_tables.table_name(table), raw_hex=image.span(table['offset'], table['size']).hex())
              for table in image.tables]
    return dict(format=SCHEMA, backend='independent',
                source=dict(sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                            image_base64=base64.b64encode(data).decode()),
                pci_images=images, tables=tables, fields=fields.items, decompiler=decompiler,
                powerplay=powerplay.read_document(data))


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


def _update_subsystem_straps(data: bytes, result: bytearray) -> None:
    """Copy an edited subsystem ID from the ROM header to the boot straps."""
    header = Image(data).header
    old, new = ([int.from_bytes(rom[header + at:header + at + 2], 'little') for at in (26, 24)] for rom in (data, result))
    layouts = [layout for layout in SUBSYSTEM_STRAPS if old == [
        int.from_bytes(data[at:at + 4], 'little') >> low & 0xffff for at, low in layout]]
    if old == new or len(layouts) != 1:
        return
    for (at, low), value in zip(layouts[0], new):
        word = int.from_bytes(result[at:at + 4], 'little')
        result[at:at + 4] = (word & ~(0xffff << low) | value << low).to_bytes(4, 'little')


def checksum(data: bytes | bytearray, images: list[dict[str, int | bool]]) -> bytes:
    result = bytearray(data)
    size = images[0]['size']
    result[0x21] = (result[0x21] - sum(result[:size])) & 255
    return bytes(result)


# The field keys that hold numbers. value is checked separately.
_NUMBERS = ('offset', 'size', 'low', 'bits', 'editable', 'signed', 'source')


def _same_json(proposed: dict, baseline: dict) -> bool:
    """Compare complete documents. JSON is slow, so it only decides when they differ in some way."""
    fields, expected = proposed['fields'], baseline['fields']
    # == ignores number types: it takes True and 1.0 for 1.
    if fields == expected and powerplay.identical(
            [dict(proposed, fields=[field.get(key) for key in _NUMBERS for field in fields])],
            [dict(baseline, fields=[field.get(key) for key in _NUMBERS for field in expected])]):
        return True
    return json.dumps(proposed, sort_keys=True) == json.dumps(baseline, sort_keys=True)


def import_document(document: dict, *, save_mode: str = 'lossless',
                    timestamp: datetime | None = None, baseline: dict | None = None) -> bytes:
    from . import shader_limits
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
    if not isinstance(incoming, list) or len(incoming) != len(baseline['fields']):
        raise BiosError('Edit values in a complete exported fields array')
    result = bytearray(data)
    assigned = {}
    requested_voltage = {}
    disabled_units = {}
    shape = vbe7.layout(data, required=save_mode == 'vbe7')

    def assign(offset, encoded, masks) -> None:
        for index, (value, mask) in enumerate(zip(encoded, masks)):
            position = offset + index
            old_mask, old_value = assigned.get(position, (0, 0))
            if (old_value ^ value) & old_mask & mask:
                raise BiosError(f'Conflicting overlapping edits at {position:#x}')
            result[position] = (result[position] & ~mask) | (value & mask)
            assigned[position] = (old_mask | mask, (old_value & ~mask) | (value & mask))

    for index, (field, candidate) in enumerate(zip(baseline['fields'], incoming)):
        if not isinstance(candidate, dict) or 'value' not in candidate:
            raise BiosError('Every field requires its original metadata and a value')
        value = candidate['value']
        if value == field['value'] and type(value) is type(field['value']):
            if candidate == field:
                continue
        else:
            if not field['editable']:
                raise BiosError(f"{field['path']} is read-only")
            start, size = field['offset'], field['size']
            encoded, masks = encode_field(field, value, data[start:start + size])
            if field['path'] in vbe7.PATHS:
                requested_voltage[field['path']] = value
            elif field['path'].startswith(shader_limits.ENGINE):
                disabled_units[field['path']] = value
            else:
                assign(start, encoded, masks)
        candidate = incoming[index] = dict(candidate, value=field['value'])
        for key in ('choices', 'allowed_values'):
            if key in field:
                candidate[key] = field[key]
            else:
                candidate.pop(key, None)
    for at, encoded in shader_limits.patches(data, disabled_units):
        assign(at, encoded, b'\xff')
    pp = proposed.get('powerplay')
    payload = powerplay.write_table(data, pp, voltage_data=bytes(result))
    table = Image(data).table('data', 15)
    start = table['offset']
    for index, (old, new) in enumerate(zip(data[start:start + table['size']], payload)):
        if old != new:
            assign(start + index, bytes([new]), bytes([old ^ new]))
    proposed['powerplay'] = baseline['powerplay']
    if not _same_json(proposed, baseline):
        raise BiosError('BIOS source or field metadata changed; edit values only')
    if shape is not None:
        vbe7.finish(data, result, shape, assign, compatibility=save_mode == 'vbe7')
        vbe7.validate_voltage_edits(data, result, shape, requested_voltage)
        for at, encoded in vbe7.voltage_patches(data, shape, requested_voltage, clock_data=result, normalize=save_mode == 'vbe7'):
            assign(at, encoded, b'\xff' * len(encoded))
    if bytes(result) == data and save_mode == 'lossless':
        return data
    if save_mode == 'vbe7':
        result[0x21] = (result[0x21] - sum(result[:data[2] * 512])) & 255
        output = bytes(result)
    else:
        _update_subsystem_straps(data, result)
        output = checksum(result, baseline['pci_images'])
    refreshed = export_document(output)
    from .atombios import regulators
    # The regulator levels follow from the raw fields of the same table, so edits to these can add or remove levels.
    # The VBE7 voltages disappear when no clock record uses their IDs.
    paths = [{field['path'] for field in document['fields']} for document in (baseline, refreshed)]
    optional = (paths[0] ^ paths[1]) & set(vbe7.PATHS)
    old_fields, new_fields = ([field for field in document['fields']
                               if not field['path'].startswith(regulators.PREFIX) and field['path'] not in optional]
                              for document in (baseline, refreshed))
    from .gcn_tables import validate_edits
    validate_edits(old_fields, new_fields)
    from .atombios.command_fields import constrain_fields
    changed = [pair for pair in zip(old_fields, new_fields) if pair[0] != pair[1]]
    constraints = [dict(original) for original, _ in changed]
    constrain_fields(output, constraints)
    for (original, field), constraint in zip(changed, constraints):
        if (field['value'] != original['value'] and 'allowed_values' in constraint
                and field['value'] not in constraint['allowed_values']):
            raise BiosError(f"{field['path']} must be one of {constraint['allowed_values']}")
    before = [{k: v for k, v in field.items() if k not in ('value', 'choices', 'allowed_values')} for field, _ in changed]
    after = [{k: v for k, v in field.items() if k not in ('value', 'choices', 'allowed_values')} for _, field in changed]
    expected_images = baseline['pci_images']
    if save_mode == 'vbe7' and result[expected_images[0]['pcir'] + 21] & 128:
        expected_images = [dict(expected_images[0], last=True)]
    if (len(old_fields) != len(new_fields) or before != after
            or expected_images != refreshed['pci_images']):
        raise BiosError('Edits change the discovered BIOS layout')
    return output
