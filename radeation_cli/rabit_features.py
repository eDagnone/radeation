"""Feature controls recovered from the RaBiT 2.2.1 Features tab."""
from .binary import BiosError


TV_STANDARDS = ('None', 'NTSC', 'PAL', 'PAL-M', 'PAL-60', 'NTSC-J',
                'SCART RGB', 'PAL-CN', 'PAL-N')
TV_SUPPORT_KEYS = ('ntsc', 'pal', 'pal_m', 'pal_60', 'ntsc_j',
                   'scart_rgb', 'pal_cn', 'pal_n')


def add_combios_tv(data, tv, add) -> None:
    def flag(path, name, offset, low) -> None:
        item = add(path, 'Features', name, offset, 1, low=low, bits=1)
        item['choices'] = [dict(value=0, label='Disabled'), dict(value=1, label='Enabled')]

    if data[tv:tv + 3] != b'$TV':
        raise BiosError('Invalid COMBIOS TV table signature')
    flag('features.tv_enabled', 'TV output', tv + 9, low=1)
    standard = add('tv.standard', 'Features', 'TV standard', tv + 7, 1, bits=4,
                   unit='standard encoding',
                   description=', '.join(f'{value}={label}' for value, label in enumerate(TV_STANDARDS)))
    standard['maximum'] = 8
    standard['choices'] = [dict(value=i, label=name) for i, name in enumerate(TV_STANDARDS)]
    # Native 0x4058b0 tests TV_Info+10 bit (standard - 1).
    for low, (key, name) in enumerate(zip(TV_SUPPORT_KEYS, TV_STANDARDS[1:])):
        flag('tv.supported.' + key, 'Support ' + name, tv + 10, low=low)
    add('tv.support_reserved', 'Features', 'TV support reserved bits', tv + 11, 1,
        unit='reserved byte',
        description='Reserved TV support flags.')


def parse_features(data, *, atom, header, device_class, add, table):
    """Add bounded fields and return the offsets needed by coupled edits."""
    size = data[2] * 512

    def span(offset, width):
        if offset < 0 or offset + width > size:
            raise BiosError('Feature table exceeds the legacy PCI image')
        return data[offset:offset + width]

    def word(offset):
        return int.from_bytes(span(offset, 2), 'little')

    def flag(path, name, offset, *, low=0, value=None, editable: bool = True, reason=None, numeric: bool = False):
        item = add(path, 'Features', name, offset, 1, low=low, bits=1,
                   editable=editable, reason=reason)
        if value is not None:
            item['value'] = int(value)
        if numeric:
            item['description'] = '0=Disabled, 1=Enabled'
        else:
            item['choices'] = [dict(value=0, label='Disabled'), dict(value=1, label='Enabled')]
        return item

    metadata = dict(atom=atom)
    if atom:
        master = word(header + 0x20)
        if not master or word(master) < 0x18:
            raise BiosError('ATOM master data table is too short for feature pointers')
        span(master, word(master))
        supported = word(master + 0x16)
        if supported:
            width = word(supported)
            if width < 6:
                raise BiosError('SupportedDevicesInfo is too short for feature flags')
            table('SupportedDevicesInfo', supported, width)
            flags = supported + 4
            flag('features.tv_enabled', 'TV output', flags, low=2,
                 value=bool(data[flags] & 0x44))
            flag('features.dvi_enabled', 'DVI output', flags, low=4, numeric=True)
            metadata['supported'] = supported
        vivo_location = master + 8
    else:
        header_size = span(header + 6, 1)[0]
        tv = word(header + 0x32)
        if tv:
            table('TV_Info', tv, 12)
            add_combios_tv(data, tv, add)
            metadata['tv'] = tv
        if header_size >= 0x52:
            dvi = word(header + 0x50)
            if dvi:
                table('Connector_Info', dvi, 8)
                enabled = any(data[dvi + 3 + index * 2] & 15 == 2 for index in range(3))
                editable = all(data[dvi + relative] & 15 != 2 for relative in (3, 7))
                flag('features.dvi_enabled', 'DVI output', dvi + 1, low=1, value=enabled, numeric=True,
                     editable=editable, reason=None if editable else
                     'RaBiT cannot disable DVI in the first or third connector record')
                metadata['dvi'] = dvi
        vivo_location = header + 0x38 if header_size >= 0x3a else None
    if vivo_location is not None:
        registry = size - 22
        span(registry, 20)
        pointer = word(vivo_location)
        entries = [registry + index * 4 for index in range(5)]
        backups = [entry for entry in entries if word(entry) == vivo_location]
        if len(backups) > 1:
            raise BiosError('Duplicate VIVO pointer backups')
        backup = word(backups[0] + 2) if backups else 0
        if pointer and backup:
            raise BiosError('VIVO pointer and its backup are both active')
        target = pointer or backup
        available = target not in (0, 0xffff)
        if available:
            if atom:
                width = word(target)
                if width < 10 or span(target + 2, 2) != b'\x01\x01':
                    raise BiosError('Unsupported ATOM multimedia configuration')
                support = span(target + 9, 1)[0] & 0x1f
            else:
                width = 2
                support = span(target + 1, 1)[0] & 0x1f
            available = bool(support)
            if available:
                table('Multimedia_Config', target, width)
        free = any(span(entry, 4) == b'\xff' * 4 for entry in entries)
        editable = available and (bool(backups) or free)
        flag('features.vivo_enabled', 'VIVO / All-in-Wonder', vivo_location,
             value=bool(pointer) and available, editable=editable,
             reason=None if editable else 'No reversible VIVO configuration is present')
        metadata['vivo'] = dict(location=vivo_location, registry=registry)
    fan = parse_fan(data, header, add, table) if atom else _parse_combios_fan(data, add, table)
    if fan:
        metadata['fan'] = fan
    return metadata


