"""Validated parameters in the early internal SpeedFanControl 1.2 program."""
from dataclasses import dataclass


@dataclass(frozen=True)
class FanParameter:
    relative: int
    low: int
    bits: int
    name: str
    unit: str
    description: str


# The two verified programs differ in controller immediates, not instructions.
# Retaining the complete program also validates branches, data-block selection,
# the four LUT copies to registers 0x204..0x207, and PROCESS_DS framing.
_PROGRAM = bytes.fromhex(
    'cd00010200000105fc0130e106014aa54c0004441b0007e5fc01fe'
    '0105fe017b7800180105ff01550e01040105000207000000'
    '010501022f2900000105020287211e0001050302281acb00'
    '010d400009024ae5410002449700010d440050000d25440004'
    '4a254700804464000308414f0003a2414109a5410f07250002f0'
    '0d32000241090d41f003150d4103070dff013fe00d0aff0141'
    '66ff2d0d42bc00010404020000010405020400010406020800'
    '010407020c005b7a1300010814464b50555a5f621b2325272a2d3087ff')
_VARIABLE = set(range(0x1f, 0x23)) | set(range(0xbc, 0xcc))
for _start in (0x37, 0x3f, 0x47):
    _VARIABLE.update(range(_start, _start + 4))


_COMPACT_PROGRAM = bytes.fromhex(
    '5f00010200003700000105db012f6c08000105dc0187002612'
    '0105dd012812cb500105e2010280000066ff2d0d424e00'
    '0104de0100000104df0104000104e00108000104e1010c00'
    '5b7a130001083c46505a5d5f6164283643515e6c7987ff')
_COMPACT_VARIABLE = set(range(0x4e, 0x5e))
for _start in (0x0d, 0x15, 0x1d, 0x25):
    _COMPACT_VARIABLE.update(range(_start, _start + 4))


def parameters(image):
    """Return table-relative, disjoint parameters only for the proven program."""
    table = next((t for t in image.tables if (t['kind'], t['index']) == ('command', 57)), None)
    if table is None or (table['format'], table['revision']) != (1, 2):
        return []
    programs = {len(_PROGRAM): (_PROGRAM, _VARIABLE),
                len(_COMPACT_PROGRAM): (_COMPACT_PROGRAM, _COMPACT_VARIABLE)}
    if table['size'] not in programs:
        return []
    program, variable = programs[table['size']]
    code = image.span(table['offset'], table['size'])
    if any(actual != expected for i, (actual, expected) in enumerate(zip(code, program))
           if i not in variable):
        return []
    compact = program is _COMPACT_PROGRAM
    relatives = {0x37: 0x0d, 0x3f: 0x15, 0x47: 0x1d, 0xbc: 0x4e, 0xc4: 0x56}
    result = []

    def add(relative, low, bits, name, unit, description) -> None:
        if compact:
            base = next((base for base in sorted(relatives, reverse=True) if relative >= base), None)
            relative = relatives[base] + relative - base
        result.append(FanParameter(relative, low, bits, name, unit, description))

    for relative, low, bits, name, unit, description in (
        (0x37, 0, 8, 'Static fan duty', 'PWM counts', 'FDO_STATIC_DUTY; raw controller encoding, not percent.'),
        (0x37, 8, 8, 'Fan spin-up duty', 'PWM counts', 'FAN_SPINUP_DUTY; raw controller encoding, not percent.'),
        (0x37, 16, 1, 'Manual fan output', 'encoding', 'FDO_PWM_MANUAL; manual output bit used when mode 4 is selected.'),
        (0x37, 17, 6, 'Fan PWM hysteresis', 'encoding', 'FDO_PWM_HYSTER; controller hysteresis encoding.'),
        (0x37, 23, 1, 'Fan PWM ramp enabled', 'encoding', 'FDO_PWM_RAMP_EN; 0=disabled, 1=enabled.'),
        (0x37, 24, 8, 'Fan PWM ramp', 'encoding', 'FDO_PWM_RAMP; controller ramp encoding.'),
        (0x3f, 0, 8, 'Fan full-duty reference', 'PWM counts', 'FMAX_DUTY100; reference count for full fan duty, not a percentage.'),
        (0x3f, 8, 8, 'Minimum fan duty', 'PWM counts', 'FMIN_DUTY; raw controller encoding, not percent.'),
        (0x3f, 16, 8, 'Fan transfer-function M', 'encoding', 'M; controller transfer-function coefficient.'),
        (0x47, 0, 8, 'Minimum fan temperature', '°C', 'TMIN; minimum-temperature register value.'),
        (0x47, 8, 3, 'Fan spin-up time', 'encoding', 'FAN_SPINUP_TIME; 0=200 ms, 1=1 s, 2=2 s, 3=4 s, 4=disabled, 5=1 ms for debugging; 6..7 undocumented.'),
        (0x47, 11, 3, 'Fan PWM mode', 'encoding', 'FDO_PWM_MODE; 0=static e-fuse, 1=static duty register, 2=transfer function, 3=lookup table, 4=manual output; 5..7 undocumented.'),
        (0x47, 14, 3, 'Minimum temperature hysteresis', 'encoding', 'TMIN_HYSTER; controller temperature hysteresis encoding.'),
    ):
        add(relative, low, bits, name, unit, description)
    if compact:
        add(0x47, 17, 8, 'Maximum fan temperature', '°C',
            'TMAX; maximum-temperature register value.')
    for index in range(8):
        add(0xbc + index, 0, 8, f'Fan point {index} temperature', '°C',
            f'Lookup temperature T{index}; copied to the internal controller lookup registers.')
        add(0xc4 + index, 0, 8, f'Fan point {index} PWM', 'PWM counts',
            f'Lookup PWM F{index}; raw controller count, not percent. Full-duty reference is FMAX_DUTY100.')
    return result


