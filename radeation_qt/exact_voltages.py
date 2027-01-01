"""Set a level of the regulator chip to the voltage that a PowerPlay state asks for.

The chip holds four voltages. A new one needs a level that nothing else uses, or that only the same state uses. The
functions propose edits and then compare what the driver selects before and after them, so that nothing else changes.
"""
from collections.abc import Mapping

from radeation_cli.atombios.regulators import Level, formula_matches, select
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
    return set(range(lowest + 1, max(names)[0] + 1))  # The BIOS does not say, so keep all levels above the fixed voltages.


Names = list[tuple[int, int]]  # A voltage in mV and its level for each row, in the order of the BIOS


def _registers(document: EditorDocument) -> dict[int, list[tuple[Level, FieldBinding]]]:
    """Return the fields with the code of each VDDC level. Some levels have one for each kind of chip."""
    result = {}
    for level, field in document.voltage_levels() + document.replaced_levels():
        if level.rail == 'VDDC':
            result.setdefault(level.number, []).append((level, field))
    return result


def _names(rows: dict) -> Names:
    return [(label.voltage, label.number) for label in rows.get('VDDC', [])]


def _rename(fields: list[tuple[FieldBinding, FieldBinding]], old: Names, new: Names) -> dict[str, int]:
    """Return the edits that replace the names of the levels. The pins follow their level."""
    pins = {number: field.value for (_, number), (field, _) in zip(old, fields)}
    return {field.key: value for (name, number), row in zip(new, fields) for field, value in zip(row, (pins[number], name))
            if field.value != value}


def _follows(field: FieldBinding) -> bool:
    """Return whether another field decides the value of this one, such as the voltage of an ID. It accepts no other value then."""
    return field.value != field.entry['value']


def _set_by_hand(document: EditorDocument, field: FieldBinding) -> bool:
    """Return whether the code of a level comes from the user and not from an exact voltage."""
    return (field.value != field.original and not (field.automatic and field.value == field.entry['value'])
            and all(field is not other for _, other in document.replaced_levels()))


def _replace(document: EditorDocument, names: Names, new: Names) -> Names:
    """Return the rows with new names for some levels. They stay in rising order, unless one cannot move."""
    result = []
    for name, number in names:
        found = [item for item in new if item[1] == number]  # On the HD 5870, two rows share a level.
        result.append(found[min(sum(item[1] == number for item in result), len(found) - 1)] if found else (name, number))
    return result if any(_follows(field) for row in _name_fields(document) for field in row) else sorted(result)


def _edits(document: EditorDocument, names: Names, new: Names, levels: dict[str, int], voltages: dict[str, int]) -> dict[str, int]:
    """Return all edits for new codes of the levels, new names and new voltages of clock records."""
    edits = voltages | levels | (_rename(_name_fields(document), names, new) if new != names else {})
    linked = document._linked_voltages(voltages)
    stock, top, limit = _names(document.source_labels), max(names)[0], max(new)[0]
    for voltage in _dependencies(document):
        # The driver finds no level for a dependency above the highest name.
        value = max(voltage.original, voltage.value) if voltage.automatic else voltage.value
        if (voltage.key not in linked and value <= max(max(stock)[0], top) and min(value, limit) != voltage.value and voltage.editable
                and not _manual(voltage)):
            edits[voltage.key] = min(value, limit)
    return edits


def _dependencies(document: EditorDocument) -> list[FieldBinding]:
    return [row['Voltage'] for section in ('vddc_sclk_dependency', 'vddc_mclk_dependency') for row in document._pp_records(section)]


def _manual(field: FieldBinding) -> bool:
    return field.value != field.original and not field.automatic


