"""CRT mode timing tables of Rage and COMBIOS Radeon BIOSes.

Each record holds the CRT controller values and pixel clock of one resolution and refresh rate. The mach64 layout
is documented in ATI's RAGE PRO Programmer's Guide (PRG-215R3, table A-9). Rage 128 and Radeon reorder a few
bytes.
"""
import re

from .binary import BiosError
from .combios.controls import MACH64_REFRESH, REFRESH

# Look up a record by its index: BX <= table size in words, then BX = word table[BX].
ACCESSOR = re.compile(rb'\x81\xfb(?P<words>..)\x7f.\xd1\xe3\x2e\x8b\x9f(?P<table>..)', re.DOTALL)
# Registers get bit 8 of the horizontal total if its low byte does not exceed the active width.
WIDE_TOTAL = b'\x3a\x46\x07\x77\x02\xb4\x01'
# Rage 128 and Radeon: table length and record size in words.
COMBIOS_TABLE = re.compile(rb'\xbb(?P<words>..)\xb9(?P<stride>[\x0a\x0f])\0\xe8..\x74\x06\xbb\x96\0\xb9\x0f\0'
                           rb'\x89\x5e.\x89\x4e.\xb9\0\0', re.DOTALL)

# Mode 0xE5 (400x600) selects the 800x600 record, whose horizontal values and clock are then halved.
HALVED_MODE = re.compile(rb'\x80\xfd\xe5\x75.\xb5\x6a', re.DOTALL)

MODES = {0x12: '640x480', 0x6a: '800x600', 0x55: '1024x768', 0x83: '1280x1024', 0x84: '1600x1200'}
# Refresh rates of the bits in the record's refresh mask.
RATES = {resolution: dict(zip(values, rates)) for resolution, values, rates in MACH64_REFRESH}
RATES['1600x1200'] = {4: 60, 1: 75}
COMBIOS_RATES = {resolution: dict(zip(values, rates)) for resolution, values, rates in REFRESH}

# Name, label, byte offset. Horizontal values are stored in characters of 8 pixels, minus 1.
HORIZONTAL = (('h_total', 'Horizontal total', 6), ('h_active', 'Horizontal active', 7),
              ('h_sync_start', 'Horizontal sync start', 8))
VERTICAL = (('v_total', 'Vertical total', 10), ('v_active', 'Vertical active', 12),
            ('v_sync_start', 'Vertical sync start', 14))


def _u16(data, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], 'little')


def find_mach64(image) -> dict | None:
    matches = list(ACCESSOR.finditer(image))
    if len(matches) != 1:
        return None
    match = matches[0]
    table = _check(image, dict(offset=_u16(match['table'], 0), count=_u16(match['words'], 0) // 15, stride=30,
                               mode=3, flags=5, polarity=5, sync_bits=5, wide_total=WIDE_TOTAL in image))
    # The code follows the table.
    return table if table and table['offset'] + table['count'] * 30 == match.start() else None


def find_combios(image, header: int) -> dict | None:
    matches = list(COMBIOS_TABLE.finditer(image))
    if len(matches) != 1:
        return None
    words, stride = _u16(matches[0]['words'], 0), matches[0]['stride'][0]
    return _check(image, dict(offset=_u16(image, header + 0x2e), count=words // stride, stride=2 * stride,
                              mode=0, flags=4, polarity=7, sync_bits=6, wide_total=False))


def _check(image, table: dict) -> dict | None:
    """Return the table if each record has a clock and the marker bit of the refresh mask."""
    start, stride = table['offset'], table['stride']
    if not table['count'] or start < 0x50 or start + table['count'] * stride > len(image):
        return None
    if any(not image[at + 2] & 0x80 or _u16(image, at + 18) in (0, 0xffff)
           for at in range(start, start + table['count'] * stride, stride)):
        return None
    return table


def _h_total(image, table: dict, at: int) -> int:
    total = image[at + 6]
    return (total + 1 + (256 if table['wide_total'] and total <= image[at + 7] else 0)) * 8


def _rate(image, table: dict, at: int) -> int | None:
    rates = RATES if table['mode'] == 3 else COMBIOS_RATES
    return rates.get(MODES.get(image[at + table['mode']]), {}).get(image[at + 2] & 0x7f)


def available_rates(image, table: dict | None) -> dict[str, set[int]]:
    """Return the refresh masks that have a record, for each resolution."""
    result = {}
    if table:
        for index in range(table['count']):
            at = table['offset'] + index * table['stride']
            if image[at + table['mode']] in MODES:
                result.setdefault(MODES[image[at + table['mode']]], set()).add(image[at + 2] & 0x7f)
    return result


