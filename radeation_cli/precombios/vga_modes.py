"""Video parameter records of ATI BIOSes from the EGA Wonder to the mach64 CT.

The BIOS keeps the standard 64-byte VGA parameter record of each mode: text size, sequencer, Misc output, CRT
controller, attribute controller and graphics controller. ATI uses spare bits for its extended registers and the clock
selection (mach64 BIOS Kit, BIO-C012XX1-05, appendix D-4).

The EGA Wonder has the CRT controller of an EGA and another clock selection. ega_modes.py has its rules.
"""
import re

from . import ega_modes
from .ega_modes import CRTC, MISC, SEQUENCER
from ..binary import BiosError

RECORD = 64
FLAGS, SELECT = 7, 8
EXTENSION = 0x37  # ATI's bits in the first four graphics registers
# Graphics registers 4 to 8 of a record
TAIL = re.compile(rb'(?=\0[\0\x10\x20\x30\x40\x50].[\0\x01\x05\x0f]\xff)', re.DOTALL)
COLUMNS = {40, 80, 94, 100, 128, 132}
# Modes of the entries of the standard table. Text modes have entries for 200, 350 and 400 lines.
MODES = {**{index: f'{index:02X}' for index in range(8)}, 0x0d: '0D', 0x0e: '0E', 0x0f: '0F', 0x10: '10', 0x11: '0F',
         0x12: '10', 0x13: '00', 0x14: '01', 0x15: '02', 0x16: '03', 0x17: '00-01', 0x18: '02-03', 0x19: '07',
         0x1a: '11', 0x1b: '12', 0x1c: '13'}
MAXIMUM_DOT_CLOCK = 8000
MINIMUM_LINE_RATE = 30  # kHz. VGA monitors start at 31.5 kHz.
# mach64: map a record to an entry of the frequency table. Without other bits, the BIOS divides it by 2 or by 1.
SELECT_SOURCE = re.compile(rb'\x8a\x67\x05\x8a\x47\x09\x25\x0c\xc0\xc1\xe8\x02\x0c(?P<half>[\0\x10])')


def _minimum_line_rate(clock: dict) -> int:
    return ega_modes.MINIMUM_LINE_RATE if clock['kind'] == 'ega' else MINIMUM_LINE_RATE


