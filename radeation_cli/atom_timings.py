"""Memory timing sets stored as immediates in Radeon X700 to X1950 command tables.

These cards have no timing data table. A command table selects a memory type, a
memory vendor, a strap or a clock range, then moves constants into the timing
registers. This module follows every path of such a table and reports, for each
timing set, the constants that are still in effect when the table ends.

Register layouts: RaBiT 2.2.1 getters 0x408de0 (RV515) and 0x409810 (R520,
R580, RV530). R4xx uses the RV515 positions; Linux r100.c reads the same
tRCD, tRP and tRAS fields. R520 tRCDWA, tRCDRA and tRC take the positions that
MC_SEQ_RAS_TIMING has on later cards.
"""
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from .atom_disasm import _TABLE_NAMES, disassemble_table
from .binary import BiosError, Image
from .memory_timing_names import timing_name

# Name, register, low bit, bits and clock cycles for an encoded value.
_COMMON = (
    ('trcdr', 'timing', 0, 4, '(value + 3)'),
    ('trcdw', 'timing', 4, 4, '(value + 1)'),
    ('trp', 'timing', 8, 4, '(value + 3)'),
    ('tras', 'timing', 12, 5, '(value + 6)'),
    ('trrd', 'timing', 17, 3, '(value + 2)'),
    ('twr', 'timing', 20, 4, '(value + 1)'),
    ('tr2w', 'timing', 24, 2, '(CL + value + 2)'),
    ('twl', 'mode', 16, 4, '(value / 2)'),
    ('tcl', 'mode', 20, 3, '(value + 3)'),
    ('trbs', 'strobe', 0, 3, '(CL + value + 4)'),
)
_R520 = (
    ('trcdw', 0xfe61, 0, 5, '(value + 1)'), ('trcdwa', 0xfe61, 5, 5, '(value + 1)'),
    ('trcdr', 0xfe61, 10, 5, '(value + 1)'), ('trcdra', 0xfe61, 15, 5, '(value + 1)'),
    ('trrd', 0xfe61, 20, 4, '(value + 1)'), ('trc', 0xfe61, 24, 7, '(value + 1)'),
    ('tr2w', 0xfe62, 4, 5, '(value + 1)'), ('tcl', 0xfe62, 24, 5, '(value + 2)'),
    ('trp', 0xfe63, 16, 4, '(value + 1)'), ('trfc', 0xfe63, 20, 7, 'value'),
)


class _Family(NamedTuple):
    timings: tuple  # Name, register, low bit, bits and cycles.
    key: int  # Each write to this register starts a timing set.
    tables: tuple[int, ...]
    spaces: tuple[str, ...] = ('REG',)

    def owns(self, operand: dict) -> bool:
        return operand['space'] in self.spaces


def _family(device_class: int | None) -> _Family | None:
    spaces = ('REG',)
    if device_class in (8, 9):  # R420, R423, R430, R480 and RV410
        registers = dict(timing=0x51, mode=0x56, refresh=0x5e, strobe=0x5f)
        layout = _COMMON + (('trfc', 'refresh', 11, 5, '(value + 13)'),)
    elif device_class == 13:  # RV515
        registers = dict(timing=0x2d, mode=0x31, refresh=0x2e, strobe=0x35)
        layout = _COMMON + (('trfc', 'refresh', 11, 6, '(value + 13)'),)
        spaces = ('REG', 'MC')  # Some boards reach the memory controller through the register port.
    elif device_class in (10, 11, 12, 14):  # R520, R580, RV530 and RV570
        return _Family(_R520, 0xfe61, (63,))
    else:
        return None
    timings = tuple((key, registers[role], low, bits, cycles) for key, role, low, bits, cycles in layout)
    return _Family(timings, registers['timing'], (3, 5, 18, 63), spaces)