def _conflict(document: EditorDocument, binding: FieldBinding, names: Names, new: Names, edits: dict[str, int],
              restoring: bool = False) -> str:
    """Return what else gets another voltage with these edits, if anything.

    When restoring, a clock record can also get back the level that it has in the source BIOS, if it has its source value.
    But if this is the name of a level with another voltage, the record can have an exact voltage.
    """
    if any(_follows(field) and field.value != value for field, value in ((document.by_key[key], value) for key, value in edits.items())):
        return 'a level that follows another edit'
    registers = _registers(document)
    records = document._pp_records('clocks')
    after = edits | document._linked_voltages(edits)
    if any(_manual(voltage) and voltage.key not in after and max(new)[0] < voltage.value <= max(names)[0] for voltage in _dependencies(document)):
        return 'a voltage that you changed in a dependency table'
    without = {binding.key: 0}  # To find the records that get their voltage from this one
    without |= document._linked_voltages(without)
    source = {b.key: b.original for b in document.bindings if b.key.startswith('pp/') and b.name in ('VDDC', 'VDDCI', 'Voltage')}
    stock = _names(document.source_labels)
    boot = next(b.value for b in document.bindings if _is_boot_voltage(b))
    fixed = [voltage.value for i in range(len(records)) if document.uses_voltage(i) for voltage in document.record_voltages(i, 'VDDC')
             if voltage.value < 0xff00]

    def output(direct: Mapping[str, int], number: int | None) -> tuple:
        return tuple(direct.get(field.key, field.value) for _, field in registers.get(number, []))

    def outputs(items: Names, direct: Mapping[str, int], voltage: int) -> list:
        voltages = [voltage] if voltage < 0xff00 else sorted(_voltages_of_id(document, voltage, names, max([*fixed, boot])))
        return [output(direct, select(items, value)) for value in voltages]

    def started(items: Names, direct: Mapping[str, int]) -> list:
        # Some BIOSes round the startup voltage up and some down.
        return [output(direct, select(items, boot)),
                output(direct, next((number for name, number in reversed(items) if name <= boot), None))]

    if started(names, {}) != started(new, edits):
        return 'the voltage at startup'
    for i, record in enumerate(records):
        if record['VDDC'] is binding or not document.uses_voltage(i):
            continue
        original = (restoring and after.get(record['VDDC'].key, record['VDDC'].value) == record['VDDC'].original
                    and not any(name == record['VDDC'].original and field.value != field.original
                                for name, number in names for _, field in registers.get(number, [])))
        for before, (now, *_), (other, *_), (first, *_) in zip(
                document.voltages_by_state(i, 'VDDC'), document.voltages_by_state(i, 'VDDC', after, [name for name, _ in new]),
                document.voltages_by_state(i, 'VDDC', without), document.voltages_by_state(i, 'VDDC', source, [name for name, _ in stock])):
            follows = before.source and other != before.value
            if follows and now == edits[binding.key]:
                continue  # It got the voltage of this record before, and still does.
            if original and outputs(new, edits, now) == outputs(stock, edits, first):
                continue
            if outputs(names, {}, now if follows else before.value) != outputs(new, edits, now):
                return f'clock record {i}'
    # The Linux driver also asks for up to 900 mV at high display clocks.
    floors = {900} | {record['Voltage'].value for record in document._pp_records('vce_limits') if 'Voltage' in record}
    if any(select(names, floor) is not None and select(new, floor) is None for floor in floors):
        return 'the display or the video encoder'
    return ''


def _is_boot_voltage(binding: FieldBinding) -> bool:
    return binding.key.lower().endswith('bootup_vddc_voltage') or binding.key.lower() == 'firmware/bootupvddcvoltage'


def _has_levels(document: EditorDocument, binding: FieldBinding) -> bool:
    """Return whether the field is the voltage of a clock record that selects a known regulator level."""
    return (any(record.get('VDDC') is binding and document.uses_voltage(i) for i, record in enumerate(document._pp_records('clocks')))
            and bool(document.voltage_levels())
            and any(_is_boot_voltage(b) for b in document.bindings)
            and {label.number for label in document.voltage_labels().get('VDDC', [])} == _registers(document).keys())


def restore(document: EditorDocument, binding: FieldBinding, value: int) -> dict[str, int]:
    """Return the edits that put an ID or the source value into a field, with the levels that an exact voltage took from it."""
    plain = {binding.key: value}
    if not binding.key.startswith('pp/'):  # Older cards have no regulator levels.
        return plain
    stock, names = _names(document.source_labels), _names(document.voltage_labels())
    if not _has_levels(document, binding):
        if (binding.key.startswith('pp/vddc_') and binding.name == 'Voltage' and value < 0xff00 and names and select(names, value) is None
                and select(stock, value) is not None):
            raise ValueError(f'The highest VDDC is now {max(names)[0]} mV. Change the clock record with this voltage first.')
        return plain
    if value < 0xff00:
        needed = {select(stock, value)}
    else:
        needed = {label.number for label in document.source_labels['VDDC'] if label.leakage_id == value}
        lowest = max((record['VDDC'].original for record in document._pp_records('clocks') if record['VDDC'].original < 0xff00), default=0)
        needed = needed or {number for name, number in stock if name > lowest}
    registers = _registers(document)
    following = {number for (_, number), (_, field) in zip(names, _name_fields(document)) if _follows(field)}

    def changed(number: int) -> tuple[bool, dict[str, int]]:
        """Return whether a level has another name, and the source codes that an exact voltage replaced."""
        now, source = ({name for name, item in items if item == number} for items in (names, stock))
        return now != source and number not in following, {
            field.key: field.original for _, field in registers[number]
            if field.value != field.original and not _set_by_hand(document, field)}

    def attempt(numbers: set[int]) -> tuple[dict[str, int], str]:
        new = _replace(document, names, [item for item in stock if item[1] in numbers])
        edits = _edits(document, names, new, {key: code for number in numbers for key, code in changed(number)[1].items()}, plain)
        return edits, _conflict(document, binding, names, new, edits, restoring=True)

    taken = {number for number in needed - {None} if any(changed(number))}
    # An exact voltage can also have used a spare level, which goes back if nothing else needs it after this edit.
    spare = {number for number in registers.keys() - taken if changed(number)[1]}
    edits, conflict = attempt(taken | spare)
    if conflict:
        for number in sorted(spare):
            if not attempt(taken | {number})[1]:
                taken.add(number)
        edits, conflict = attempt(taken)
    if not conflict:
        return edits
    if taken and (value >= 0xff00 or value == binding.value) or value < 0xff00 and select(names, value) is None and select(stock, value) is not None:
        raise ValueError(f'The level for this voltage now belongs to {conflict}. Change that first, or use Undo.'
                         + (' You can also change the level in the lookup table.' if value < 0xff00 else ''))
    return _edits(document, names, names, {}, plain)


