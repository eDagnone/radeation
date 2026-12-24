"""Bounded legacy ATOM identification strings and mirrored device IDs."""
from .binary import Image


_TEXT = ((2242015011, 1, 'Controller Type'),
         (2242015007, 7, 'BIOS Revision'),
         (None, 6, 'Copyright'),
         (2242015010, 2, 'Bus Type'),
         (2242015009, 3, 'Memory Type'),
         (2242015005, 9, 'Changelist'),
         (2242015004, 10, 'Build number'),
         (2242015003, 12, 'Config file'))


def _strings(data: bytes | bytearray, image: Image) -> list[tuple[int, int]]:
    start = data[0x6e]
    limit = min(image.header, image.pcir, image.image_size)
    if not 0x70 <= start < limit:
        return []
    spans = []
    for index in range(13):
        if index >= 8 and (start >= limit or data[start] == 0):
            break
        end = data.find(b'\0', start, limit)
        if end < 0:
            if index < 8:
                return []
            break
        spans.append((start, end - start))
        start = end + 1
    return spans if data[spans[0][0]:spans[0][0] + 4] == b'113-' else []


def _add(fields: list[dict], index: int, name: str, offset: int, kind: str = 'string') -> dict:
    field = dict(path=[0, 90, index], tab='ID', function='BIOS Identifications',
                 name=name, offset=offset, kind=kind, radix=10, choices=[], ext_flags=0,
                 supported=True, read_only=False, unsupported_reason='', optional=True)
    fields.append(field)
    return field


def refresh_fields(data: bytes | bytearray, schema: dict) -> dict:
    """Enrich only validated storage locations, retaining captured field paths."""
    image = Image(data, strict=False)
    fields = schema['fields']
    spans = _strings(data, image)
    date = next((f for f in fields if f.get('id') == 2242015012
                 and f['kind'] == 'string' and f['offset'] == 0x50), None)
    if date is None:
        date = next((f for f in fields if f.get('identification') == 'date'), None)
    if spans:
        if date is None:
            date = _add(fields, 0, 'Date and Time', 0x50)
        date.update(length=14, fixed_width=True, identification='date', supported=True, read_only=False,
                    unsupported_reason='')
        for index, (identity, string_index, name) in enumerate(_TEXT, 1):
            if string_index >= len(spans):
                continue
            offset, length = spans[string_index]
            field = next((f for f in fields if f['kind'] == 'string' and
                          ((identity is not None and (f.get('id') == identity or f.get('identification') == string_index)) or
                           (identity is None and f.get('identification') == 'copyright'))), None)
            if not length:
                if field:
                    field.update(supported=False, unsupported_reason='Identification string is empty')
                continue
            if field is None:
                field = _add(fields, index, name, offset)
            field.update(offset=offset, length=length, supported=True, read_only=False,
                         unsupported_reason='', identification='copyright' if identity is None else string_index,
                         description='Descriptive BIOS text; changing this does not change hardware configuration. Storage capacity and string terminators are preserved.')
        for identity, string_index in ((2242015013, 0), (2242015010, 2),
                                        (2242015009, 3), (2242015008, 4)):
            for field in fields:
                if field.get('id') == identity and field['kind'] == 'string':
                    field['offset'], field['length'] = spans[string_index]
    else:
        for field in fields:
            if field.get('id') in (2242015013, 2242015011, 2242015010,
                                   2242015009, 2242015008, 2242015007) or field.get('identification'):
                field.update(supported=False, unsupported_reason='Unrecognized identification string chain')
    strap = next((f for f in fields if f.get('id') in (2242007000, 2242009000) and f['kind'] == 'u16'), None)
    pci = next((f for f in fields if f.get('id') in (2242007001, 2242009001) and f['kind'] == 'u16'
                and f['offset'] == image.pcir + 6), None)
    if strap and pci:
        offset = strap['offset']
        valid = (0x70 <= offset and offset + 2 <= data[0x6e] and
                 data[offset:offset + 2] == data[image.pcir + 6:image.pcir + 8])
        for field in (pci, strap):
            if valid:
                field.update(supported=True, read_only=False, unsupported_reason='',
                             mirror_offsets=[image.pcir + 6, offset])
            else:
                field.update(read_only=True)
    return schema
