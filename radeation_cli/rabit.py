"""Bounded COMBIOS and early ATOM fields recovered from RaBiT 2.2.1."""
import base64
import hashlib
import json

from .precombios import rage128
from .binary import BiosError, Image
from .gcn import encode_field, pci_images
from .gcn_fields import Fields
from .powerplay.early import parse_states, normalize_clocks as normalize_powerplay_clocks

SCHEMA = 'atombios-rabit-v1'


def _device_class(device_id):
    # RaBiT 0x407350 classifies the ASIC before accepting Device tab edits.
    for mask, value, category in (
            (0xf7e0, 0x5540, 8), (0xfee0, 0x4a40, 8),
            (0xf7e0, 0x5640, 9), (0xffd8, 0x3150, 6),
            (0xf7c0, 0x7100, 10), (0xf7c0, 0x7240, 11),
            (0xf7c0, 0x71c0, 12), (0xf7c0, 0x7140, 13),
            (0xf7c0, 0x7180, 13), (0xf7c0, 0x7280, 14),
            (0xfff8, 0x4140, 5), (0xfff8, 0x4e40, 5),
            (0xfff8, 0x4e50, 5), (0xfff8, 0x4148, 7),
            (0xfff8, 0x4e48, 7), (0xfff8, 0x3e50, 6),
            (0xfff8, 0x3e70, 6), (0xfff8, 0x4150, 6),
            (0xfff8, 0x5460, 6), (0xfff8, 0x5b60, 6)):
        if device_id & mask == value:
            return category
    return None


def _early_tv_image(image):
    """Recognize early display tables independently of the clock and power layouts."""
    tables = {t['index']: t for t in image.tables if t['kind'] == 'data'}
    tv, fw, pp = (tables.get(i, {}) for i in (8, 4, 15))
    if (tv.get('format'), tv.get('revision'), tv.get('size')) != (1, 1, 72):
        return False
    if fw.get('format') != 1 or fw.get('size', 0) < 80:
        return False
    return (fw['revision'] in (1, 2) or
            (fw['revision'] == 3 and image.data[2] * 512 > image.image_size) or
            (fw['revision'] == 3 and (pp.get('format'), pp.get('revision')) == (3, 1)) or
            # The HD 2000 series has PowerPlay 4.1 here. X1650 and X1950 cards have an older one, or none.
            (fw['revision'] == 4 and pp.get('format') in (None, 2, 3)))


def supports(data):
    if len(data) < 0x4a:
        return False
    header = int.from_bytes(data[0x48:0x4a], 'little')
    if data[header + 4:header + 8] in (b'ATOM', b'MOTA'):
        image = Image(data, strict=False)
        firmware = next((table for table in image.tables
                         if (table['kind'], table['index']) == ('data', 4)), {})
        return _early_tv_image(image) or (firmware.get('format'), firmware.get('revision')) == (1, 3)
    return data[0x30:0x3a] == b' 761295520'