def pixel_clock_minimum(data, header: int, pll: int) -> int:
    """Return the lowest clock of COMBIOS cards: the PLL minimum divided by the largest post divider."""
    divider = 12 if data[header] < 7 else 16  # Rage 128 and Radeon 7200 have no divider of 16.
    return -(-int.from_bytes(data[pll + 0x12:pll + 0x16], 'little') // divider)


def add_fields(image, table: dict, add, maximum_clock: int, minimum_clock: int = 1) -> None:
    halved = HALVED_MODE.search(image) is not None
    for index in range(table['count']):
        at = table['offset'] + index * table['stride']
        rate = _rate(image, table, at)
        interlaced = bool(image[at + table['flags']] & 2)
        resolution = f"{(image[at + 7] + 1) * 8}x{_u16(image, at + 12) + 1}"
        title = f"{index}: {resolution}" + (f' {rate} Hz' if rate else '') + (' interlaced' if interlaced else '')

        unused = halved and image[at + table['mode']] == 0xe5

        def field(key: str, name: str, offset: int, size: int = 1, value: int | None = None, **kwargs) -> dict:
            if unused:
                kwargs.update(editable=False, reason='The BIOS uses half the width of the selected 800x600 mode instead')
            item = add(f'display.modes.{index}.{key}', 'CRT mode ' + title, name, at + offset, size, **kwargs)
            if value is not None:
                item['value'] = value
            return item

        field('mode_num', 'Mode number', table['mode'], editable=False)
        if rate:
            field('refresh_rate', 'Refresh rate', 2, value=rate, bits=7, unit='Hz', editable=False,
                  description='The refresh setting that selects this record.')
        for key, name, offset in HORIZONTAL:
            fixed = key == 'h_active'
            item = field(key, name, offset, unit='pixels', editable=not fixed,
                         value=_h_total(image, table, at) if key == 'h_total' else (image[at + offset] + 1) * 8,
                         reason='The mode number defines the resolution' if fixed else None)
            item.update(minimum=8, maximum=4096 if key == 'h_total' and table['wide_total'] else 2048, divisor=8)
        width = field('h_sync_width', 'Horizontal sync width', 9, bits=table['sync_bits'], unit='pixels')
        limit = ((1 << table['sync_bits']) - 1) * 8
        width.update(value=width['value'] * 8, minimum=8, maximum=limit, divisor=8)
        for key, name, offset in VERTICAL:
            fixed = key == 'v_active'
            item = field(key, name, offset, 2, value=_u16(image, at + offset) + 1, unit='lines', editable=not fixed,
                         reason='The mode number defines the resolution' if fixed else None)
            item.update(minimum=1, maximum=2048)
        field('v_syncwidth', 'Vertical sync width', 16, bits=5, unit='lines')['minimum'] = 1
        clock = field('pixclk', 'Pixel clock', 18, 2, unit='10 kHz')
        clock.update(minimum=min(minimum_clock, clock['value']), maximum=max(maximum_clock, clock['value']))
        for key, name, offset, low, editable in (
                ('hsync_polarity', 'Horizontal sync polarity', 9, table['polarity'], True),
                ('vsync_polarity', 'Vertical sync polarity', 16, table['polarity'], True),
                ('interlace', 'Interlaced', table['flags'], 1, False),
                ('double_scan', 'Double scan', table['flags'], 0, False)):
            item = field(key, name, offset, low=low, bits=1, editable=editable,
                         reason=None if editable else 'The mode number defines the scan type')
            labels = ('Positive', 'Negative') if editable else ('No', 'Yes')
            item['choices'] = [dict(value=value, label=label) for value, label in enumerate(labels)]


def import_fields(result, table: dict | None, fields: list[dict], values: list[object]) -> None:
    """Validate and write the records with a changed value."""
    records = {}
    for field, value in zip(fields, values):
        prefix, _, key = field['path'].rpartition('.')
        if prefix.startswith('display.modes.'):
            records.setdefault(prefix, []).append((key, field, value))
    for prefix, record in records.items():
        changed = [item for item in record if item[2] != item[1]['value'] or type(item[2]) is not type(item[1]['value'])]
        if not changed:
            continue
        for _, field, value in changed:
            if not field['editable']:
                raise BiosError(f"{field['path']} is read-only")
            minimum, maximum = field.get('minimum', 0), field.get('maximum', (1 << field['bits']) - 1)
            divisor = field.get('divisor', 1)
            if type(value) is not int or not minimum <= value <= maximum or value % divisor:
                raise BiosError(f"{field['path']} must be an integer in {minimum}..{maximum}"
                                + (f' divisible by {divisor}' if divisor > 1 else ''))
        mode = {key: value for key, _, value in record}
        for axis, width in (('h', 'h_sync_width'), ('v', 'v_syncwidth')):
            active, start, total = (mode[f'{axis}_{key}'] for key in ('active', 'sync_start', 'total'))
            if not active + (8 if axis == 'h' else 0) <= start <= total - mode[width]:
                raise BiosError(f'{prefix}: {axis}_sync_start must not precede the end of the active area, '
                                'and the sync pulse must end within the total')
        if table['wide_total'] and mode['h_total'] > mode['h_active'] + 2048:
            raise BiosError(f"{prefix}.h_total must not exceed the active width by more than 2048")
        at = table['offset'] + int(prefix.rsplit('.', 1)[1]) * table['stride']
        result[at + 6] = mode['h_total'] // 8 - 1 & 255
        result[at + 8] = mode['h_sync_start'] // 8 - 1
        flag = 1 << table['polarity']
        for offset, bits, width, polarity in (
                (9, table['sync_bits'], mode['h_sync_width'] // 8, mode['hsync_polarity']),
                (16, 5, mode['v_syncwidth'], mode['vsync_polarity'])):
            result[at + offset] = (result[at + offset] & ~(flag | (1 << bits) - 1)
                                   | width | (flag if polarity else 0))
        for offset, value in ((10, mode['v_total'] - 1), (14, mode['v_sync_start'] - 1), (18, mode['pixclk'])):
            result[at + offset:at + offset + 2] = value.to_bytes(2, 'little')