def parse_fan(data, header, add, table) -> dict | None:
    """Add the LM63 or LM64 fan curve that SpeedFanControl of X700 to X1950 cards writes over I2C."""
    from .atom_disasm import decode_instruction

    def word(offset):
        if offset < 0 or offset + 2 > data[2] * 512:
            raise BiosError('Fan command pointer exceeds the PCI image')
        return int.from_bytes(data[offset:offset + 2], 'little')

    master = word(header + 0x1e)
    if not master or word(master) < 4 + 58 * 2:
        return None
    base = word(master + 4 + 57 * 2)
    if not base:
        return None
    width = word(base)
    if base + width > data[2] * 512 or width < 7:
        raise BiosError('SpeedFanControl command exceeds the PCI image')
    if data[base + 2:base + 4] != b'\x01\x01':
        return None
    code = data[base:base + width]
    instructions = []
    position = 6
    while position < width:
        instruction = decode_instruction(code, position)
        instructions.append(instruction)
        position += instruction['size']
        if instruction['name'] == 'EOT':
            break
        if instruction['name'] not in ('MOVE', 'CLEAR', 'CALL_TABLE', 'DELAY_MS'):
            return None
    if instructions[-1]['name'] != 'EOT':
        return None
    # The I2C address: 0x98 is an LM63 and 0x30 is an LM64, which has the same fan registers.
    if not any(item['raw'] in ('02a50198', '02a50130') for item in instructions):
        return None
    registers = {}
    for index, instruction in enumerate(instructions):
        if instruction.get('call_table') != 55 or index < 2:
            continue
        register, value = instructions[index - 2:index]
        if not register['raw'].startswith('02a500'):
            continue
        number = register['operands'][1]['value']
        if value['raw'].startswith('022501'):
            operand = value['operands'][1]
            registers[number] = (base + operand['encoded_offset'], operand['value'], False)
        elif value['raw'] == '552001':
            registers[number] = (base + value['offset'], 0, True)
    return _add_fan_fields(registers, add, lambda: table('SpeedFanControl', base, width))


def _parse_combios_fan(data, add, table) -> dict | None:
    from .combios_power import fan_registers
    fan = fan_registers(data)
    if fan is None:
        return None
    offset, width, registers = fan
    return _add_fan_fields(registers, add, lambda: table('Fan_Info', offset, width))


