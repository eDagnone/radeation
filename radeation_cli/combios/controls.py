"""Bounded control locations recovered from RadEdit 1.1D's core and GUI."""
import re
import struct

from ..binary import BiosError

HEADER_REVISIONS = (b'\x04\xa0', b'\x05\xa0', b'\x07\xa0', b'\x08\xa0')
PLL_INTERPRETER = bytes.fromhex('b9e8032eac8ad80adb7503e9')
REFRESH = (
    ('640x480', (0, 1, 2, 16), (60, 72, 75, 85)),
    ('800x600', (8, 4, 2, 1, 16), (56, 60, 72, 75, 85)),
    ('1024x768', (8, 4, 2, 1, 16), (87, 60, 70, 75, 85)),
    ('1280x1024', (16, 8, 4, 2, 1, 32), (43, 47, 60, 70, 75, 85)),
)
MACH64_REFRESH = (('640x480', (0, 0x40, 0x20, 0x10), (60, 72, 75, 85)), *REFRESH[1:])


def _readers(data, size) -> tuple:
    def span(offset, width):
        if offset < 0x50 or offset + width > size:
            raise BiosError('RadEdit control exceeds the PCI image')
        return data[offset:offset + width]

    def word(offset):
        return int.from_bytes(span(offset, 2), 'little')

    def unique(pattern, name):
        matches = list(re.finditer(pattern, data[0x100:size], re.DOTALL))
        if len(matches) > 1:
            raise BiosError(f'Ambiguous {name} native code signature')
        return matches[0].start() + 0x100 if matches else None

    return span, word, unique


def discover_display(data, size) -> dict:
    """Return the locations of the VGA fonts and of the refresh defaults."""
    span, word, unique = _readers(data, size)

    fonts = {}
    native_regions = []
    alternate_region = None
    match = unique(b'\xb9\x0e\x00\xeb.\xbd..\xb9\x08\x00\xeb.\xbd..\xb9\x10\x00\xeb', 'VGA font')
    if match is not None:
        native_regions.append((match, 21))
        for name, relative, width in (('8x8', 6, 2048), ('8x16', 14, 4096)):
            offset = word(match + relative)
            span(offset, width)
            fonts[name] = dict(offset=offset, size=width)
    # The EGA Wonder has no 8x16 font.
    match = unique(b'\x8e\xc0\xbd..\xb9\x0e\x00\xeb.\x8c\xc8\x8e\xc0\xbd..\xb9\x08\x00\xeb', 'EGA font')
    if match is not None:
        native_regions.append((match, 20))
        for name, relative, width in (('8x14', 3, 3584), ('8x8', 15, 2048)):
            offset = word(match + relative)
            span(offset, width)
            fonts[name] = dict(offset=offset, size=width)
    alternates = []
    match = unique(b'\x32\xff\x8a\xdc\xbe..\x80\xfb\x10\x74.\xbe..\x80\xfb\x0e\x74', 'alternate font')
    if match is not None and '8x16' in fonts:
        native_regions.append((match, 20))
        start = word(match + 5)
        if start != fonts['8x16']['offset']:
            position = start
            seen = set()
            while span(position, 1)[0]:
                glyph = data[position]
                if glyph in seen:
                    raise BiosError('Duplicate alternate VGA glyph')
                seen.add(glyph)
                span(position, 17)
                alternates.append(dict(offset=position + 1, glyph=glyph))
                position += 17
            alternate_region = [start, position + 1 - start]
    refresh = unique(b'\x55\x83\xec[\x10\x20]\x8b\xec(?:\xc6\x46..){5}(?:\x8c\xd2\x8b\xfd|\x8b\xfd\x8c\xd2)\xb3\x01', 'display refresh')
    if refresh is not None:
        native_regions.append((refresh, 32))
        displacements = [data[refresh + 8 + i * 4] for i in range(5)]
        if len(set(displacements)) != 5:
            raise BiosError('Display refresh stores overlap')
    return dict(fonts=fonts, alternates=alternates, refresh=refresh, scripts=[], feedback=None, timing=[],
                native_regions=native_regions, alternate_region=alternate_region, inactive=[])


