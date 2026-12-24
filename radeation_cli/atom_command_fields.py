"""Source-backed editor rows from reachable, lifted ATOM instructions."""
from collections.abc import Iterable
from functools import lru_cache

from .gcn_fields import Fields
from .binary import BiosError, Image
from . import atom_decompile, codec
from .atom_disasm import decode_instruction


# MOVE and DELAY_MS/DELAY_US: the only instructions whose literals are listed.
_LITERAL_OPCODES = {*range(1, 7), 80, 81}


# Exports, imports and edits revisit the same few images; decompiling dominates each visit.
@lru_cache(maxsize=4)
def _literals(data: bytes) -> tuple[dict, tuple[dict, ...]]:
    """Return decompiler status and every literal operand worth listing. Callers must copy both."""
    program = atom_decompile.decompile_rom(data)
    rows = []
    for function in program.functions:
        if not function.complete or function.alias_of is not None:
            continue
        table = function.table
        raw = data[table['offset']:table['offset'] + table['size']]
        for source in function.instructions:
            if raw[source.table_offset] not in _LITERAL_OPCODES:
                continue
            instruction = decode_instruction(raw, source.table_offset)
            name, operands = instruction['name'], instruction['operands']
            delay = name in ('DELAY_MS', 'DELAY_US')
            if not delay and not (name == 'MOVE' and operands[-1]['space'] == 'IMM'
                                  and operands[0]['space'] in ('REG', 'PLL', 'MC', 'PS')):
                continue
            operand = operands[-1]
            offset, size = table['offset'] + operand['encoded_offset'], operand['encoded_size']
            label = ('Delay' if delay else f"MOVE {operands[0]['space']}[{operands[0]['value']:#x}] immediate")
            row = dict(offset=offset, size=size, bits=size * 8, table_index=table['index'],
                       relative=source.table_offset, name=f'{label} at +{source.table_offset:#x}',
                       group=f'Decompiled / {function.name}', editable=delay,
                       description='Literal operand of a reachable, fully lifted ATOM instruction.',
                       source=dict(kind='command', index=table['index'], relative=operand['encoded_offset'],
                                   offset=offset, size=size, instruction_offset=source.rom_offset))
            if delay:
                row['unit'] = 'ms' if name == 'DELAY_MS' else 'us'
            else:
                row['reason'] = 'Literal is identified; its hardware domain or parameter meaning is not established.'
            rows.append(row)
    return dict(available=True, bytecode_complete=program.complete, coverage=program.coverage,
                functions=len(program.functions)), tuple(rows)


def discover(data: bytes, existing: Iterable[dict]) -> tuple[dict, list[dict]]:
    """Return decompiler status and fixed-width operands, without executing firmware."""
    try:
        status, literals = _literals(bytes(data))
    except BiosError as error:
        return dict(available=False, reason=str(error)), []
    occupied = set()
    for field in existing:
        if not field.get('editable', field.get('supported') and not field.get('read_only')):
            continue
        width = field.get('size', codec.WIDTHS.get(field['kind'], field.get('length', 0)))
        occupied.update(range(field['offset'], field['offset'] + width))
    rows = []
    for literal in literals:
        span = range(literal['offset'], literal['offset'] + literal['size'])
        if not occupied.isdisjoint(span):
            continue
        occupied.update(span)
        rows.append(dict(literal, source=dict(literal['source'])))
    return dict(status, coverage=dict(status['coverage']), discovered_operands=len(rows),
                editable_operands=sum(row['editable'] for row in rows)), rows


def append_legacy(data: bytes, schema: dict) -> dict:
    summary, rows = discover(data, schema['fields'])
    schema['decompiler'] = summary
    for row in rows:
        field = dict(path=[99, row['table_index'], row['relative']], tab='Decompiled',
                     function=row['group'].split(' / ', 1)[1], name=row['name'],
                     offset=row['offset'], kind={1:'u8', 2:'u16', 4:'u32'}[row['size']],
                     bits=row['bits'], choices=[], ext_flags=0, supported=True, read_only=not row['editable'],
                     unsupported_reason='', optional=True, source=row['source'],
                     description=row['description'], anchor=['command', row['table_index'],
                                                            row['source']['relative']])
        if 'unit' in row:
            field['unit'] = row['unit']
        if 'reason' in row:
            field['reason'] = row['reason']
            field['description'] += ' ' + row['reason']
        schema['fields'].append(field)
    return schema


def append_fields(data: bytes, fields: Fields) -> dict:
    summary, rows = discover(data, fields.items)
    for row in rows:
        field = fields.add(f"command_constants/{row['table_index']}/{row['relative']}",
                           row['group'], row['name'], row['offset'], row['size'],
                           editable=row['editable'], unit=row.get('unit'),
                           description=row['description'], reason=row.get('reason'))
        field['source'] = row['source']
    return summary


def gpio_voltage_domains(data: bytes) -> dict[int, list[int]]:
    """Read supported physical mV values from VoltageObjectInfo 3.1 GPIO LUTs."""
    image = Image(data, strict=False)
    table = next((t for t in image.tables if (t['kind'], t['index']) == ('data', 32)), None)
    if not table or (table['format'], table['revision']) != (3, 1):
        return {}
    cursor, end, domains = table['offset'] + 4, table['offset'] + table['size'], {}
    while cursor + 4 <= end:
        rail, mode = data[cursor:cursor + 2]
        size = int.from_bytes(data[cursor + 2:cursor + 4], 'little')
        if size < 4 or cursor + size > end:
            return {}
        if mode == 0 and size >= 12 and 12 + 6 * data[cursor + 5] == size:
            values = {int.from_bytes(data[pos:pos + 2], 'little')
                      for pos in range(cursor + 16, cursor + size, 6)}
            if values:
                domains.setdefault(rail, set()).update(values)
        cursor += size
    return {rail: sorted(values) for rail, values in domains.items()}


def constrain(field: dict, values: list[int] | None) -> None:
    if not values:
        return
    field['allowed_values'] = values
    field['choices'] = [dict(label=f'{value} mV', value=value) for value in values]


def constrain_fields(data: bytes, fields: Iterable[dict]) -> None:
    domains = gpio_voltage_domains(data)
    rails = {'BootUpVDDCVoltage': 1, 'BootUpMVDDCVoltage': 3,
             'BootUpVDDCIVoltage': 4, 'BootUpVDDGFXVoltage': 5}
    for field in fields:
        rail = rails.get(field['name'])
        if rail:
            constrain(field, domains.get(rail))