def _parse(data) -> tuple:
    if len(data) > 0x20000:
        raise BiosError('RaBiT support is limited to early ROM files up to 128 KiB')
    rage = rage128.image_size(data)
    # The PCI directory of a Rage 128 image can give a larger size than the image has.
    images = pci_images(data.ljust(65536, b'\xff') if rage else data)
    if rage:
        images[0]['size'] = rage
    if images[0]['code_type'] != 0 or images[0]['size'] > 65536:
        raise BiosError('RaBiT support requires a legacy PCI image up to 64 KiB')
    size, pcir = images[0]['size'], images[0]['pcir']

    def span(offset, width):
        if offset < 0 or width < 0 or offset + width > size:
            raise BiosError(f'RaBiT ROM range {offset:#x}+{width:#x} exceeds the PCI image')
        return data[offset:offset + width]

    def u16(offset):
        return int.from_bytes(span(offset, 2), 'little')

    header = u16(0x48)
    if header < 0x50:
        raise BiosError('Invalid early ATI ROM header pointer')
    span(header, 8)
    atom = span(header + 4, 4) in (b'ATOM', b'MOTA')
    fields = Fields(data)
    tables = []
    protected = [(0, 0x50), (pcir, 24)]

    def table(name, offset, width, **metadata):
        if not offset:
            raise BiosError(f'Missing {name} table')
        span(offset, width)
        tables.append(dict(name=name, offset=offset, size=width, **metadata))
        protected.append((offset, width))
        return offset

    def add(path, group, name, offset, width, **kwargs):
        span(offset, width)
        return fields.add(path, group, name, offset, width, **kwargs)

    def add_modes() -> dict | None:
        from . import crt_modes
        modes = crt_modes.find_combios(data[:size], header)
        if modes:
            table('CRTC_Info', modes['offset'], modes['count'] * modes['stride'])
            pll = u16(header + 0x30)
            if not any(item['name'] == 'PLL_Info' for item in tables):
                table('PLL_Info', pll, 0x20)
            maximum = int.from_bytes(span(pll + 0x16, 4), 'little')
            crt_modes.add_fields(data[:size], modes, add, min(maximum, 0xffff),
                                 crt_modes.pixel_clock_minimum(data, header, pll))
        return modes

    def add_boot_clocks(firmware, description) -> None:
        for name, relative in (('sclk', 8), ('mclk', 12)):
            add('boot.' + name, 'Boot clocks', 'Core clock' if name == 'sclk' else 'Memory clock',
                firmware + relative, 4, unit='10 kHz', description=description)

    modes, features = None, {}
    # Some padded dumps include the padding in the legacy checksum but not PCIR.
    # Keep all decoded pointers inside the smaller PCI image.
    declared = data[2] * 512
    padded = size < declared <= len(data) and not sum(data[:declared]) % 256
    if declared != size and not padded:
        raise BiosError('Expected an ATI legacy ROM with consistent image sizes')
    image = Image(data, strict=False) if atom else None
    limited = (_early_tv_image(image) if atom else
               rage or (padded and span(header, 2) in (b'\x05\xa0', b'\x08\xa0')))
    if declared != size and not limited:
        raise BiosError('Expected an ATI legacy ROM with consistent image sizes')
    if limited:
        if u16(pcir + 4) != 0x1002:
            raise BiosError('Expected an ATI PCI image')
        header_size = u16(header) if atom else data[header + 6]
        span(header, header_size)
        protected.append((header, header_size))
        integrity = table('Integrity', u16(header + 14), 28 if atom else 64)
        if atom:
            for slot in (30, 32):
                master = u16(header + slot)
                if master:
                    protected.append((master, u16(master)))
            tv = image.table('data', 8)
            table('AnalogTV_Info', tv['offset'], tv['size'])
            for item in image.tables:
                if (item['kind'], item['index']) not in (('data', 0), ('data', 8)):
                    for offset, width in protected[-1:] + [(integrity, 28)]:
                        if max(offset, item['offset']) < min(offset + width, item['offset'] + item['size']):
                            raise BiosError('Display or integrity table overlaps another ATOM table')
            from .rabit_features import parse_fan
            fan = parse_fan(data[:size], header, add, table)
            firmware = image.table('data', 4)
            if firmware['revision'] == 4:
                add_boot_clocks(table('FirmwareInfo', firmware['offset'], firmware['size'], format=1, revision=4), 'Boot clock.')
            if fan:
                features['fan'] = fan
            if _device_class(u16(pcir + 6)) == 11 and any(
                    (item['kind'], item['index'], item['format'], item['revision']) == ('data', 15, 3, 1)
                    for item in image.tables):
                parse_states(data, image, add, table, 11)
        else:
            if header_size < 0x34 or span(0x30, 10) != b' 761295520':
                raise BiosError('Invalid early COMBIOS header')
            from .rabit_features import add_combios_tv
            tv = u16(header + 0x32)
            if tv or not rage:
                add_combios_tv(data, table('TV_Info', tv, 12), add)
            if rage:
                controls = rage128.add_fields(data, header, pcir, add, table)
            else:
                from .rabit_memory import parse_timings
                parse_timings(data, header=header, device_class=_device_class(u16(pcir + 6)),
                              device_id=u16(pcir + 6), add=add, table=table)
                modes = add_modes()
        for i, (offset, width) in enumerate(protected):
            if any(max(offset, other) < min(offset + width, other + length)
                   for other, length in protected[:i]):
                raise BiosError('Early BIOS headers or decoded tables overlap')
        if atom:
            from .atombios.timings import add_fields as add_timings
            add_timings(data, image, _device_class(u16(pcir + 6)), fields.items, add)
            from .atombios.voltages import add_fields as add_voltages
            add_voltages(image, _device_class(u16(pcir + 6)), add)
        layout = dict(kind='ATOM' if atom else 'COMBIOS', header=header, header_size=header_size,
                      integrity=integrity, pci_images=images, tables=tables, display_only=True,
                      features=features, clock_control=None, radedit=None, modes=modes)
        if rage:
            from .combios.controls import validate_regions
            validate_regions(controls['radedit'], protected)
            layout.update(controls, kind='RAGE128', display_only=False)
        return layout, fields.items, []

    add('pci.vendor_id', 'PCI identity', 'Vendor ID', pcir + 4, 2, editable=False)
    device_class = _device_class(u16(pcir + 6))
    device_editable = device_class is not None and device_class not in (8, 9)
    add('pci.device_id', 'PCI identity', 'Device ID', pcir + 6, 2,
        editable=device_editable,
        description='Updates matching device identity and 3D pipe configuration; edits require the same ASIC class and device ID high byte',
        **({} if device_editable else dict(reason='Device editing requires a verified ASIC pipe configuration')))
    pp_records = []
    clock_control = None
    radedit = None
    if atom:
        image = Image(data)
        firmware = image.table('data', 4)
        if (firmware['format'], firmware['revision']) != (1, 3) or firmware['size'] < 0x38:
            raise BiosError('Only ATOM FirmwareInfo 1.3 is supported by the RaBiT parser')
        protected.append((header, image.u16(header)))
        for relative in (30, 32):
            master = image.u16(header + relative)
            if master:
                protected.append((master, image.u16(master)))
        for item in image.tables:
            span(item['offset'], item['size'])
        clock = table('FirmwareInfo', firmware['offset'], firmware['size'],
                      format=1, revision=3)
        add_boot_clocks(clock, 'Boot clock, rounded to the nearest 5 MHz.')
        add('firmware.max_engine_clock', 'FirmwareInfo', 'ASIC maximum engine clock',
            clock + 36, 4, unit='10 kHz',
            description='ASIC maximum engine clock.')
        add('firmware.max_memory_clock', 'FirmwareInfo', 'ASIC maximum memory clock',
            clock + 40, 4, unit='10 kHz')
        add('firmware.asic_max_engine_clock', 'FirmwareInfo', '3D acceleration engine clock',
            clock + 52, 4, unit='10 kHz', editable=False,
            reason='Derived from the default PowerPlay state when saving in RaBiT mode; edit that state clock.',
            description='3D acceleration engine clock.')
        pp_records = parse_states(data, image, add, table, device_class)
        kind = 'ATOM'
        header_size = image.u16(header)
    else:
        from .combios.controls import HEADER_REVISIONS, discover, add_fields
        if (span(0x30, 10) != b' 761295520' or span(header, 2) not in HEADER_REVISIONS):
            raise BiosError('Unsupported COMBIOS signature or header revision')
        header_size = data[header + 6]
        if header_size < 0x34:
            raise BiosError('COMBIOS header is too short for clock and TV pointers')
        span(header, header_size)
        protected.append((header, header_size))
        clock = table('PLL_Info', u16(header + 0x30), 0x20)
        if data[clock] != 10 and (data[header], data[clock]) not in ((4, 8), (5, 9)):
            raise BiosError('Unsupported COMBIOS PLL metadata')
        if u16(pcir + 6) & 0xfff8 in (0x4e40, 0x4e50, 0x5b60):
            if header_size < 0x48:
                raise BiosError('COMBIOS header is too short for its PLL initialization pointer')
            script = u16(header + 0x46)
            if not script:
                raise BiosError('Missing COMBIOS PLL initialization script')
            position, writes = script, {}
            while True:
                operation = span(position, 1)[0]
                if operation == 0:
                    break
                width = 1 if operation & 0x80 else 4 if operation & 0x40 else 5
                span(position, width)
                register = operation & 0x3f
                if register in (0x0a, 0x0d, 0x12) and not operation & 0x80:
                    if operation & 0x40:
                        raise BiosError('Masked PLL register writes are not supported')
                    writes[register] = position + 1
                position += width
            table('PLL_Init', script, position + 1 - script)
            if set(writes) != {0x0a, 0x0d, 0x12}:
                raise BiosError('COMBIOS PLL initialization lacks the clock registers')
            ref_fb = writes[0x0a]
            if (span(ref_fb, 1)[0] != 4 or span(writes[0x0d], 1)[0] & 7 != 2
                    or span(writes[0x12], 1)[0] & 7 != 2
                    or not u16(clock + 14)):
                raise BiosError('Unsupported COMBIOS clock divider configuration')
            clock_control = dict(script=script, size=position + 1 - script,
                                 ref_fb=ref_fb, spll=writes[0x0d], mpll=writes[0x12])
        radedit = discover(data, header, size)
        if (clock_control is None and radedit is not None and radedit['feedback'] is not None
                and u16(pcir + 6) in (0x5144, 0x4242, 0x514c, 0x4966, 0x4150, 0x4e48)):
            feedback = radedit['feedback']
            if data[feedback] and u16(clock + 14):
                support = u16(header + 0x14)
                span(support, 9)
                clock_control = dict(model='radedit', ref_fb=feedback,
                                     ddr=data[support + 8] == ord('D'))
        if radedit is not None:
            radedit_clocks = clock_control is not None and clock_control.get('model') == 'radedit'
            if not radedit_clocks:
                radedit['timing'] = []
                radedit['inactive'] = []
            add_fields(data, radedit, add,
                       legacy_timings=radedit_clocks and u16(pcir + 6) in (0x5144, 0x4242, 0x514c, 0x4966))
        for name, relative in (('mclk', 8), ('sclk', 10)):
            add('boot.' + name, 'Boot clocks', 'Memory clock' if name == 'mclk' else 'Core clock',
                clock + relative, 2, unit='10 kHz', editable=clock_control is not None,
                description=('RadEdit clock metadata; PLL feedback truncates to a representable clock.'
                             if clock_control and clock_control.get('model') == 'radedit' else
                             'Boot clock, rounded to the nearest 0.5 MHz.'),
                **({} if clock_control else dict(reason='Clock editing requires a verified COMBIOS PLL initialization layout')))
        modes = add_modes()
        kind = 'COMBIOS'
    add('pci.subsystem_id', 'PCI identity', 'Subsystem ID',
        0x78 if atom else header + 0x1e, 2)['minimum'] = 1
    add('pci.subsystem_vendor_id', 'PCI identity', 'Subsystem vendor ID',
        header + (0x18 if atom else 0x1c), 2)['minimum'] = 1
    from .rabit_memory import parse_memory
    parse_memory(data, atom=atom, header=header, device_class=device_class,
                 device_id=u16(pcir + 6), add=add, table=table)
    if atom:
        from .atombios.timings import add_fields as add_timings
        add_timings(data, image, device_class, fields.items, add)
        from .atombios.voltages import add_fields as add_voltages
        add_voltages(image, device_class, add)
    from .rabit_features import parse_features
    features = parse_features(data, atom=atom, header=header, device_class=device_class,
                              add=add, table=table)
    if radedit is not None and features.get('tv'):
        item = add('features.crt_enabled', 'Features', 'CRT output', features['tv'] + 9, 1, bits=1)
        item['choices'] = [dict(value=0, label='Disabled'), dict(value=1, label='Enabled')]
    integrity = table('Integrity', u16(header + 14), 28 if atom else 64)
    secure_words = [int.from_bytes(span(integrity + relative, 4), 'little')
                    for relative in (12, 16, 20, 24)]
    secure = (secure_words[0] not in (0, 0xffffffff) and secure_words[1] != 0
              and secure_words[2] != 0xffffffff and secure_words[3] != 0)
    for index, (left, left_size) in enumerate(protected):
        for right, right_size in protected[index + 1:]:
            if max(left, right) < min(left + left_size, right + right_size):
                raise BiosError('Early BIOS headers or decoded tables overlap')
    if radedit is not None:
        from .combios.controls import validate_regions
        validate_regions(radedit, protected)
    layout = dict(kind=kind, header=header, header_size=header_size,
                  clock=clock, integrity=integrity, secure=secure,
                  pci_images=images, tables=tables, clock_control=clock_control, features=features,
                  radedit=radedit, modes=modes)
    return layout, fields.items, pp_records