def discover(data, header, size) -> dict:
    """Return control locations; values are read separately when saving."""
    span, word, unique = _readers(data, size)
    controls = discover_display(data, size)
    native_regions = controls['native_regions']
    starts = []
    header_size = data[header + 6]
    for relative in (0x46, 0x52):
        if header_size >= relative + 2:
            pointer = word(header + relative)
            if pointer:
                starts.append(pointer)
    interpreter = unique(re.escape(PLL_INTERPRETER), 'PLL interpreter')
    if interpreter is not None:
        native_regions.append((interpreter, len(PLL_INTERPRETER) + 2))
        if data[interpreter - 3] == 0xbe:
            starts.append(word(interpreter - 2))
        else:
            for match in re.finditer(b'\xbe..\xe8..', data[0x100:size], re.DOTALL):
                at = match.start() + 0x100
                target = (word(at + 4) + at + 6) & 0xffff
                if interpreter - 9 <= target <= interpreter - 3:
                    starts.append(word(at + 1))
    scripts, feedback, timing, inactive = [], None, [], []
    for start in sorted(set(starts)):
        position = start
        while True:
            opcode = span(position, 1)[0]
            if opcode == 0:
                break
            width = 1 if opcode & 0x80 else 4 if opcode & 0x40 else 5
            span(position, width)
            if position + width > start + 1000:
                raise BiosError('RadEdit PLL stream exceeds its bounded scan')
            if opcode == 0x0a and feedback is None:
                feedback = position + 1
            if opcode == 0x12:
                timing.extend(at for at in (position + 1, position + 2) if data[at])
                inactive.extend(at for at in (position + 1, position + 2) if not data[at])
            position += width
        scripts.append(dict(offset=start, size=position + 1 - start))
    return dict(controls, scripts=scripts, feedback=feedback, timing=timing, inactive=inactive)


def add_fields(data, controls, add, *, legacy_timings: bool = False, refresh=REFRESH, records=None) -> None:
    """Add the fields. Given the refresh rates with a timing record, offer only those."""
    for name, location in controls['fonts'].items():
        field = add('display.font.' + name, 'VGA fonts', name + ' VGA font',
                    location['offset'], location['size'], kind='bytes',
                    description='256 glyphs in character order, one byte per scanline. 8x16 edits synchronize alternate 9x16 glyphs.')
        if name == '8x16':
            field['glyph_aliases'] = controls['alternates']
    if controls['refresh'] is not None:
        for index, (resolution, values, rates) in enumerate(refresh):
            offset = controls['refresh'] + 9 + index * 4
            if records:
                present = [i for i, value in enumerate(values) if value in records.get(resolution, ())]
                values, rates = [values[i] for i in present], [rates[i] for i in present]
            editable = data[offset] & 0x7f in values or (index == 0 and data[offset] & 0x7f == 32)
            field = add('display.refresh.' + resolution, 'Display refresh', resolution + ' refresh',
                        offset, 1, editable=editable,
                        reason=None if editable else 'Unknown display refresh encoding',
                        description='Native display mode encoding. Writes replace the whole byte, including bit 7.')
            field['allowed_values'] = list(values)
            field['choices'] = [dict(value=value, label=f'{rate} Hz' + (' interlaced' if rate == 87 else ''))
                                for value, rate in zip(values, rates)]
    if not legacy_timings:
        return
    for at in controls['inactive']:
        add(f'radedit.inactive.{at:04x}', 'RadEdit PLL controls', 'Inactive timing byte',
            at, 1, editable=False, reason='Zero timing bytes are skipped by RadEdit and cannot be activated independently.')
    timing = controls['timing']
    if timing:
        for key, low, values, label in (('cas', 0, (1, 2, 3), 'RadEdit CAS selection'),
                                        ('ddr_div', 4, (1, 2), 'RadEdit SDR/DDR selection')):
            field = add('radedit.' + key, 'RadEdit PLL controls', label,
                        timing[0], 1, low=low, bits=4,
                        description='RadEdit PLL 0x12 script encoding; hardware effect is unverified. Updates all active timing bytes.')
            field['value'] = timing_value(data, timing, low)
            field['allowed_values'] = list(values)
            if key == 'ddr_div':
                field['choices'] = [dict(value=1, label='DDR'), dict(value=2, label='SDR')]
            field['aliases'] = [dict(offset=at, size=1, low=low, bits=4) for at in timing[1:]]


