"""ATOM StandardVESA_Timing 1.1, packed ATOM_MODE_TIMING records."""
from .binary import Image

WORDS = ('h_total', 'h_active', 'h_sync_start', 'h_sync_width',
         'v_total', 'v_active', 'v_sync_start', 'v_syncwidth', 'pixclk')
FLAGS = ('HORIZONTAL_CUTOFF', 'HSYNC_POLARITY', 'VSYNC_POLARITY', 'VERTICAL_CUTOFF',
         'H_REPLICATIONBY2', 'V_REPLICATIONBY2', 'COMPOSITESYNC', 'INTERLACE', 'DOUBLECLOCK')


def append_fields(data, schema):
    image = Image(data, strict=False)
    tables = {t['index']: t for t in image.tables if t['kind'] == 'data'}
    append_tv(image, tables, schema)
    table = tables.get(3)
    if not table or (table['format'], table['revision']) != (1, 1):
        return schema
    size = table['size'] - 4
    start = table['offset'] + 4
    if size <= 0 or size % 32 or start + size > image.image_size:
        return schema
    # UtilityPipeLine is executable code without a standard sized table header.
    if any(t is not table and t['offset'] < start + size and t['offset'] + t['size'] > start
           for t in image.tables if (t['kind'], t['index']) != ('data', 0)):
        return schema

    def add(row, slot, name, offset, bits=16, readonly: bool = False, bit=None) -> None:
        schema['fields'].append(dict(
            path=[103, row, slot], tab='Displays', function=f'VESA {row}' if row >= 0 else 'Limits',
            name=name, kind={16: 'u16', 8: 'u8', 1: 'bits'}[bits], bits=bits,
            offset=offset, low_bit=bit, high_bit=bit, supported=True, read_only=readonly,
            optional=True, ext_flags=0, choices=[]))

    for row in range(size // 32):
        base = start + row * 32
        for i, name in enumerate(WORDS):
            add(row, i, name, base + 2 * i)
        for i, flag in enumerate(FLAGS):
            add(row, 9 + i, flag, base + 18, 1, bit=i)
        for i, side in enumerate(('right', 'left', 'bottom', 'top')):
            add(row, 18 + i, 'overscan_' + side, base + 20 + 2 * i)
        add(row, 22, 'mode_num', base + 30, 8, readonly=True)
        add(row, 23, 'refresh_rate', base + 31, 8)
    fw = tables.get(4)
    if fw and fw['format'] == 1 and fw['revision'] in (1, 2, 3, 4) and fw['size'] >= 74:
        add(-1, 0, 'max_pixel_clock', fw['offset'] + 72, readonly=True)
    return schema


def append_rabit(data, fields) -> None:
    """Share the same record offsets with the early ATOM exporter."""
    for field in append_fields(data, {'fields': []})['fields']:
        if field['function'] == 'TV':
            key = 'displays/tv/' + field['name'].lower().replace(' ', '_').replace('-', '_')
            entry = fields.add(key, 'TV', field['name'], field['offset'], 1,
                               bits=field['bits'], low=field['low_bit'] or 0)
            entry['choices'] = field['choices']
            if 'allowed_values' in field:
                entry['allowed_values'] = field['allowed_values']
            continue
        row = field['path'][1]
        name = field['name']
        group = f'VESA {row}' if row >= 0 else 'Limits'
        fields.add(f'displays/{group.lower().replace(" ", "_")}/{name.lower()}',
                   group, name, field['offset'], 2 if field['bits'] != 8 else 1,
                   bits=field['bits'], low=field['low_bit'] or 0, editable=not field['read_only'])


def append_tv(image, tables, schema) -> None:
    # ATOM_ANALOG_TV_INFO v1.1/v1.2 share a header. Later ROMs reuse slot 8.
    tv = tables.get(8)
    if not tv or (tv['format'], tv['revision'], tv['size']) not in ((1, 1, 72), (1, 2, 92)):
        return
    start = tv['offset']
    if start + tv['size'] > image.image_size:
        return
    names = ('GPIO pin detection', 'NTSC', 'NTSC-J', 'PAL', 'PAL-M', 'PAL-CN', 'PAL-N', 'PAL-60', 'SECAM')
    if not any(f.get('offset') == start + 5 and f['supported'] for f in schema['fields']):
        schema['fields'].append(dict(path=[104, 0, 0], tab='Displays', function='TV',
            name='Standard', kind='u8', bits=8, offset=start + 5, low_bit=None, high_bit=None,
            supported=True, read_only=False, optional=True, ext_flags=0,
            allowed_values=list(range(len(names))), choices=[dict(value=i, label=n) for i, n in enumerate(names)]))
    for bit, name in enumerate(names[1:]):
        schema['fields'].append(dict(path=[104, 1, bit], tab='Displays', function='TV',
            name='Support ' + name, kind='bits', bits=1, offset=start + 4, low_bit=bit, high_bit=bit,
            supported=True, read_only=False, optional=True, ext_flags=0,
            choices=[dict(value=0, label='Disabled'), dict(value=1, label='Enabled')]))