def _add_fan_fields(registers, add, add_table) -> dict | None:
    """Add the LM63 settings. Each register has a ROM offset, a value and whether the value is fixed."""
    required = set(range(0x50, 0x60)) | {0x4a, 0x4d}
    if not required <= registers.keys():
        return None
    scale = registers[0x4d][1] & 31
    polarity = bool(registers[0x4a][1] & 16)
    if not scale or sum(registers[number][1] == 0 for number in range(0x50, 0x60, 2)) >= 3:
        return None
    add_table()
    for number, low, bits, suffix, name, unit, description in (
        (0x4f, 0, 5, 'hysteresis', 'Fan lookup hysteresis', '°C',
         'LM63 lookup-table hysteresis. 1 degree Celsius per storage unit.'),
        (0x4b, 0, 3, 'spinup_time', 'Fan spin-up time', 'encoding',
         'LM63 spin-up time. 0=disabled, 1=0.05 s, 2=0.1 s, 3=0.2 s, 4=0.4 s, 5=0.8 s, 6=1.6 s, 7=3.2 s.'),
        (0x4b, 3, 2, 'spinup_duty', 'Fan spin-up duty', 'encoding',
         'LM63 spin-up duty. 0=bypass unless fast tachometer spin-up is set, 1=50%, 2=75%..81% depending on PWM frequency, 3=100%.'),
        (0x4b, 5, 1, 'fast_tach_spinup', 'Fan fast tachometer spin-up', 'encoding',
         'LM63 fast tachometer spin-up. 0=disabled, 1=enabled.'),
    ):
        register = registers.get(number)
        if register and not register[2]:
            add('features.fan.' + suffix, 'Features', name, register[0], 1,
                low=low, bits=bits, unit=unit, description=description)
    points = []
    for index in range(8):
        temperature, duty = registers[0x50 + index * 2], registers[0x51 + index * 2]
        path = f'features.fan.{index}.'
        item = add(path + 'temperature', 'Features', f'Fan point {index} temperature',
                   temperature[0], 1, unit='°C', editable=not temperature[2],
                   reason='Temperature is fixed by a CLEAR instruction' if temperature[2] else None)
        item['value'] = temperature[1]
        item['maximum'] = 127
        item['description'] = 'LM63 lookup temperature in degrees Celsius.'
        percent = min(duty[1] & 63, scale * 2) * 100 / (scale * 2)
        if not polarity:
            percent = 100 - percent
        item = add(path + 'duty', 'Features', f'Fan point {index} duty', duty[0], 1, unit='%',
                   editable=not duty[2], description='Rounded to the fan controller duty step.')
        item.update(value=int(percent + 0.5), minimum=0, maximum=100)
        points.append(dict(temperature=temperature[0], duty=duty[0]))
    return dict(scale=scale, polarity=polarity, points=points)


def normalize_features(result, source, metadata, changed_paths) -> None:
    """Apply the companion bytes changed by native feature handlers."""
    def word(data, offset):
        return int.from_bytes(data[offset:offset + 2], 'little')

    def put(offset, value) -> None:
        result[offset:offset + 2] = value.to_bytes(2, 'little')

    supported = metadata.get('supported')
    if supported and 'features.tv_enabled' in changed_paths:
        offset = supported + 4
        enabled = bool(result[offset] & 4)
        result[offset] = (result[offset] & ~0x44) | (0x44 if enabled else 0)
    dvi = metadata.get('dvi')
    if dvi and 'features.dvi_enabled' in changed_paths:
        enabled = bool(result[dvi + 1] & 2)
        original = word(source, dvi)
        put(dvi, (original & 0xfeff) | 0x200 if enabled else (original & 0xfdff) | 0x100)
        if enabled and word(source, dvi + 4) == 0:
            put(dvi + 4, 0x3201)
            put(dvi + 6, 0)
        elif not enabled and source[dvi + 5] & 15 == 2:
            put(dvi + 4, 0)
    vivo = metadata.get('vivo')
    if vivo and 'features.vivo_enabled' in changed_paths:
        location, registry = vivo['location'], vivo['registry']
        enabled = bool(result[location] & 1)
        entries = range(registry, registry + 20, 4)
        backup = next((entry for entry in entries if word(source, entry) == location), None)
        if enabled:
            if backup is None or word(source, location):
                raise BiosError('VIVO enable requires a saved configuration pointer')
            put(location, word(source, backup + 2))
            result[backup:backup + 4] = b'\xff' * 4
        else:
            if backup is not None or not word(source, location):
                raise BiosError('VIVO disable requires an active configuration pointer')
            empty = next((entry for entry in entries if source[entry:entry + 4] == b'\xff' * 4), None)
            if empty is None:
                raise BiosError('VIVO pointer backup registry is full')
            put(empty, location)
            put(empty + 2, word(source, location))
            put(location, 0)

    fan = metadata.get('fan')
    if fan:
        for index, point in enumerate(fan['points']):
            if f'features.fan.{index}.duty' not in changed_paths:
                continue
            percent = result[point['duty']]
            if not fan['polarity']:
                percent = 100 - percent
            # The native x87 routine multiplies by a binary32 0.01 constant.
            raw = max(1, int(percent * 0.009999999776482582 * fan['scale'] * 2 + 0.5))
            result[point['duty']] = raw