# What the bits of a selection register hold: name, low bit and width.
_SOURCES = {
    ('MC', 0x71): (('strap', 16, 8), ('type', 24, 8)), ('MC', 0x72): (('vendor', 8, 8),),  # R4xx
    ('MC', 0x91): (('vendor', 16, 8), ('type', 24, 8)), ('REG', 0x91): (('vendor', 16, 8), ('type', 24, 8)),  # RV515
    ('REG', 0xfef1): (('vendor', 8, 8),), ('REG', 0xfef0): (('type', 24, 8),), ('MC', 0xf0): (('type', 24, 8),),
    ('REG', 0x04): (('feedback', 5, 8),),
}
_CLOCK = ('PS', 0)  # The requested memory clock, in 10 kHz.
_VENDORS = {1: 'Samsung', 2: 'Qimonda', 6: 'Hynix', 15: 'Micron'}
_R4XX_VENDORS = {0x80: 'Samsung', 0x40: 'Qimonda', 0x60: 'Hynix'}  # The ID bits are wired in another order.
_MAX_STEPS = 50_000

# ComputeMemoryEnginePLL, from its reference selection to the rounded memory clock.
_PLL_BODY = bytes.fromhex(
    '3d25010244260002e5010221050002000000'
    '43310002e5010221050002000000030200403d25010244460021050003000000434d00'
    '210500040000002705408c0a00004c2540014962003305400100000002a201402d0540'
    '010000002105408c0a00003d250102448c002705400300000027054002000000439a00'
    '27054004000000270540020000003d02004048b200')


class Literal(NamedTuple):
    """The immediate operand behind some register bits."""
    offset: int  # Within the command table.
    size: int
    shift: int  # Bit 0 of the immediate is this register bit.
    ored: bool


@dataclass
class _Path:
    offset: int
    scratch: dict[int, tuple] = field(default_factory=dict)  # WS index: 32 bits, each 0, 1, (source, bit) or None
    literals: dict[int, Literal] = field(default_factory=dict)  # WS index: its whole-register immediate
    timings: dict[str, Literal] = field(default_factory=dict)
    set_offset: int | None = None  # The key immediate in effect.
    allowed: dict[str, frozenset[int]] = field(default_factory=dict)
    clock: tuple[int, int] = (0, 0xffffff)
    flags: tuple | None = None


@dataclass
class TimingSet:
    table: int
    offset: int  # The key immediate within the table.
    timings: dict[str, Literal]
    label: str = ''


def _bits(path: _Path, operand: dict) -> tuple:
    """Return the operand's bits, lowest first."""
    space, value, low, bits = operand['space'], operand['value'], operand['low'], operand['bits']
    if space == 'IMM':
        return tuple(value >> bit & 1 for bit in range(bits))
    if space == 'WS':
        return path.scratch.get(value, (None,) * 32)[low:low + bits]
    return tuple(((space, value), bit) for bit in range(low, low + bits))


def _store(path: _Path, operand: dict, bits: tuple) -> None:
    index, low = operand['value'], operand['low']
    current = path.scratch.get(index, (None,) * 32)
    path.scratch = {**path.scratch, index: current[:low] + tuple(bits) + current[low + len(bits):]}
    path.literals = {key: item for key, item in path.literals.items() if key != index}


def _combine(name: str, left: tuple, right: tuple) -> tuple:
    absorbing, identity = (0, 1) if name == 'AND' else (1, 0)
    return tuple(absorbing if absorbing in (a, b) else b if a == identity else a if b == identity else None
                 for a, b in zip(left, right))