def refresh_fields(image, fields, expected_tables):
    """Enrich equivalent captured fields, or add a single owner for missing bits."""
    specs = parameters(image)
    if not specs:
        # Captured fields are only meaningful with the program that owns them.
        known_table = next((t for t in expected_tables if (t['kind'], t['index']) == ('command', 57)), None)
        if (known_table and (known_table['format'], known_table['revision']) == (1, 2)
                and known_table['size'] in (len(_PROGRAM), len(_COMPACT_PROGRAM))):
            for field in fields:
                if field.get('anchor', [])[:2] == ['command', 57]:
                    field.update(supported=False, unsupported_reason='Unrecognized early fan command program')
        return fields
    table = image.table('command', 57)
    by_offset = {}
    for field in fields:
        by_offset.setdefault(field.get('offset'), []).append(field)
    for index, spec in enumerate(specs):
        offset = table['offset'] + spec.relative
        mask = ((1 << spec.bits) - 1) << spec.low
        def same(field):
            if field['kind'] == 'bits':
                return field['low_bit'] == spec.low and field['high_bit'] + 1 == spec.low + spec.bits
            return field['kind'] == 'u8' and mask == 255
        matches = [field for field in by_offset.get(offset, []) if same(field)]
        if matches:
            field = matches[0]
        else:
            field = dict(path=[1, 90, index], tab='Performance', function='Early internal fan control',
                         name=spec.name, offset=offset,
                         kind='u8' if spec.low == 0 and spec.bits == 8 else 'bits', radix=10,
                         low_bit=spec.low, high_bit=spec.low + spec.bits - 1,
                         ext_flags=0,
                         supported=True, read_only=False, unsupported_reason='', choices=[],
                         anchor=['command', 57, spec.relative], optional=True)
            fields.append(field)
        field.update(supported=True, read_only=False, unsupported_reason='',
                     unit=spec.unit, description=spec.description, bits=spec.bits,
                     source=dict(kind='command', index=57, relative=spec.relative,
                                 offset=offset, size=1 if field['kind'] == 'u8' else 4,
                                 low=spec.low, bits=spec.bits), choices=[])
    return fields
