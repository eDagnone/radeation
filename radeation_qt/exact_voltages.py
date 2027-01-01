"""Set a level of the regulator chip to the voltage that a PowerPlay state asks for.

The chip holds four voltages. A new one needs a level that nothing else uses, or that only the same state uses.
"""
from radeation_cli.atombios.regulators import Level, assign, formula_matches, labels, select
from radeation_cli.binary import Image

from .document import EditorDocument, FieldBinding


def _name_fields(document: EditorDocument) -> list[tuple[FieldBinding, FieldBinding]]:
    """Return the fields with the pins and the voltage of each VDDC row, in the order of the BIOS, if the BIOS has them."""
    for pins, voltage in (('/lut/{}/voltage_gpio_reg_val', '/lut/{}/voltage_level_mv'), ('/voltage_code_{}', '/voltage_value_{}_mv')):
        first = int('lut' not in pins)
        for key in [key for key in document.by_key if key.startswith('voltage/') and key.endswith(pins.format(first))]:
            root, rows = key.removesuffix(pins.format(first)), []
            kind = document.by_key.get(root + '/voltage_type')
            while kind is None or kind.value == 1:
                at = len(rows) + first
                if root + pins.format(at) not in document.by_key:
                    return rows
                rows.append((document.by_key[root + pins.format(at)], document.by_key[root + voltage.format(at)]))
    return []


def _voltages_of_id(document: EditorDocument, value: int, names: list[tuple[int, int]], lowest: int) -> set[int]:
    """Return all voltages in mV that the driver can use for an ID."""
    for key, mode in document.by_key.items():
        if key.startswith('voltage/objects/') and key.endswith('/voltage_mode') and mode.value == 0xff12 - value:
            root = key.removesuffix('voltage_mode') + 'lut/'
            return {b.value for b in document.bindings if b.key.startswith(root) and b.name == 'VoltageLevel'}
    return set(range(lowest + 1, names[-1][0] + 1))  # The BIOS does not say, so keep all levels above the fixed voltages.


def _registers(document: EditorDocument) -> dict[int, list[tuple[Level, FieldBinding]]]:
    """Return the fields with the code of each VDDC level. Some levels have one for each kind of chip."""
    result = {}
    for level, field in document.voltage_levels() + document.replaced_levels():
        if level.rail == 'VDDC':
            result.setdefault(level.number, []).append((level, field))
    return result


def _rename(fields: list[tuple[FieldBinding, FieldBinding]], old: list[tuple[int, int]], new: list[tuple[int, int]]) -> dict[str, int]:
    """Return the edits that replace the names of the levels. The pins follow their level."""
    pins = {number: field.value for (_, number), (field, _) in zip(old, fields)}
    return {field.key: value for (name, number), row in zip(new, fields) for field, value in zip(row, (pins[number], name))}


def restore_id(document: EditorDocument, binding: FieldBinding, value: int) -> dict[str, int]:
    """Return the edits that put an ID back into a clock record, with the levels that the ID needs."""
    edits = {binding.key: value}
    if not any(record.get('VDDC') is binding for record in document._pp_records('clocks')) or not document.voltage_levels():
        return edits
    stock = labels(Image(document.original_rom, strict=False)).get('VDDC', [])
    names = [(label.voltage, label.number) for label in document.voltage_labels().get('VDDC', [])]
    numbers = {label.number for label in stock if label.leakage_id == value}
    if not numbers:
        records = [record['VDDC'].original for record in document._pp_records('clocks')]
        lowest = max((voltage for voltage in records if voltage < 0xff00), default=0)
        numbers = {label.number for label in stock if label.voltage > lowest}
    changed = {field.key: field.original for number in numbers for _, field in _registers(document).get(number, [])
               if field.value != field.original}
    new = sorted([item for item in names if item[1] not in numbers]
                 + [(label.voltage, label.number) for label in stock if label.number in numbers])
    if not changed and new == sorted(names):
        return edits
    for record in document._pp_records('clocks'):
        voltage = record['VDDC'].value
        if record['VDDC'] is not binding and voltage < 0xff00 and (
                select(names, voltage) in numbers or select(new, voltage) != select(names, voltage)):
            raise ValueError(f'Other clock records use {voltage} mV on a level that this ID needs. Change them first, or use Undo.')
    return edits | changed | (_rename(_name_fields(document), names, new) if new != names else {})