def exact_voltage(document: EditorDocument, binding: FieldBinding, voltage: int) -> tuple[dict[str, int] | None, str]:
    """Return the edits that give a clock record this voltage in mV, or why there are none.

    Both are empty if the BIOS has no regulator levels that the driver selects with this field.
    """
    if not 800 <= voltage <= 1400 or not _has_levels(document, binding):
        return None, ''
    if problem := document.voltage_problem(binding, voltage):
        return None, problem
    registers, names = _registers(document), _names(document.voltage_labels())

    def attempt(new: Names, name: int, codes: dict[str, int]) -> tuple[dict[str, int] | None, str]:
        if document.voltage_problem(binding, name):
            return None, ''
        edits = _edits(document, names, new, codes, {binding.key: name})
        conflict = _conflict(document, binding, names, new, edits)
        return None if conflict else edits, conflict

    ready = {number for number, items in registers.items() if all(field.value == level.nearest(voltage) for level, field in items)}
    for name in [voltage] + [name for name, _ in names]:
        if select(names, name) in ready and (edits := attempt(names, name, {})[0]):
            return edits, ''

    if not formula_matches(Image(document.original_rom, strict=False)):
        return None, ('The levels do not match the voltages that the source BIOS lists for them, so the regulator may be '
                      'another chip. Change a level in the lookup table only if you know the chip.')
    level = registers[names[0][1]][0][0]
    if abs(level.voltages[level.nearest(voltage)] - voltage) > 6.25:  # Half of the largest step
        return None, f'The regulator can give {min(level.usable.values()):g} to {max(level.usable.values()):g} mV.'
    fields = _name_fields(document)
    rename = [field.value for _, field in fields] == [name for name, _ in names]
    outputs = {number: items[0][0].voltages.get(items[0][1].value, 0) for number, items in registers.items()}
    current = select(names, binding.value) if binding.value < 0xff00 else next(
        (label.number for label in document.voltage_labels()['VDDC'] if label.leakage_id == binding.value), None)
    affected = set()
    manual = {number for number, items in registers.items() if any(_set_by_hand(document, field) for _, field in items)}
    for number in sorted(registers.keys() - manual, key=lambda number: (number != current, abs(outputs[number] - voltage))):
        if rename:  # One more or less avoids a level with the same name and states that ask for the same number.
            attempts = [_replace(document, names, [(name, number)])
                        for name in (voltage, voltage + 1, voltage - 1) if level.nearest(name) == level.nearest(voltage)]
        else:
            order = [voltage if item[1] == number else outputs[item[1]] for item in names]
            attempts = [names] if order == sorted(order) else []
        for new in attempts:
            name = next(name for name, item in new if item == number)
            if select(new, name) == number:
                edits, conflict = attempt(new, name, {field.key: level.nearest(voltage) for level, field in registers[number]})
                if edits:
                    return edits, ''
                affected |= {conflict} - {''}
    waiting = [i for i, record in enumerate(document._pp_records('clocks')) if record['VDDC'] is not binding and record['VDDC'].value >= 0xff00]
    return None, ('No level of the regulator is free.' + (f" A change would also affect {' or '.join(sorted(affected))}." if affected else '')
                  + (f" The voltage of {' and '.join(f'VDDC-{number}' for number in sorted(manual))} was changed before. Edit it in the lookup table." if manual else '')
                  + (f' Clock record {waiting[0]} still has an ID, which can need several levels.' if waiting else ''))