def inspect_layout(data) -> dict:
    """Return an export's bios section without recovering command or script operands."""
    return _parse(data)[0]


def export_document(data) -> dict:
    layout, fields, _ = _parse(data)
    decompiler = None
    if layout['kind'] == 'ATOM':
        from .atombios.command_fields import append_fields
        recovered = Fields(data)
        recovered.items = fields
        recovered.paths = {field['path'] for field in fields}
        decompiler = append_fields(data, recovered)
        from .vesa import append_rabit
        append_rabit(data, recovered)
    if layout['kind'] == 'COMBIOS':
        from .combios.decompile import add_fields
        recovered = Fields(data)
        from .combios.power import add_fields as add_power_fields
        add_power_fields(data, recovered.add, layout['tables'])
        pcir = layout['pci_images'][0]['pcir']
        device_class = _device_class(int.from_bytes(data[pcir + 6:pcir + 8], 'little'))
        add_fields(data, [*fields, *recovered.items], recovered.add, device_class=device_class,
                   controls=layout['radedit'])
        fields.extend(recovered.items)
    return dict(format=SCHEMA, backend='independent',
                source=dict(sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                            image_base64=base64.b64encode(data).decode()),
                bios=layout, fields=fields, **({'decompiler': decompiler} if decompiler else {}))