def exact_voltage(document: EditorDocument, binding: FieldBinding, voltage: int) -> tuple[dict[str, int] | None, str]:
    """Return the edits that give a clock record this voltage in mV, or why there are none.

    Both are empty if the BIOS has no regulator levels that the driver selects with this field.
    """
    records = document._pp_records('clocks')
    record = next((item for item in records if item.get('VDDC') is binding), None)
    rows = document.voltage_labels().get('VDDC', []) if document.voltage_levels() else []
    if record is None or not rows or not 800 <= voltage <= 1400:
        return None, ''
    registers = _registers(document)
    names = [(label.voltage, label.number) for label in rows]
    if {number for _, number in names} != registers.keys():
        return None, ''

    def nearest(level: Level) -> int:
        return min(level.voltages, key=lambda code: abs(level.voltages[code] - voltage))

    selected = select(names, voltage)
    if selected is not None and all(field.value == nearest(level) for level, field in registers[selected]):
        return None, ''  # The driver already selects it.

    if not formula_matches(Image(document.original_rom, strict=False)):
        return None, ('The levels do not match the voltages that the source BIOS lists for them, so the regulator may be '
                      'another chip. Change a level in the lookup table only if you know the chip.')
    level = registers[names[0][1]][0][0]
    if abs(level.voltages[nearest(level)] - voltage) > 6.25:  # Half of the largest step
        return None, f'The regulator can give {min(level.voltages.values()):g} to {max(level.voltages.values()):g} mV.'
    users, ids, linked = set(), set(), document._linked_voltages({binding.key: voltage})
    top = [levels[-1] for performance, levels in document._levels_of_states() if performance and levels]
    for other in records:
        if other is record:
            continue
        needs = [other['VDDC'].value]
        for dependency in document._dependencies(other, {}):
            # The driver limits a clock above the table to the voltage of the fastest state.
            source = dependency or records[top[-1]]['VDDC'] if dependency or top else None
            if source is not None and source is not binding:
                needs.append(linked.get(source.key, source.value))
        if max(needs) != voltage:  # Otherwise it gets the same new level.
            (ids if max(needs) >= 0xff00 else users).add(max(needs))
    boot = next((b.value for b in document.bindings if b.key.lower().endswith('bootup_vddc_voltage')
                 or b.key.lower() == 'firmware/bootupvddcvoltage'), None)
    if boot is None:
        return None, ''
    for value in ids:
        users |= _voltages_of_id(document, value, names, max(users | {boot}))
    # The Linux driver also asks for up to 900 mV at high display clocks.
    floors = {900} | {record['Voltage'].value for record in document._pp_records('vce_limits') if 'Voltage' in record}
    fields = _name_fields(document)
    rename = [field.value for _, field in fields] == [name for name, _ in names]
    outputs = {number: items[0][0].voltages.get(items[0][1].value, 0) for number, items in registers.items()}
    preferred = next((label.number for label in rows if binding.value in (label.leakage_id, label.voltage)), None)
    found = assign(names, voltage, outputs, rename, preferred, users, boot,
                   {value for value in floors if value <= names[-1][0]})
    if found is None:
        waiting = [i for i, item in enumerate(records) if item is not record and item['VDDC'].value >= 0xff00]
        return None, ('All levels of the regulator that could be changed are in use at startup, by other clock records, or by the display or video encoder.'
                      + (f' Clock record {waiting[0]} still has an ID, which can need several levels.' if waiting else ''))
    number, new = found
    name = next(item for item, level in new if level == number)
    edits = {binding.key: name}
    for other in records:
        if other['VDDC'].value == voltage:
            edits[other['VDDC'].key] = name
    for level, field in registers[number]:
        edits[field.key] = nearest(level)
    if rename:
        edits |= _rename(fields, names, new)
    if problem := document.voltage_problem(binding, name, exact=True):
        return None, problem
    return edits, ''
