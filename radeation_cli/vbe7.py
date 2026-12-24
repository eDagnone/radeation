"""VBE7 voltage aliases and opt-in save behavior for Southern Islands ROMs."""
from dataclasses import dataclass

from .binary import BiosError, Image
from . import powerplay


@dataclass(frozen=True)
class Controller:
    base: int
    offset: int
    step_quarters: int
    multiplier: int = 1
    sign: int = 1
    maximum: int = 1400

    def encode(self, mv):
        mv = min(self.maximum, max(850, mv))
        numerator = (mv - self.base) * self.sign * 4
        code = (2 * numerator + (2 * self.offset + 1) * self.step_quarters) // (2 * self.step_quarters)
        return min(255, max(0, code)) * self.multiplier


CONTROLLERS = {
    7: Controller(1165, 183, 20, 128),
    8: Controller(1000, 111, 25),
    10: Controller(1000, 80, 20),
    11: Controller(1000, 111, 25),
    12: Controller(1000, 80, 20),
    13: Controller(1000, 28, 50, sign=-1, maximum=1337),
}
PATHS = ('voltage/vddc_mv', 'voltage/vddc_boost_mv')


def integer(data, at, size=2):
    return int.from_bytes(data[at:at + size], 'little')


@dataclass(frozen=True)
class Layout:
    base: int
    sections: dict
    objects: dict
    controller: int
    gpio: bool

    def clocks(self):
        return self.sections['clocks']['records']

    def position(self, field):
        return self.base + field['offset']


def tables(data) -> tuple[dict, dict] | None:
    """Return the PowerPlay and voltage object tables, if VBE7 supports their revisions."""
    image = Image(data)
    pp = image.table('data', 15)
    voltage = next((t for t in image.tables if (t['kind'], t['index']) == ('data', 32)), None)
    supported = ((pp['format'], pp['revision']) == (6, 1) and voltage is not None
                 and (voltage['format'], voltage['revision']) == (3, 1))
    return (pp, voltage) if supported else None


def layout(data, *, required: bool = False, document: dict | None = None):
    """document is powerplay.read_document(data), for callers that already hold it."""
    supported = tables(data)
    if supported is None:
        if required:
            raise BiosError('VBE7 requires PowerPlay 6.1 and voltage object table 3.1')
        return None
    pp, voltage = supported
    sections = (document or powerplay.read_document(data))['sections']
    ranges = sorted((section['offset'], section['offset'] + section['size'])
                    for section in sections.values() if section['size'])
    if any(end > following for (_, end), (following, _) in zip(ranges, ranges[1:])):
        raise BiosError('Overlapping VBE7 PowerPlay sections are unsupported')
    table_ranges = sorted((table['offset'], table['offset'] + table['size']) for table in (pp, voltage))
    if table_ranges[0][1] > table_ranges[1][0]:
        raise BiosError('Overlapping VBE7 PowerPlay and voltage tables are unsupported')
    clocks = sections.get('clocks', {})
    if clocks.get('entry_size') != 16:
        if required:
            raise BiosError('VBE7 requires 16-byte clock records')
        return None
    start, end = voltage['offset'], voltage['offset'] + voltage['size']
    if start + 12 > end:
        if required:
            raise BiosError('VBE7 voltage object table is truncated')
        return None
    controller = data[start + 8]
    objects = {}
    cursor = start + 4
    while cursor < end:
        if cursor + 4 > end:
            raise BiosError('Truncated VBE7 voltage object header')
        size = integer(data, cursor + 2)
        if size < 4 or cursor + size > end:
            raise BiosError('Invalid VBE7 voltage object length')
        mode = data[cursor + 1]
        if data[cursor] == 1 and mode in (0, 16, 17):
            if size < 12 or 12 + data[cursor + 5] * 6 != size:
                raise BiosError('Invalid VBE7 voltage entry count')
            objects.setdefault(mode, cursor)
        cursor += size
    normal = objects.get(17)
    gpio = controller == 0 or (normal is not None and all(
        integer(data, normal + 14 + i * 6) == 0 for i in range(data[normal + 5])))
    return Layout(pp['offset'], sections, objects, controller, gpio)


def append_fields(data, fields) -> dict | None:
    """Add the voltage aliases. Return the PowerPlay document if they needed it."""
    if tables(data) is None:
        return None
    document = powerplay.read_document(data)
    shape = layout(data, document=document)
    if shape is None or shape.controller not in (0, *CONTROLLERS):
        return document
    aliases = {record['fields']['VDDC']['value'] for record in shape.clocks()}
    for index, mode in enumerate((17, 16)):
        at = shape.objects.get(mode)
        if at is not None and 17 in shape.objects and 0xff01 + index in aliases:
            fields.add(PATHS[index], 'Voltage', 'Boost VDDC' if index else 'Normal VDDC',
                       at + 8, 2, unit='mV', description=(
                           'VBE7 voltage alias. Updates the leakage object, controller codes and matching GPIO lookup entries. '
                           'The stored millivolts are preserved; controller codes clamp to the controller range.'))
    return document


def validate_voltage_edits(data, result, shape, requested) -> None:
    if not requested:
        return
    table = Image(data).table('data', 32)
    if result[table['offset'] + 8] != data[table['offset'] + 8]:
        raise BiosError('Conflicting voltage controller and semantic voltage edits')
    lookup = shape.objects.get(0)
    if lookup is not None:
        for i in range(data[lookup + 5]):
            at = lookup + 12 + i * 6
            if result[at:at + 4] != data[at:at + 4]:
                raise BiosError('Conflicting GPIO lookup keys and semantic voltage edits')


