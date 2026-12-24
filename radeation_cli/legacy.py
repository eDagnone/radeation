"""Revision-scoped legacy data fields, independent of board and command placement."""
from copy import deepcopy

from .binary import BiosError

FIRMWARE_SAMPLES = {
    (1, 4): 'HD3450.Asus.512.080905.rom',
    (2, 1): 'HD5870.Asus.1024.090914.rom',
    (2, 2): 'HD6970.ATI.2048.101124.rom',
}
FIRMWARE_FIELDS = {2242003002: (8, 4), 2242003001: (12, 4), 2242003000: (46, 2)}


def refresh_firmware_fields(image, fields) -> None:
    table = next((t for t in image.tables if (t['kind'], t['index']) == ('data', 4)), None)
    device = image.u16(image.pcir + 6)
    if (device & 0xfff0) not in (0x94c0, 0x9580):
        return
    if table is None or (table['format'], table['revision']) != (1, 4):
        return
    for index, (relative, name) in enumerate(((36, 'ASIC maximum engine clock'),
                                               (40, 'ASIC maximum memory clock'))):
        if relative + 4 > table['size']:
            continue
        offset = table['offset'] + relative
        field = next((field for field in fields if field.get('offset') == offset
                      and field['kind'] == 'u32'), None)
        if field is None:
            field = dict(path=[1, 91, index], tab='Performance', function='ASIC clock limits',
                         name=name, offset=offset, kind='u32', radix=10, choices=[], ext_flags=0,
                         supported=True, read_only=False, unsupported_reason='',
                         anchor=['data', 4, relative], optional=True)
            fields.append(field)
        field.update(unit='10 kHz', bits=32,
                     description='FirmwareInfo 1.4 ASIC clock limit. 100 storage units = 1 MHz.',
                     source=dict(kind='data', index=4, relative=relative, offset=offset, size=4, bits=32))


def firmware_schema(image, schemas) -> dict:
    table = image.table('data', 4)
    sample = FIRMWARE_SAMPLES.get((table['format'], table['revision']))
    template = next((schema for schema in schemas if schema['sample'] == sample), None)
    if template is None:
        raise BiosError('Unsupported FirmwareInfo revision')
    fields = []
    for original in template['fields']:
        spec = FIRMWARE_FIELDS.get(original['id'])
        if spec is None:
            continue
        relative, width = spec
        if relative + width > table['size']:
            continue
        field = deepcopy(original)
        field['offset'] = table['offset'] + relative
        field['anchor'] = ['data', 4, relative]
        fields.append(field)
    if not fields:
        raise BiosError('FirmwareInfo has no complete supported scalar fields')
    return dict(layout=image.layout(), tables=image.tables, header=image.header,
                pcir=image.pcir, fields=fields)