def _is_record(entry, clock: dict) -> bool:
    total, active, blank, _, sync = entry[CRTC:CRTC + 5]
    total |= (entry[EXTENSION + 3] & 0x40) << 2
    return (len(entry) == RECORD and entry[0] in COLUMNS and entry[6] & 15 in (1, 3, 6, 15) and not entry[FLAGS] & 0x3c
            and not any(value & 15 for value in entry[EXTENSION:EXTENSION + 4]) and entry[EXTENSION + 7] in (0, 1, 5, 15)
            and all(value < 0x40 for value in entry[0x23:0x33])
            and 19 <= active <= min(blank, sync) and max(blank, sync) < total + 5
            and (clock['kind'] != 'ega' or ega_modes.has_clock(entry))
            and entry[0] * 2 // (active + 1) in (1, 2, 4) and entry[0] * 2 % (active + 1) == 0)


def _character(entry) -> int:
    """Return the width of a character clock in pixels.

    ATI's planar 1024x768 modes show 16 pixels in each, and some packed modes show 4.
    """
    dots = 8 if entry[SEQUENCER] & 1 else 9
    return dots * entry[0] // (entry[CRTC + 1] + 1)


def _horizontal_total(entry, clock: dict) -> int:
    if clock['kind'] == 'ega':
        return ega_modes.horizontal_total(entry)
    return (entry[CRTC] | (entry[EXTENSION + 3] & 0x40) << 2) + 5


def _vertical(entry, clock: dict, register: int, bit8: int, bit9: int) -> int:
    if clock['kind'] == 'ega':
        return ega_modes.vertical(entry, register, bit8)
    overflow = entry[CRTC + 7]
    return entry[CRTC + register] | (overflow >> bit8 & 1) << 8 | (overflow >> bit9 & 1) << 9


def _lines(entry, clock: dict) -> int:
    """The CRT controller can count every second line."""
    if clock['kind'] == 'ega':
        return ega_modes.lines(entry)
    return 2 if entry[CRTC + 0x17] & 4 else 1


def _selection(entry, clock: dict) -> tuple[int, int]:
    """Return the index of the clock source and the divider."""
    if clock['kind'] == 'ega':
        return ega_modes.selection(entry), 1
    flags, misc = entry[SELECT], entry[MISC] >> 2 & 3
    divider = (entry[SEQUENCER] >> 6) + 1
    if clock['kind'] == 'table':  # mach64: index into the frequency table of the BIOS
        return ((flags >> 7) << 3 | (flags >> 6 & 1) << 2 | misc,
                1 if flags & 0x20 else divider if flags & 0xc0 else clock['divider'])
    if clock['kind'] == 'crystals':
        index = (flags >> 7) << 2 | misc
    else:
        index = (flags >> 6 & 1) << 3 | (~flags >> 7 & 1) << 2 | misc
    if divider == 1 and misc < 2 and not flags & clock['masks'][0] and not entry[EXTENSION] & clock['masks'][1]:
        divider = clock['divider']
    return index, divider


def _pixel_clock(entry, clock: dict) -> int:
    index, divider = _selection(entry, clock)
    halved = bool(entry[SEQUENCER] & 8) + (_character(entry) < 8)
    return round(clock['frequencies'][index] / divider / (1 << halved))


def _options(entry, clock: dict) -> dict[tuple[int, int], bytes]:
    """Map each selectable clock to the record that selects it with the fewest changed bits."""
    if clock['kind'] == 'ega':
        return {(index, 1): record for index, record in ega_modes.options(entry, clock['frequencies']).items()}
    result = {}
    flags = 0xe0 if clock['kind'] == 'table' else 0xc0
    for select in range(0, 0x100, flags & -flags):
        for divider in range(4):
            for misc in range(4):
                record = bytearray(entry)
                record[SELECT] = entry[SELECT] & ~flags | select
                record[SEQUENCER] = entry[SEQUENCER] & 0x3f | divider << 6
                record[MISC] = entry[MISC] & ~0x0c | misc << 2
                option = _selection(record, clock)
                frequency = clock['frequencies'][option[0]]
                cost = sum((entry[at] ^ record[at]).bit_count() for at in (SEQUENCER, SELECT, MISC))
                if cost and (not frequency or frequency // option[1] > MAXIMUM_DOT_CLOCK):
                    continue
                if option not in result or cost < result[option][0]:
                    result[option] = cost, bytes(record)
    return {option: record for option, (_, record) in result.items()}


def _interlaced(entry, clock: dict) -> bool:
    if clock['kind'] == 'ega':
        return ega_modes.interlaced(entry)
    # The boards with crystals reach 1024x768 only interlaced.
    return bool(entry[FLAGS] & 0x40 or clock['kind'] == 'crystals' and (entry[SELECT] & 0x30 == 0x30 or entry[0] == 128))


def _refresh(entry, clock: dict) -> tuple[float, float]:
    """Return the line rate in kHz and the frame rate in Hz."""
    line = _pixel_clock(entry, clock) * 10 / (_horizontal_total(entry, clock) * _character(entry))
    return line, line * 1000 / ((_vertical(entry, clock, 6, 0, 5) + 2) * _lines(entry, clock))


def find_sources(image, load: re.Pattern, skip: int = 0) -> dict | None:
    """Find the table of pixel clocks that a mach64 BIOS programs, skip bytes after the one its power-on code loads."""
    loads, selections = list(load.finditer(image)), list(SELECT_SOURCE.finditer(image))
    if len(loads) != 1 or not selections:
        return None
    table = int.from_bytes(loads[0]['table'], 'little') + skip
    if not 0x50 <= table <= len(image) - 32:
        return None
    return dict(kind='table', divider=2 if selections[0]['half'] == b'\x10' else 1, masks=[0, 0], table=table,
                frequencies=[int.from_bytes(image[at:at + 2], 'little') for at in range(table, table + 32, 2)])


def add_sources(clock: dict, add, minimum: int, maximum: int) -> None:
    """Add the frequencies that a mach64 BIOS programs for the pixel clock sources of VGA modes."""
    for index, frequency in enumerate(clock['frequencies']):
        if frequency:
            item = add(f'pll.source.{index}', 'Pixel clock sources', f'Pixel clock source {index}', clock['table'] + 2 * index, 2,
                       unit='10 kHz', description='All VGA modes that select this source change. The PLL rounds the frequency.')
            item.update(minimum=minimum, maximum=maximum)


def find(image, clock: dict) -> list[dict]:
    """Return the records for analog monitors, or those for all monitors of an EGA Wonder, in ROM order.

    VGA BIOSes also have tables for digital CGA, EGA and monochrome monitors. These are left out, because their default
    divider depends on the connected monitor.
    """
    offsets = [match.start() - 0x3b for match in TAIL.finditer(image) if match.start() >= 0x50 + 0x3b]
    tables = []
    for offset in offsets:
        if not _is_record(image[offset:offset + RECORD], clock):
            continue
        for table in tables:
            gap = offset - table[-1]
            if gap == RECORD or gap % RECORD == 0 and gap <= 4 * RECORD and offset >> 12 == table[-1] >> 12:
                table.append(offset)
                break
        else:
            tables.append([offset])
    records, minimum = [], _minimum_line_rate(clock)
    for number, table in enumerate(table for table in tables if len(table) > 1):
        rates = [_refresh(image[offset:offset + RECORD], clock)[0] for offset in table]
        if rates[0] < minimum:
            continue
        standard = image[table[0]] == 40 and len(table) > 24
        for offset, rate in zip(table, rates):
            if rate >= minimum:
                index = (offset - table[0]) // RECORD
                # Only a BIOS for VGA monitors has the standard VGA modes after the EGA modes.
                known = standard and (index < 0x17 or clock['kind'] != 'ega' or image[0x44] == ord('M'))
                records.append(dict(offset=offset, table=number, mode=MODES.get(index) if known else None))
    return records


def add_fields(image, modes: dict, add, reason: str | None = None) -> None:
    """Add the fields of each record. A reason makes them read-only."""
    clock, records = modes['clock'], modes['records']
    ega = clock['kind'] == 'ega'
    for index, location in enumerate(records):
        at, mode = location['offset'], location['mode']
        entry = image[at:at + RECORD]
        character, lines = _character(entry), _lines(entry, clock)
        active = (entry[CRTC + 1] + 1) * character, (_vertical(entry, clock, 0x12, 1, 6) + 1) * lines
        colors = 'text' if not entry[0x33] & 1 else ''
        title = (f"CRT mode {index}: {active[0]}x{active[1]}" + (f' {entry[0]}-column {colors}' if colors else '')
                 + (f', mode {mode}' if mode else ''))

        def field(key: str, name: str, offset: int, value: int, *, minimum: int = 0, maximum: int = 0,
                  divisor: int = 1, fixed: str | None = None, **kwargs) -> dict:
            why = reason or fixed
            item = add(f'display.modes.{index}.{key}', title, name, at + offset, 1, editable=not why, reason=why, **kwargs)
            item['value'] = value
            if maximum:
                item.update(minimum=minimum, maximum=maximum)
            if divisor > 1:
                item['divisor'] = divisor
            return item

        size, scan = 'The mode defines the resolution', 'The mode defines the scan type'
        total, base = _horizontal_total(entry, clock), ega_modes.TOTAL_BASE if ega else 5
        above = 256 if total - base > 255 else 0
        item = field('h_total', 'Horizontal total', CRTC, total * character, unit='pixels', divisor=character,
                     minimum=(above + base) * character, maximum=(above + base + 255) * character)
        if mode:
            item['mode'] = mode
        if ega:
            item['sync_wrap'] = ega_modes.SYNC_WRAP * character
        field('h_active', 'Horizontal active', CRTC + 1, active[0], unit='pixels', maximum=4096, fixed=size)
        field('h_sync_start', 'Horizontal sync start', CRTC + 4, entry[CRTC + 4] * character, unit='pixels',
              divisor=character, minimum=character, maximum=255 * character)
        field('h_sync_width', 'Horizontal sync width', CRTC + 5, _sync_width(entry, clock) * character,
              unit='pixels', bits=5, divisor=character, minimum=character, maximum=31 * character)
        field('v_total', 'Vertical total', CRTC + 6, (_vertical(entry, clock, 6, 0, 5) + 2) * lines, unit='lines',
              divisor=lines, minimum=2 * lines, maximum=(513 if ega else 1025) * lines,
              description='Interlaced modes count the lines of both fields.')
        field('v_active', 'Vertical active', CRTC + 0x12, active[1], unit='lines', maximum=2048, fixed=size)
        field('v_sync_start', 'Vertical sync start', CRTC + 0x10, _vertical(entry, clock, 0x10, 2, 7) * lines, unit='lines',
              divisor=lines, minimum=lines, maximum=(511 if ega else 1023) * lines)
        field('v_syncwidth', 'Vertical sync width', CRTC + 0x11,
              ((entry[CRTC + 0x11] - entry[CRTC + 0x10] & 15) or 16) * lines, unit='lines', bits=4, divisor=lines,
              minimum=lines, maximum=16 * lines)
        field('pixclk', 'Pixel clock', MISC, _pixel_clock(entry, clock), unit='10 kHz', maximum=0xffff,
              fixed='Follows from the clock selection')
        choices = []
        for (source, divider), record in _options(entry, clock).items():
            pixclk = _pixel_clock(record, clock)
            choices.append(dict(value=source << 2 | divider - 1, clock=pixclk, label=(
                f"{pixclk / 100:.2f} MHz ({clock['frequencies'][source] / 100:.2f} MHz source {source}"
                + (f' / {divider})' if divider > 1 else ')'))))
        choices.sort(key=lambda choice: (choice['clock'], choice['value']))
        selected, divider = _selection(entry, clock)
        item = field('clock_select', 'Pixel clock selection', SELECT, selected << 2 | divider - 1, bits=8,
                     description='Clock source and divider of the mode.')
        item['allowed_values'] = [choice['value'] for choice in choices]
        item['choices'] = choices
        for key, name, offset, low, value in (
                ('hsync_polarity', 'Horizontal sync polarity', MISC, 6, None),
                ('vsync_polarity', 'Vertical sync polarity', MISC, 7, None),
                ('interlace', 'Interlaced', FLAGS, 6, int(_interlaced(entry, clock))),
                ('double_scan', 'Double scan', *((CRTC + 0x17, 4) if ega else (CRTC + 9, 7)), None)):
            item = field(key, name, offset, entry[offset] >> low & 1 if value is None else value, low=low, bits=1,
                         fixed=None if offset == MISC else scan)
            item['choices'] = [dict(value=bit, label=label) for bit, label in
                               enumerate(('Positive', 'Negative') if offset == MISC else ('No', 'Yes'))]


def _set_vertical(entry: bytearray, clock: dict, value: int, register: int, bit8: int, bit9: int) -> None:
    if clock['kind'] == 'ega':
        return ega_modes.set_vertical(entry, value, register, bit8)
    entry[CRTC + register] = value & 255
    entry[CRTC + 7] = entry[CRTC + 7] & ~(1 << bit8 | 1 << bit9) | (value >> 8 & 1) << bit8 | (value >> 9 & 1) << bit9


def _sync_width(entry, clock: dict) -> int:
    """Return the length of the horizontal sync pulse in characters."""
    return ega_modes.sync_width(entry) if clock['kind'] == 'ega' else entry[CRTC + 5] - entry[CRTC + 4] & 31


def import_fields(result: bytearray, modes: dict, fields: list[dict], values: list[object]) -> None:
    """Validate and write the records with a changed value."""
    records = {}
    for field, value in zip(fields, values):
        prefix, _, key = field['path'].rpartition('.')
        if prefix.startswith('display.modes.'):
            records.setdefault(prefix, []).append((key, field, value))
    for prefix, record in records.items():
        changed = {key: value for key, field, value in record
                   if value != field['value'] or type(value) is not type(field['value'])}
        if not changed:
            continue
        wrap = 0
        for key, field, value in record:
            wrap = field.get('sync_wrap', wrap)
            if key not in changed:
                continue
            if not field['editable']:
                raise BiosError(f"{field['path']} is read-only")
            if 'allowed_values' in field:
                if type(value) is not int or value not in field['allowed_values']:
                    raise BiosError(f"{field['path']} requires one of {field['allowed_values']}")
                continue
            minimum, maximum = field.get('minimum', 0), field.get('maximum', 1)
            divisor = field.get('divisor', 1)
            if type(value) is not int or not minimum <= value <= maximum or value % divisor:
                raise BiosError(f"{field['path']} must be an integer in {minimum}..{maximum}"
                                + (f' divisible by {divisor}' if divisor > 1 else ''))
        mode = {key: value for key, _, value in record}
        for axis, width in (('h', 'h_sync_width'), ('v', 'v_syncwidth')):
            active, start, total = (mode[f'{axis}_{key}'] for key in ('active', 'sync_start', 'total'))
            if ({f'{axis}_total', f'{axis}_sync_start', width} & changed.keys()
                    and not (active <= start < total and start + mode[width] <= total + (wrap if axis == 'h' else 0))):
                raise BiosError(f'{prefix}: {axis}_sync_start must not precede the end of the active area, '
                                'and the sync pulse must end within the total')
        at = modes['records'][int(prefix.rsplit('.', 1)[1])]['offset']
        entry, clock = bytearray(result[at:at + RECORD]), modes['clock']
        ega = clock['kind'] == 'ega'
        if 'clock_select' in changed:
            option = mode['clock_select'] >> 2, (mode['clock_select'] & 3) + 1
            entry = bytearray(_options(entry, clock)[option])
        character, lines = _character(entry), _lines(entry, clock)
        # Keep the distance between the end of blanking and the end of the line or frame.
        if ega:
            ega_modes.set_totals(entry, mode['h_total'] // character, mode['v_total'] // lines, prefix)
        elif 'h_total' in changed:
            total = mode['h_total'] // character
            blank = entry[CRTC + 3] & 31 | entry[CRTC + 5] >> 2 & 32
            length = (blank - entry[CRTC + 2] & 63) + total - _horizontal_total(entry, clock)
            if not 0 < length < 64:
                raise BiosError(f'{prefix}.h_total: The horizontal blanking must last 1 to 63 characters')
            blank = entry[CRTC + 2] + length
            entry[CRTC] = total - 5 & 255
            entry[CRTC + 3] = entry[CRTC + 3] & ~31 | blank & 31
            entry[CRTC + 5] = entry[CRTC + 5] & 127 | (blank & 32) << 2
        if 'v_total' in changed and not ega:
            total = mode['v_total'] // lines - 2
            length = (entry[CRTC + 0x16] - entry[CRTC + 0x15] & 255) + total - _vertical(entry, clock, 6, 0, 5)
            if not 0 < length < 256:
                raise BiosError(f'{prefix}.v_total: The vertical blanking must last 1 to 255 lines')
            entry[CRTC + 0x16] = entry[CRTC + 0x15] + length & 255
            _set_vertical(entry, clock, total, 6, 0, 5)
        if ega and {'h_total', 'h_sync_start', 'h_sync_width'} & changed.keys():
            ega_modes.set_horizontal_sync(entry, mode['h_sync_start'] // character, mode['h_sync_width'] // character, prefix)
        elif {'h_sync_start', 'h_sync_width'} & changed.keys():
            entry[CRTC + 4] = mode['h_sync_start'] // character
            entry[CRTC + 5] = entry[CRTC + 5] & ~31 | (mode['h_sync_start'] + mode['h_sync_width']) // character & 31
        if {'v_sync_start', 'v_syncwidth'} & changed.keys():
            _set_vertical(entry, clock, mode['v_sync_start'] // lines, 0x10, 2, 7)
            entry[CRTC + 0x11] = entry[CRTC + 0x11] & ~15 | (mode['v_sync_start'] + mode['v_syncwidth']) // lines & 15
        entry[MISC] = entry[MISC] & 0x3f | mode['hsync_polarity'] << 6 | mode['vsync_polarity'] << 7
        if _refresh(entry, clock)[0] < _minimum_line_rate(clock):
            raise BiosError(f'{prefix}: The horizontal frequency must be at least {_minimum_line_rate(clock)} kHz')
        result[at:at + RECORD] = entry