def _operate(path: _Path, instruction: dict) -> None:
    """Apply an instruction to the scratch registers."""
    name, operands = instruction['name'], instruction['operands']
    target = operands[0]
    width = target['bits']
    before = _bits(path, target)
    unknown = (None,) * width
    immediate = operands[-1]['value'] if operands[-1]['space'] == 'IMM' else None
    if name == 'MOVE':
        _store(path, target, _bits(path, operands[1]))
        if immediate is not None and width == 32:
            path.literals = {**path.literals, target['value']: Literal(operands[1]['encoded_offset'], 4, 0, False)}
    elif name == 'CLEAR':
        _store(path, target, (0,) * width)
    elif name in ('AND', 'OR'):
        _store(path, target, _combine(name, before, _bits(path, operands[1])))
    elif name == 'MASK':
        kept = _combine('AND', before, _bits(path, operands[1]))
        _store(path, target, _combine('OR', kept, _bits(path, operands[2])))
    elif name == 'SHIFT_RIGHT':
        _store(path, target, (before[immediate:] + (0,) * width)[:width])
    elif name == 'SHIFT_LEFT':
        _store(path, target, ((0,) * immediate + before)[:width])
    else:
        _store(path, target, unknown)
    if name in ('MUL', 'DIV', 'MUL32', 'DIV32'):
        path.scratch = {index: bits for index, bits in path.scratch.items() if index not in (0x40, 0x41)}
        path.literals = {index: item for index, item in path.literals.items() if index not in (0x40, 0x41)}


def _write_register(path: _Path, instruction: dict, family: _Family) -> None:
    """Track which immediate defines each timing field."""
    name, operands = instruction['name'], instruction['operands']
    target = operands[0]
    register, low, bits = target['value'], target['low'], target['bits']
    source = operands[-1]
    keep = 0
    if name in ('ADD', 'SUB') and source['space'] == 'IMM':
        return  # A board-specific adjustment. The earlier immediate stays the stored value.
    if name in ('AND', 'MASK') and operands[1]['space'] == 'IMM':
        keep = operands[1]['value']
    elif name == 'OR':
        keep = (1 << bits) - 1
    value = 0 if name in ('AND', 'CLEAR') else source['value'] if source['space'] == 'IMM' else None
    literal = Literal(source.get('encoded_offset', 0), source.get('encoded_size', 0), low, name == 'OR')
    if name == 'MOVE' and source['space'] == 'WS' and bits == 32:
        literal = path.literals.get(source['value'])
        value = None if literal is None else 1
    timings = dict(path.timings)
    for key, timing_register, timing_low, width, _ in family.timings:
        if timing_register != register or timing_low + width <= low or timing_low >= low + bits:
            continue
        shift = timing_low - low
        mask = (1 << width) - 1
        kept = keep >> shift & mask if shift >= 0 else 0
        if value is not None and shift >= 0 and kept == mask and not value >> shift & mask and name != 'MOVE':
            continue  # The write does not touch this field.
        if (value is None or name in ('AND', 'CLEAR') or name not in ('MOVE', 'MASK', 'OR')
                or timing_low < low or timing_low + width > low + bits or (kept and name != 'OR')):
            timings.pop(key, None)
        else:
            timings[key] = literal
    path.timings = timings
    if register == family.key and name == 'MOVE' and bits == 32:
        path.set_offset = None if value is None else literal.offset


def _limit(path: _Path, condition: str, constrain_equal: set) -> _Path | None:
    """Return the path narrowed by one branch outcome, or None when it cannot happen."""
    if path.flags is None:
        return path
    kind, bits, value = path.flags

    def holds(result: int) -> bool:
        if kind == 'TEST':
            result, compared = result & value, 0
        else:
            compared = value
        return {'EQUAL': result == compared, 'NOT_EQUAL': result != compared,
                'BELOW': result < compared, 'ABOVE_OR_EQUAL': result >= compared,
                'ABOVE': result > compared, 'BELOW_OR_EQUAL': result <= compared}[condition]

    if kind == 'COMPARE' and all(bit in (0, (_CLOCK, index)) for index, bit in enumerate(bits)) and any(bits):
        low, high = path.clock
        if condition == 'BELOW_OR_EQUAL':
            high = min(high, value)
        elif condition == 'ABOVE':
            low = max(low, value + 1)
        return replace(path, clock=(low, high)) if low <= high else None
    sources = {bit[0] for bit in bits if isinstance(bit, tuple)}
    if None in bits or len(sources) != 1:
        return path
    for name, low, width in _SOURCES.get(next(iter(sources)), ()):
        positions = [bit[1] - low if isinstance(bit, tuple) else None for bit in bits]
        if any(p is not None and not 0 <= p < width for p in positions):
            continue
        fixed = sum(bit << index for index, bit in enumerate(bits) if bit == 1)

        def operand(raw: int) -> int:
            return fixed | sum((raw >> p & 1) << index for index, p in enumerate(positions) if p is not None)

        everything = path.allowed.get(name, frozenset(range(1 << width)))
        if kind == 'COMPARE' and condition == 'EQUAL':
            constrain_equal.update((name, raw) for raw in range(1 << width) if operand(raw) == value)
        remaining = frozenset(raw for raw in everything if holds(operand(raw)))
        return replace(path, allowed={**path.allowed, name: remaining}) if remaining else None
    return path