def source_bytes(document):
    from .gcn import source_bytes as decode_source
    if not isinstance(document, dict) or document.get('format') != SCHEMA:
        raise BiosError(f'Expected an {SCHEMA} document')
    return decode_source(dict(document, format='atombios-bios-v2'))


def _matches_export(document, baseline):
    """Whether a document differs from an export in field values only."""
    fields = document.get('fields')
    if (not isinstance(fields, list) or len(fields) != len(baseline['fields'])
            or not all(isinstance(field, dict) and 'value' in field for field in fields)):
        return False
    restored = [dict(field, value=original['value']) for field, original in zip(fields, baseline['fields'])]
    return (json.dumps(dict(document, fields=restored), sort_keys=True)
            == json.dumps(baseline, sort_keys=True))


def import_document(document, *, save_mode='lossless', timestamp=None, baseline=None):
    if save_mode not in ('lossless', 'rabit') or timestamp is not None:
        raise BiosError('Early ATI BIOS imports support lossless or rabit saves without timestamps')
    data = source_bytes(document)
    if baseline is None:
        baseline = export_document(data)
    incoming = document.get('fields')
    if not isinstance(incoming, list) or len(incoming) != len(baseline['fields']):
        raise BiosError('Edit values in a complete exported fields array')
    result = bytearray(data)
    changed_paths = set()
    for field, candidate in zip(baseline['fields'], incoming):
        if not isinstance(candidate, dict) or 'value' not in candidate:
            raise BiosError('Every field requires its original metadata and a value')
        value = candidate['value']
        if value != field['value'] or type(value) is not type(field['value']):
            changed_paths.add(field['path'])
            if not field['editable']:
                raise BiosError(f"{field['path']} is read-only")
            if field['path'].startswith('display.modes.'):
                continue
            if 'minimum' in field or 'maximum' in field:
                minimum = field.get('minimum', 0)
                maximum = field.get('maximum', (1 << field['bits']) - 1)
                if type(value) is not int or not minimum <= value <= maximum:
                    raise BiosError(f"{field['path']} must be an integer in {minimum}..{maximum}")
            if 'allowed_values' in field and value not in field['allowed_values']:
                raise BiosError(f"{field['path']} requires one of {field['allowed_values']}")
            for target in (field, *field.get('aliases', [])):
                divisor = target.get('divisor', 1)
                if field['kind'] == 'int' and (type(value) is not int or value % divisor):
                    raise BiosError(f"{field['path']} requires an integer divisible by {divisor}")
                start, size = target['offset'], target['size']
                encoded, _ = encode_field(dict(field, **target), value // divisor if field['kind'] == 'int' else value,
                                          result[start:start + size])
                result[start:start + size] = encoded
    if not _matches_export(document, baseline):
        raise BiosError('BIOS source or field metadata changed; edit values only')
    if save_mode == 'lossless' and not changed_paths:
        return data
    layout, _, records = _parse(data)
    if layout['modes']:
        from .crt_modes import import_fields
        import_fields(result, layout['modes'], baseline['fields'], [field['value'] for field in incoming])
    from .rabit_features import normalize_features
    normalize_features(result, data, layout['features'], changed_paths)
    if layout['radedit'] is not None:
        if {'radedit.cas', 'radedit.ddr_div'} & changed_paths and {'boot.sclk', 'boot.mclk'} & changed_paths:
            raise BiosError('Edit RadEdit timing selections and clocks in separate imports')
        from .combios.controls import normalize as normalize_radedit
        normalize_radedit(result, data, layout['radedit'], changed_paths)
    if layout.get('display_only') or layout['kind'] == 'RAGE128':
        if save_mode != 'lossless':
            raise BiosError('This BIOS requires lossless saves')
    else:
        _normalize_identity(result, data, layout)
    if layout['clock_control'] and layout['clock_control'].get('model') == 'radedit':
        from .combios.controls import normalize_clocks
        normalize_clocks(result, data, layout, changed_paths)
    elif save_mode == 'rabit':
        if len(data) != layout['pci_images'][0]['size']:
            raise BiosError('RaBiT save parity is unsupported for ROMs with trailing bytes; use lossless')
        _normalize_clocks(result, data, layout, records)
    elif layout['kind'] == 'COMBIOS' and layout['clock_control']:
        _normalize_clocks(result, data, layout, records, changed_only=True)
    from .rabit_integrity import normalize
    output = normalize(bytes(result), source=data)
    refreshed = export_document(output)
    before = [{k: v for k, v in field.items() if k not in ('value', 'description')} for field in baseline['fields']]
    after = [{k: v for k, v in field.items() if k not in ('value', 'description')} for field in refreshed['fields']]
    if before != after or baseline['bios'] != refreshed['bios']:
        raise BiosError('Edits change the discovered BIOS layout')
    return output