def timing_value(data, offsets, low):
    return min((data[at] >> low & 15 for at in offsets if data[at] >> low & 15), default=0)


def normalize(result, source, controls, changed) -> None:
    if {'radedit.cas', 'radedit.ddr_div'} & changed:
        timing = controls['timing']
        cas = result[timing[0]] & 15 if 'radedit.cas' in changed else timing_value(source, timing, 0)
        divider = result[timing[0]] >> 4 if 'radedit.ddr_div' in changed else timing_value(source, timing, 4)
        for at in timing:
            result[at] = divider << 4 | cas
    if 'display.font.8x16' in changed:
        base = controls['fonts']['8x16']['offset']
        for alternate in controls['alternates']:
            at, glyph = alternate['offset'], alternate['glyph']
            result[at:at + 16] = result[base + glyph * 16:base + glyph * 16 + 16]


def normalize_clocks(result, source, layout, changed) -> None:
    control = layout['clock_control']
    feedback = control['ref_fb']
    clock = layout['clock']
    reference = int.from_bytes(source[clock + 14:clock + 16], 'little')
    divider = source[feedback]

    def f32(value):
        return struct.unpack('<f', struct.pack('<f', value))[0]

    ratio = f32(f32(reference / 100) / divider)
    timing_changed = bool({'radedit.cas', 'radedit.ddr_div'} & changed)
    for key, relative, byte in (('mclk', 8, 1), ('sclk', 10, 2)):
        if 'boot.' + key not in changed and not timing_changed:
            continue
        value = int.from_bytes(result[clock + relative:clock + relative + 2], 'little')
        if timing_changed:
            # The GUI initializes integer-MHz sliders with getMCLK/getXCLK.
            value = (value + 99) // 100 * 100
            if value > 0xffff:
                raise BiosError('Rounded clock exceeds the COMBIOS metadata range')
            result[clock + relative:clock + relative + 2] = value.to_bytes(2, 'little')
        scaled = f32(value / 100)
        if key == 'mclk':
            ddr_div = timing_value(result, layout['radedit']['timing'], 4)
            if ddr_div:
                scaled = f32(f32(scaled * (1 if control['ddr'] else 0.5)) * ddr_div)
        encoded = int(f32(f32(scaled + f32(0.4)) / ratio))
        if not 0 < encoded <= 255:
            raise BiosError('Clock exceeds the RadEdit PLL feedback range')
        result[feedback + byte] = encoded


def clock_bytes(controls) -> list[int]:
    """Return the script bytes that RadEdit's memory clock calculation reads, or would read if not zero."""
    return [*controls['timing'], *controls['inactive']] if controls else []


def validate_regions(controls, protected) -> None:
    """Control payloads must not alias headers, other tables, or native code."""
    script_regions = [(script['offset'], script['size']) for script in controls['scripts']]
    for index, (left, width) in enumerate(script_regions):
        if any(max(left, right) < min(left + width, right + other)
               for right, other in script_regions[index + 1:]):
            raise BiosError('RadEdit PLL streams overlap')
    payloads = [(font['offset'], font['size']) for font in controls['fonts'].values()]
    if controls['alternate_region']:
        payloads.append(tuple(controls['alternate_region']))
    regions = list(protected) + script_regions + controls['native_regions']
    for left, width in payloads:
        for right, other_width in regions:
            if max(left, right) < min(left + width, right + other_width):
                raise BiosError('RadEdit controls overlap protected data or one another')
        regions.append((left, width))
    targets = [(at, 1) for at in controls['timing']]
    if controls['feedback'] is not None:
        targets.append((controls['feedback'], 3))
    for left, width in targets:
        for right, other_width in list(protected) + controls['native_regions']:
            if (right, other_width) in script_regions:
                continue
            if max(left, right) < min(left + width, right + other_width):
                raise BiosError('RadEdit PLL controls overlap protected data')
    if controls['refresh'] is not None:
        for index in range(4):
            at = controls['refresh'] + 9 + index * 4
            if any(left <= at < left + width for left, width in list(protected) + script_regions + payloads):
                raise BiosError('Display refresh operand overlaps protected data')