_OPPOSITE = {'EQUAL': 'NOT_EQUAL', 'NOT_EQUAL': 'EQUAL', 'BELOW': 'ABOVE_OR_EQUAL',
             'ABOVE_OR_EQUAL': 'BELOW', 'ABOVE': 'BELOW_OR_EQUAL', 'BELOW_OR_EQUAL': 'ABOVE'}


def _finished_paths(raw: bytes, family: _Family) -> tuple[list[_Path], set]:
    """Follow every feasible path from entry to EOT."""
    listing = disassemble_table(raw)
    instructions = {item['offset']: item for item in listing['instructions']}
    if not any(item['operands'] and item['name'] == 'MOVE' and family.owns(item['operands'][0])
               and item['operands'][0]['value'] == family.key for item in instructions.values()):
        return [], set()
    pending, finished, compared, steps = [_Path(6)], [], set(), 0
    visited = set()
    while pending:
        path = pending.pop()
        while True:
            steps += 1
            if steps > _MAX_STEPS:
                raise BiosError('Memory timing command has too many paths')
            instruction = instructions.get(path.offset)
            if instruction is None:
                break
            name, operands = instruction['name'], instruction['operands']
            following = path.offset + instruction['size']
            if name == 'EOT':
                finished.append(path)
                break
            if name in ('JUMP', 'SWITCH'):
                # A loop, or an equal state from another branch, adds nothing.
                state = (path.offset, path.set_offset, path.clock, path.flags, frozenset(path.allowed.items()),
                         frozenset(path.timings.items()), frozenset(path.scratch.items()),
                         frozenset(path.literals.items()))
                if state in visited:
                    break
                visited.add(state)
            if name == 'JUMP':
                condition, target = instruction['condition'], instruction['target']
                if condition == 'ALWAYS':
                    path.offset = target
                    continue
                for outcome, offset in ((condition, target), (_OPPOSITE[condition], following)):
                    branch = _limit(path, outcome, compared)
                    if branch is not None:
                        pending.append(replace(branch, offset=offset))
                break
            if name == 'SWITCH':
                bits = _bits(path, operands[0])
                for case in instruction['cases']:
                    branch = _limit(replace(path, flags=('COMPARE', bits, case['value'])), 'EQUAL', compared)
                    if branch is not None:
                        pending.append(replace(branch, offset=case['target']))
                    if path is not None:
                        path = _limit(replace(path, flags=('COMPARE', bits, case['value'])), 'NOT_EQUAL', compared)
                if path is None:
                    break
                path = replace(path, offset=following)
                continue
            path = replace(path, offset=following)
            if name in ('COMPARE', 'TEST'):
                left, right = operands
                path.flags = (name, _bits(path, left), right['value']) if right['space'] == 'IMM' else None
            elif name == 'CALL_TABLE':
                # Indexes from 0x40 are shared with the called table.
                path.scratch = {index: bits for index, bits in path.scratch.items() if index < 0x40}
                path.literals = {index: item for index, item in path.literals.items() if index < 0x40}
                path.flags = None
            elif operands and operands[0]['space'] == 'WS':
                _operate(path, instruction)
            elif operands and family.owns(operands[0]):
                _write_register(path, instruction, family)
    return finished, compared