def _normalize_identity(result, source, layout) -> None:
    # Device-tab handlers 0x411330, 0x411450 and 0x411c10 keep aliases
    # synchronized only when each alias matches the identity being replaced.
    atom = layout['kind'] == 'ATOM'
    header = layout['header']
    pcir = layout['pci_images'][0]['pcir']

    def update_aliases(primary, aliases) -> None:
        old, new = source[primary:primary + 2], result[primary:primary + 2]
        if old != new:
            for offset in aliases:
                if result[offset:offset + 2] == old:
                    result[offset:offset + 2] = new

    subsystem = 0x78 if atom else header + 0x1e
    vendor = header + (0x18 if atom else 0x1c)
    device = pcir + 6
    old = int.from_bytes(source[device:device + 2], 'little')
    new = int.from_bytes(result[device:device + 2], 'little')
    if old != new:
        category = _device_class(old)
        if _device_class(new) != category or new >> 8 != old >> 8:
            raise BiosError('Device ID edits require the same ASIC class and device ID high byte')
        if atom:
            update_aliases(device, (header + 0x1c,))
        else:
            result[header + 0x20:header + 0x22] = new.to_bytes(2, 'little')
        result[0x74] = (result[0x74] & 0xfc) | (new & 3)
        if category >= 10:
            result[0x7c] &= 0xf8
            result[0x7a:0x7c] = new.to_bytes(2, 'little')
    update_aliases(subsystem, (0x76, 0x78, header + 0x1a) if atom else (0x76, 0x78))
    update_aliases(vendor, (0x74, 0x76, pcir + 4))