def voltage_patches(data, shape, requested, *, clock_data, normalize: bool = False):
    if not requested and not normalize:
        return []
    objects = shape.objects
    if 17 not in objects or shape.controller not in (0, *CONTROLLERS):
        if requested:
            raise BiosError('VBE7 voltage controller or normal voltage object is unsupported')
        return []
    normal, boost, lookup = objects[17], objects.get(16), objects.get(0)
    old = [integer(data, normal + 8), integer(data, boost + 8) if boost else 0]
    new = [requested.get(PATHS[i], old[i]) for i in range(2)]
    clocks = [(integer(clock_data, shape.position(r['fields']['VDDC'])),
               integer(clock_data, shape.position(r['fields']['EngineClock']), 3)) for r in shape.clocks()]
    aliases = {alias for alias, clock in clocks}
    for i, path in enumerate(PATHS):
        if path in requested and 0xff01 + i not in aliases:
            raise BiosError('Requested VBE7 voltage alias is not used by a clock record')
    has_boost = any(alias == 0xff02 and clock for alias, clock in clocks)
    couple = boost is not None and not has_boost and new[0] != old[0]
    if couple:
        if PATHS[1] in requested and new[1] != new[0]:
            raise BiosError('Boost voltage must equal normal voltage when no boost clock is active')
        new[1] = new[0]
    keys = [0xffffffff, 0xffffffff]
    if lookup is not None:
        rows = [lookup + 12 + i * 6 for i in range(data[lookup + 5])]
        for i in range(2):
            if i and boost is None:
                continue
            for row in rows:
                key = integer(data, row, 4)
                if integer(data, row + 4) == old[i] and (i == 0 or key != keys[0]):
                    keys[i] = key
                    break
    patches = []
    for i, at in enumerate((normal, boost)):
        if at is None or (new[i] == old[i] and not (i == 1 and couple)):
            continue
        patches.append((at + 8, new[i].to_bytes(4, 'little')))
        for row in range(data[at + 5]):
            patches.append((at + 12 + row * 6, new[i].to_bytes(2, 'little')))
            if not shape.gpio:
                patches.append((at + 14 + row * 6, CONTROLLERS[shape.controller].encode(new[i]).to_bytes(2, 'little')))
    if lookup is not None and not shape.gpio:
        for row in rows:
            key = integer(data, row, 4)
            for i in range(2):
                if (i == 0 or boost is not None) and key == keys[i]:
                    patches.append((row + 4, new[i].to_bytes(2, 'little')))
    return patches


def finish(data, result, shape, assign, *, compatibility: bool = False) -> None:
    clocks = shape.clocks()
    selected = set()
    changed_aliases = set()
    for i, record in enumerate(clocks):
        fields = record['fields']
        start = shape.position(fields['EngineClock'])
        if data[start:start + 8] != result[start:start + 8]:
            selected.add(i)
            changed_aliases.add(integer(result, start + 6))
    if compatibility:
        if len(data) > 0x20000 or data[2] * 512 > len(data) or data[2] * 512 < 0x70:
            raise BiosError('VBE7 requires a complete ROM of at most 128 KiB')
        states = shape.sections.get('states', {}).get('records', [])
        if len(states) < 2 or 'extended_header' not in shape.sections or 'vddc_sclk_dependency' not in shape.sections:
            raise BiosError('VBE7 requires default state, OverDrive limits and voltage dependencies')
        visible = [f['value'] for name, f in states[1]['fields'].items() if name.startswith('ClockInfoIndex')]
        selected.update(list(dict.fromkeys(visible))[:4])
        for index in selected:
            for name in ('EngineClock', 'MemoryClock'):
                f = clocks[index]['fields'][name]
                at = shape.position(f)
                # Explicit compatibility mode intentionally rounds requested clocks.
                result[at:at + 3] = (integer(result, at, 3) // 100 * 100).to_bytes(3, 'little')
        for name in ('MaxEngineClock', 'MaxMemoryClock'):
            f = shape.sections['extended_header']['records'][0]['fields'][name]
            at = shape.position(f)
            result[at:at + 4] = (integer(result, at, 4) // 100 * 100).to_bytes(4, 'little')
        changed_aliases.update((0xff01, 0xff02))
    maxima = {alias: 0 for alias in changed_aliases if alias in (0xff01, 0xff02)}
    for record in clocks:
        at = shape.position(record['fields']['EngineClock'])
        alias = integer(result, at + 6)
        if alias in maxima:
            maxima[alias] = max(maxima[alias], integer(result, at, 3))
    for record in shape.sections.get('vddc_sclk_dependency', {}).get('records', []):
        at = shape.position(record['fields']['Clock'])
        maximum = maxima.get(integer(result, at + 3), 0)
        if maximum > integer(result, at, 3):
            assign(at, maximum.to_bytes(3, 'little'), b'\xff' * 3)
    if compatibility:
        image = Image(data)
        pci = integer(data, image.header + 0x1c)
        if data[pci:pci + 4] != b'PCIR':
            raise BiosError('VBE7 PCI directory is invalid')
        following = data[pci + 16] * 512
        if not data[pci + 21] & 128 and data[following:following + 2] == b'\x55\xaa':
            next_pci = following + integer(data, following + 24)
            if next_pci + 21 > len(data):
                raise BiosError('Truncated following VBE7 PCI image')
            if data[next_pci + 20] == 3:
                result[pci + 21] |= 128