def _strap_text(values: set[int]) -> str:
    """Describe allowed 4-bit strap values, with x for a bit that does not matter."""
    if len(values) == 16:
        return ''
    same = [{value >> bit & 1 for value in values} for bit in (3, 2, 1, 0)]
    if len(values) == 1 << sum(len(bits) == 2 for bits in same):
        return 'strap ' + ''.join('x' if len(bits) == 2 else str(*bits) for bits in same)
    return 'strap ' + '/'.join(f'{value:04b}' for value in sorted(values)) if len(values) <= 4 else 'other straps'


def _r5xx_vendor(matched: set[int], compared: set[int], device_class: int) -> str:
    """Name the vendor IDs that select a set. compared holds every ID the table tests."""
    if device_class == 13:  # RV515 masks the high nibble.
        matched, compared = {value & 15 for value in matched}, {value & 15 for value in compared}
    if not matched:
        return 'Other vendor'
    # One nibble holds the ID as the JEDEC code. The other holds it with its bits in another order.
    shift = 4 if {value >> 4 for value in compared if not value & 15} >= {1, 2, 6} else 0
    plain = {value >> shift for value in matched if value & 15 << shift == value} & set(_VENDORS)
    if plain:
        return '/'.join(_VENDORS[value] for value in sorted(plain))
    # Hynix is 6. Both orders seen map 1, 2 and 6 to 4, 8 and 9 (R520) or to 2, 4 and 5 (RV530).
    vendor = 'Hynix' if matched <= {0x90, 0x05} else 'Vendor'
    return f"{vendor} (ID {'/'.join(f'{value:#x}' for value in sorted(matched))})"


def _label(paths: list[_Path], compared: set, device_class: int, pll_known: bool) -> str:
    """Describe the conditions that select a timing set."""
    allowed = {name: set().union(*(path.allowed.get(name, range(256)) for path in paths))
               for name in {name for path in paths for name in path.allowed}}
    parts = []
    types = allowed.get('type', set(range(256)))
    kinds = {'GDDR3' if value >> 4 == 3 else 'DDR2' if value >> 4 == 2 else 'DDR' for value in types if value < 0x40}
    if len(kinds) == 1:
        parts += kinds
        if device_class == 13 and kinds != {'DDR'}:
            parts.append(_strap_text({value & 15 for value in types if value < 0x40}))
        elif device_class == 13:
            parts.append(_strap_text({value & 15 for value in types if value < 0x20}))
    if 'vendor' in allowed:
        matched = {value for value in allowed['vendor'] if ('vendor', value) in compared}
        if device_class in (8, 9):
            vendor = {value & 0xf0 for value in matched}
            name = _R4XX_VENDORS.get(*vendor, f'vendor {min(vendor):#x}') if len(vendor) == 1 else 'Other vendor'
            revisions = {value & 15 for value in matched}
            if len(vendor) == 1 and len(revisions) == 1:
                name += f' revision {min(revisions)}'
            elif len(vendor) == 1 and len(revisions) == 15:
                name += ' other revisions'
        else:
            name = _r5xx_vendor(matched, {raw for source, raw in compared if source == 'vendor'}, device_class)
        parts.append(name)
    if 'strap' in allowed:
        straps = sorted(allowed['strap'])
        if len(straps) < 256:
            parts.append('strap ' + '/'.join(map(str, straps)) if len(straps) <= 4 else 'other straps')
    unit = 'MHz'
    if 'feedback' in allowed:
        low, high, top = min(allowed['feedback']), max(allowed['feedback']), 255
        if pll_known:
            # The feedback divider is odd, and the 27 MHz reference is multiplied by (feedback + 1) / 6.
            low, high, top = ((value + value % 2) * 4.5 for value in (low - 1, high, top))
        else:
            low, unit = low - 1, 'PLL feedback'
    else:
        low, high = min(path.clock[0] for path in paths), max(path.clock[1] for path in paths)
        low, high, top = (low - 1) / 100, high / 100, 0xffffff / 100
    if high < top:
        parts.append(f'≤ {high:.0f} {unit}')
    elif low > 0:
        parts.append(f'> {low:.0f} {unit}')
    return ', '.join(part for part in parts if part)