def _normalize_clocks(result, source, layout, records, *, changed_only: bool = False) -> None:
    atom = layout['kind'] == 'ATOM'
    clock = layout['clock']
    width, step = (4, 500) if atom else (2, 50)
    control = layout['clock_control']
    if not atom and control and result[control['mpll']] & 7 != 2:
        if not changed_only or any(result[clock + offset:clock + offset + 2] != source[clock + offset:clock + offset + 2] for offset in (8, 10)):
            raise BiosError('Boot clock edits require the verified memory clock source encoding 2')
    if not atom and control is None:
        raise BiosError('RaBiT save requires a verified COMBIOS PLL initialization layout')
    for relative in (8, 12) if atom else (8, 10):
        offset = clock + relative
        if changed_only and result[offset:offset + width] == source[offset:offset + width]:
            continue
        value = int.from_bytes(result[offset:offset + width], 'little')
        if not atom:
            reference = int.from_bytes(result[clock + 14:clock + 16], 'little')
            feedback = ((value << 2) * 2 + reference) // (reference * 2)
            if feedback > 255:
                raise BiosError('Clock exceeds the COMBIOS PLL feedback range')
            if result[offset:offset + width] != source[offset:offset + width]:
                result[control['ref_fb'] + (1 if relative == 8 else 2)] = feedback
            value = feedback * 2 * reference // 8
        rounded = (value + step // 2) // step * step
        if rounded >= 1 << (8 * width):
            raise BiosError('RaBiT clock rounding exceeds its storage width')
        result[offset:offset + width] = rounded.to_bytes(width, 'little')
    if atom:
        normalize_powerplay_clocks(result, records, clock)