def timing_sets(image: Image, device_class: int | None) -> list[TimingSet]:
    """Return the timing sets of every supported command table, in ROM order."""
    family = _family(device_class)
    if family is None:
        return []
    tables = {table['index']: table for table in image.tables if table['kind'] == 'command'}
    pll = tables.get(60)
    pll_known = pll is not None and _PLL_BODY in image.span(pll['offset'], pll['size'])
    result = []
    for index in family.tables:
        if index not in tables:
            continue
        table = tables[index]
        try:
            finished, compared = _finished_paths(image.span(table['offset'], table['size']), family)
        except BiosError:
            continue
        groups: dict[int, list[_Path]] = {}
        for path in finished:
            if path.set_offset is not None:
                groups.setdefault(path.set_offset, []).append(path)
        for offset, paths in sorted(groups.items()):
            # Keep only the values that every path to this set agrees on.
            timings = dict(set(paths[0].timings.items()).intersection(*(path.timings.items() for path in paths)))
            label = _label(paths, compared, device_class, pll_known)
            result.append(TimingSet(index, offset, timings, label))
    several = len({item.table for item in result}) > 1
    for item in result:
        if several and item.table == 5:
            item.label = 'Initial' + (', ' + item.label if item.label else '')
        item.label = item.label or _TABLE_NAMES[item.table]
    return result


def add_fields(data: bytes, image: Image, device_class: int | None, fields: list[dict],
               add: Callable[..., dict]) -> None:
    """Add one field per immediate and timing. timing_sets names every set that uses the field."""
    family = _family(device_class)
    starts = {table['index']: table['offset'] for table in image.tables if table['kind'] == 'command'}
    # RaBiT names four X1800 sets by profile number. Those sets keep that name.
    profiles = {field['offset']: field['path'].removesuffix('.timings.trcdw') for field in fields
                if field['path'].startswith('memory.profiles.') and field['path'].endswith('.trcdw')}
    known = {field['path'] for field in fields}
    shared: dict[tuple, dict] = {}
    for item in timing_sets(image, device_class):
        start = starts[item.table]
        prefix = profiles.get(start + item.offset, f'memory.sets.{item.table}_{item.offset}')
        for key, register, low, bits, cycles in family.timings:
            literal = item.timings.get(key)
            path = f'{prefix}.timings.{key}'
            if literal is None or path in known:
                continue
            existing = shared.get((item.table, literal, key))
            if existing is not None:
                existing['timing_sets'][prefix] = item.label
                continue
            description = f'time_seconds = {cycles} / MCLK_Hz. Conversion unverified.'
            if 'CL' in cycles:
                description += ' CL is CAS latency in cycles.'
            if key == 'tcl':
                description += ' The CAS latency in the memory mode register is separate and does not change.'
            if literal.ored:
                description += ' The BIOS combines this value with bits already in the register.'
            offset = start + literal.offset
            entry = add(path, f'Memory timings, {item.label}', timing_name(key),
                        offset, literal.size, low=low - literal.shift, bits=bits,
                        unit='register encoding', description=description)
            entry['timing_sets'] = {prefix: item.label}
            if key == 'trbs' and literal.size == 4:
                word = int.from_bytes(data[offset:offset + 4], 'little')
                if word & 7 == word >> 16 & 7:
                    entry['aliases'] = [dict(offset=offset, size=4, low=16, bits=3)]
            shared[item.table, literal, key] = entry
