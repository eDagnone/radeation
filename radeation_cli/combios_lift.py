"""Turn the x86 code of a COMBIOS image into C-like statements, and account for every byte of the image.

Statements keep the machine's registers. Known register addresses, helper routines, ports and BIOS data get names.
Nothing is optimized away: each instruction gives at least one statement.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
import re

from . import x86
from .combios import Script
from .combios_native import IO, Native, get
from .x86 import Code, Memory

UNSIGNED = {'b': '<', 'ae': '>=', 'e': '==', 'ne': '!=', 'be': '<=', 'a': '>'}
SIGNED = {'l': '<', 'ge': '>=', 'le': '<=', 'g': '>'}
FLAGS = {'o': 'overflow', 'no': '!overflow', 'b': 'carry', 'ae': '!carry', 'e': 'zero', 'ne': '!zero',
         'be': 'carry || zero', 'a': '!carry && !zero', 's': 'negative', 'ns': '!negative', 'p': 'parity',
         'np': '!parity', 'l': 'negative != overflow', 'ge': 'negative == overflow',
         'le': 'zero || negative != overflow', 'g': '!zero && negative == overflow'}
CONDITIONAL = frozenset('j' + kind for kind in x86.CONDITIONS)
ASSIGN = {'add': '+=', 'sub': '-=', 'and': '&=', 'or': '|=', 'xor': '^=', 'shl': '<<=', 'shr': '>>='}
TYPES = {1: 'u8', 2: 'u16', 4: 'u32', 8: 'u64'}
PORTS = {
    0x40: 'PIT_0', 0x42: 'PIT_2', 0x43: 'PIT_CONTROL', 0x60: 'KEYBOARD_DATA', 0x61: 'SYSTEM_CONTROL_B',
    0x80: 'POST_CODE', 0x3b4: 'CRTC_INDEX_MONO', 0x3b5: 'CRTC_DATA_MONO', 0x3ba: 'INPUT_STATUS_1_MONO',
    0x3c0: 'ATTRIBUTE_INDEX', 0x3c1: 'ATTRIBUTE_DATA', 0x3c2: 'MISC_OUTPUT_WRITE', 0x3c3: 'VGA_ENABLE',
    0x3c4: 'SEQUENCER_INDEX', 0x3c5: 'SEQUENCER_DATA', 0x3c6: 'DAC_MASK', 0x3c7: 'DAC_READ_INDEX',
    0x3c8: 'DAC_WRITE_INDEX', 0x3c9: 'DAC_DATA', 0x3cc: 'MISC_OUTPUT_READ', 0x3ce: 'GRAPHICS_INDEX',
    0x3cf: 'GRAPHICS_DATA', 0x3d4: 'CRTC_INDEX', 0x3d5: 'CRTC_DATA', 0x3da: 'INPUT_STATUS_1',
    0xcf8: 'PCI_CONFIG_ADDRESS', 0xcfc: 'PCI_CONFIG_DATA',
}
# BIOS data area addresses with segment 0.
BIOS_DATA = {
    0x410: 'equipment', 0x449: 'video_mode', 0x44a: 'columns', 0x44c: 'page_size', 0x44e: 'page_start',
    0x450: 'cursor_positions', 0x460: 'cursor_shape', 0x462: 'active_page', 0x463: 'crtc_port', 0x465: 'mode_control',
    0x466: 'palette', 0x46c: 'timer_ticks', 0x472: 'warm_boot_flag', 0x484: 'rows', 0x485: 'character_height',
    0x487: 'video_control', 0x488: 'video_switches', 0x489: 'video_flags', 0x48a: 'display_combination',
    0x4a8: 'video_save_table',
}
# INT 10h functions by AH, VBE functions by AL.
VGA_FUNCTIONS = (
    'set_mode', 'set_cursor_shape', 'set_cursor_position', 'get_cursor_position', 'read_light_pen', 'set_active_page',
    'scroll_up', 'scroll_down', 'read_character', 'write_character_attribute', 'write_character', 'set_cga_palette',
    'write_pixel', 'read_pixel', 'teletype_output', 'get_video_mode', 'palette_control', 'font_control',
    'alternate_select', 'write_string', 'function_14', 'function_15', 'function_16', 'function_17', 'function_18',
    'function_19', 'display_combination', 'get_state_information', 'save_restore_state')
VBE_FUNCTIONS = (
    'get_controller_information', 'get_mode_information', 'set_mode', 'get_mode', 'save_restore_state',
    'display_window', 'scan_line_length', 'display_start', 'dac_format', 'palette_data', 'protected_mode_interface')
VBE_EXTENSIONS = {0x10: 'power_management', 0x11: 'flat_panel', 0x14: 'oem_extensions', 0x15: 'ddc'}
VGA_PARAMETERS = bytes.fromhex('28180800080903000263')
KINDS = {
    'code': 'x86 code', 'script': 'scripts', 'table': 'tables', 'jump_table': 'jump tables', 'font': 'fonts',
    'vga_parameters': 'VGA mode parameters', 'palette': 'palettes', 'timing': 'EDID timings',
    'mode_list': 'VBE mode lists', 'vbe_interface': 'VBE protected mode interface', 'text': 'text', 'padding': 'padding',
    'unused_code': 'x86 code that nothing in the image calls', 'data': 'data that code reads, layout unknown',
    'unknown': 'unknown',
}


def routine_names(native: Native) -> dict[int, str]:
    """Name routines by what they do, or by their address."""
    names, used = {}, defaultdict(int)
    for start, helper in native.helpers.items():
        used[helper.name] += 1
    for start in native.routines:
        helper = native.helpers.get(start)
        names[start] = (f'{helper.name}_{start:04x}' if used[helper.name] > 1 else helper.name) if helper \
            else f'sub_{start:04x}'
    names[3] = 'startup'
    entry = native.word(native.word(0x48) + 8)
    names[entry] = 'int10'

    def table(at: int) -> list[int]:
        return [native.word(at + 2 * index) for index in range(native.jump_tables.get(at, 0))]

    def first_table(start: int) -> int | None:
        """Return the jump table that a dispatcher uses, if its code reaches one without a call."""
        for at in sorted(native.body(start)):
            code = native.code[at]
            if code.name == 'jmp' and code.operands and isinstance(code.operands[0], Memory) \
                    and code.operands[0].offset & 0xffff in native.jump_tables:
                return code.operands[0].offset & 0xffff
        return None

    def name(entries: Iterable[tuple[int, str]]) -> None:
        for target, label in entries:
            if names.get(target, 'sub_').startswith('sub_'):
                names[target] = label

    dispatchers = {}
    at = entry
    for _ in range(12):  # `cmp ah, n; je handler` pairs, then the jump table of the VGA functions.
        code = native.code.get(at)
        if code is None:
            break
        following = native.code.get(code.end)
        if code.name == 'cmp' and code.operands[0] == 'ah' and following and following.name in ('je', 'jne'):
            dispatchers[code.operands[1]] = following.target if following.name == 'je' else following.end
        at = code.end
    others = {first_table(target) for target in dispatchers.values()} - {None}
    for ah, label, functions in ((0x4f, 'vbe', dict(enumerate(VBE_FUNCTIONS)) | VBE_EXTENSIONS), (0xa0, 'ati', {})):
        if ah in dispatchers:
            name([(dispatchers[ah], label)])
            if found := first_table(dispatchers[ah]):
                name((target, f'{label}_{functions.get(index, f"function_{index:02x}")}')
                     for index, target in enumerate(table(found)))
    main = next((code.operands[0].offset & 0xffff for at in sorted(native.body(entry)) if at >= entry
                 and (code := native.code[at]).name == 'jmp' and code.operands
                 and isinstance(code.operands[0], Memory) and code.operands[0].offset & 0xffff in native.jump_tables
                 and code.operands[0].offset & 0xffff not in others), None)
    if main:
        name((target, 'int10_' + VGA_FUNCTIONS[index]) for index, target in enumerate(table(main))
             if index < len(VGA_FUNCTIONS))
    return names


def _operand(value: str | int | Memory) -> str:
    if isinstance(value, int):
        return str(value) if -10 < value < 10 else f'{value:#x}'
    if isinstance(value, str):
        return value
    if not value.base:
        if value.segment in ('ds', 'es') and value.offset in BIOS_DATA:
            return f'{TYPES[value.size]} {value.segment}:bios_data.{BIOS_DATA[value.offset]}'
        return f'{TYPES.get(value.size, "mem")} {value.segment}:[{value.offset & 0xffff:#x}]'
    sign = '-' if value.offset < 0 else '+'
    return (f'{TYPES.get(value.size, "mem")} {value.segment}:[{value.base}'
            + (f'{sign}{abs(value.offset):#x}' if value.offset else '') + ']')


class Lifter:
    def __init__(self, native: Native, scripts: Iterable[Script] = ()) -> None:
        from .combios_decompile import chip_family
        self.native = native
        self.family = chip_family(native.word(native.word(0x18) + 6))
        self.names = routine_names(native)
        self.scripts = {(script.kind, script.offset): script.name for script in scripts}
        self.calls = {}
        for call in native.script_calls:
            self.calls.setdefault(call.offset, []).append(call)
        self.callers = defaultdict(list)
        self.labels = set()
        for at, code in native.code.items():
            if code.target is not None:
                if code.name == 'call':
                    self.callers[code.target].append(at)
                else:
                    self.labels.add(code.target)
        for table, count in native.jump_tables.items():
            self.labels.update(native.word(table + 2 * index) for index in range(count))

    def where(self, target: int) -> str:
        return self.names[target] if target in self.native.routines and target not in self.labels else f'L_{target:04x}'

    def port(self, port: str | int, at: int, width: int) -> str:
        """Name a port. DX points to the I/O registers of the card after a call to `io_base`."""
        from .combios_decompile import register_name
        size = f'{TYPES[width]} '
        if isinstance(port, int):
            return size + f'port[{PORTS.get(port, f"{port:#x}")}]'
        state = self.native.known.get(at, {})
        low = state.get('dl')
        if state.get('dh') == IO:
            if isinstance(low, int):
                return size + register_name('io', low & 0xfc, self.family) + (f'.byte{low & 3}' if low & 3 else '')
            return size + 'io[dl]'
        value = get(state, 'dx')
        return size + (f'port[{PORTS.get(value, f"{value:#x}")}]' if value is not None else 'port[dx]')

    def call(self, code: Code) -> str:
        from .combios_decompile import register_name
        name = self.names.get(code.target, f'sub_{code.target:04x}')
        state = self.native.known.get(code.offset, {})
        if code.offset in self.calls:
            call = self.calls[code.offset][0]
            script = self.scripts.get((call.kind, call.script)) or 'calculated address'
            return f'run_{call.kind}_script({script});'
        helper = self.native.helpers.get(code.target)
        if not helper:
            return f'{name}();'
        arguments = []
        for argument in filter(None, helper.arguments.split(', ')):
            register, _, shift = argument.partition(' + ')
            value = get(state, register)
            if value is None:
                arguments.append(argument)
            elif helper.name.startswith('mmio') and register == 'bx':
                value += int(shift or 0)
                arguments.append(register_name('mmio', value & ~3, self.family) + (f'.byte{value & 3}' if value & 3 else ''))
            elif helper.name.startswith('pll') and argument == helper.arguments.split(', ')[0]:
                index, low = self.native.pll_byte(value)
                partial = helper.name.endswith(('8', '16'))
                arguments.append(register_name('pll', index if partial else value & 0x3f)
                                 + (f'.byte{low // 8}' if partial and low else ''))
            else:
                arguments.append(f'{value:#x}')
        return (f'{helper.result} = ' if helper.result else '') + f'{name}({", ".join(arguments)});'

    def condition(self, code: Code, previous: Code | None) -> str:
        """Express a branch by the comparison just before it, or by the processor's flags."""
        kind = code.name[1:]
        if previous is not None:
            name, operands = previous.name, previous.operands
            if name == 'cmp':
                left, right = map(_operand, operands)
                if kind in UNSIGNED:
                    return f'{left} {UNSIGNED[kind]} {right}'
                if kind in SIGNED:
                    return f'signed({left}) {SIGNED[kind]} signed({right})'
            elif name in ('test', 'or', 'and') and kind in ('e', 'ne', 's', 'ns'):
                left, right = map(_operand, operands)
                value = left if name != 'test' or left == right else f'({left} & {right})'
                return (f'{value} {UNSIGNED[kind]} 0' if kind in UNSIGNED else
                        f'signed({value}) {"<" if kind == "s" else ">="} 0')
            elif name in ('dec', 'inc', 'sub', 'add', 'xor', 'neg') and kind in ('e', 'ne'):
                return f'{_operand(operands[0])} {UNSIGNED[kind]} 0'
        return FLAGS[kind]

    def statement(self, code: Code, previous: Code | None, following: Code | None) -> str:
        name = code.name
        values = [_operand(value) for value in code.operands]
        if name in ('cmp', 'test') or name in ('or', 'and') and values[0] == values[1]:
            if following is not None and following.name in CONDITIONAL and following.offset not in self.labels \
                    and self.condition(following, code) != FLAGS.get(following.name[1:]):
                return ''  # The branch shows the comparison.
            return f'compare({values[0]}, {values[1]});' if name == 'cmp' else f'test({values[0]}, {values[1]});'
        if name in ('mov', 'movzx'):
            return f'{values[0]} = {values[1]};'
        if name == 'movsx':
            return f'{values[0]} = signed({values[1]});'
        if name in ('xor', 'sub') and values[0] == values[1]:
            return f'{values[0]} = 0;'
        if name in ASSIGN and len(values) == 2:
            return f'{values[0]} {ASSIGN[name]} {values[1]};'
        if name == 'sar':
            return f'{values[0]} = signed({values[0]}) >> {values[1]};'
        if name in ('inc', 'dec'):
            return f'{values[0]}{"++" if name == "inc" else "--"};'
        if name in ('neg', 'not'):
            return f'{values[0]} = {"-" if name == "neg" else "~"}{values[0]};'
        if name == 'xchg':
            return f'swap({values[0]}, {values[1]});'
        if name == 'lea':
            return f'{values[0]} = {values[1].partition("[")[2].rstrip("]")};'
        if name == 'pop':
            return f'{values[0]} = pop();'
        if name == 'in':
            return f'{values[0]} = {self.port(code.operands[1], code.offset, code.width)};'
        if name == 'out':
            return f'{self.port(code.operands[0], code.offset, code.width)} = {values[1]};'
        if name == 'call' and code.target is not None:
            return self.call(code)
        if name in ('ret', 'retf', 'iret'):
            return {'ret': 'return', 'retf': 'return_far', 'iret': 'return_from_interrupt'}[name] \
                + (f'({values[0]})' if values else '') + ';'
        if name == 'jmp':
            return f'goto {self.where(code.target)};' if code.target is not None else f'goto *{values[0]};'
        if name == 'call':
            return f'(*{values[0]})();'
        if name == 'int':
            ax = get(self.native.known.get(code.offset, {}), 'ax')
            ah = get(self.native.known.get(code.offset, {}), 'ah')
            return f'interrupt({values[0]}' + (f', ax = {ax:#06x}' if ax is not None else
                                               f', ah = {ah:#04x}' if ah is not None else '') + ');'
        if name in ('loop', 'loope', 'loopne', 'jcxz'):
            extra = {'loope': ' && zero', 'loopne': ' && !zero'}.get(name, '')
            return f'if ({"cx == 0" if name == "jcxz" else "--cx != 0" + extra}) goto {self.where(code.target)};'
        if name in x86.JUMPS:
            if code.offset in self.labels:
                previous = None
            return f'if ({self.condition(code, previous)}) goto {self.where(code.target)};'
        return f'{code.repeat + "_" if code.repeat else ""}{name}({", ".join(values)});'

    def routines(self) -> list[dict]:
        """Return the code in address order. A routine ends where the next one starts."""
        result, previous, before, labels = [], None, None, self.labels
        order = sorted(self.native.code.items())
        for index, (at, code) in enumerate(order):
            if previous is not None and at < previous.end:
                previous = None  # Two ways to read the same bytes.
            straight = previous is not None and previous.end == at
            if not straight or at in labels or before is None or previous.name not in CONDITIONAL:
                before = previous if straight else None  # A branch leaves the flags for the next one.
            if not result or at in self.native.routines or not straight and at not in labels:
                entry = self.native.routines.get(at)
                result.append(dict(offset=at, name=self.names.get(at, f'code_{at:04x}'),
                                   source=entry.source if entry else 'branch', callers=self.callers.get(at, []),
                                   statements=[]))
            following = order[index + 1][1] if index + 1 < len(order) and order[index + 1][0] == code.end else None
            result[-1]['statements'].append(dict(
                offset=at, size=code.size, raw=self.native.data[at:code.end].hex(),
                assembly=x86.assembly(code), label=at in labels,
                text=self.statement(code, before, following)))
            result[-1]['end'] = code.end
            previous = code
        return result


def format_native(routines: Sequence[dict]) -> list[str]:
    lines = []
    for routine in routines:
        callers = [f'{at:#06x}' for at in routine['callers']]
        origin = (f'called from {", ".join(callers[:4])}' + (f' and {len(callers) - 4} more' if len(callers) > 4 else '')
                  if callers else routine['source'])
        lines.append(f'\nvoid {routine["name"]}() {{  /* ROM {routine["offset"]:#06x} to {routine["end"]:#06x}, {origin} */')
        for item in routine['statements']:
            if item['label']:
                lines.append(f'L_{item["offset"]:04x}:')
            if item['text']:
                lines.append(f'  /* {item["offset"]:04x} */ {item["text"]}')
        lines.append('}')
    return lines


def _shape(code: Code) -> tuple:
    """Return the form of an instruction without its numbers."""
    return code.name, code.width, tuple(
        '#' if isinstance(value, int) else (value.segment, value.base) if isinstance(value, Memory) else value
        for value in code.operands)


def _unused_code(native: Native, shapes: set[tuple], start: int, end: int, unused: set[int] = frozenset()) -> int:
    """Return the end of the code at an address that nothing calls, or the address itself if it is not code.

    Such code decodes up to an unconditional jump or return, and all of its branches lead to instructions. Data can
    look like a few instructions, so the code must also use a known routine, have at least eight instructions, or fill
    the whole space between two known routines. The known code must use nearly all of its forms of instructions, or
    more than half of them if the code calls several known routines. `unused` holds instructions of earlier blocks.
    """
    at, best, found, targets, calls, strange = start, start, set(), set(), 0, 0
    while at < end:
        code = x86.decode(native.data, at)
        if code is None or code.end > end or native.data[at:at + 2] in (b'\0\0', b'\xff\xff'):
            break
        found.add(at)
        strange += _shape(code) not in shapes
        if strange * 10 > max(len(found), 10) and (calls < 2 or strange * 2 > len(found)):
            break
        if code.target is not None:
            targets.add(code.target)
            calls += code.target in native.code
        at = code.end
        whole = at == end and any(
            before in native.code and native.code[before].end == start for before in range(start - 8, start))
        if (not code.falls_through or at in native.code) and (calls or len(found) >= 8 or whole and len(found) > 1) \
                and all(target in found or target in native.code or target in unused for target in targets):
            best = at
    return best


def _fonts(data: bytes) -> Iterator[tuple[int, int, str]]:
    """Find the VGA fonts, and the lists of glyphs that replace some of them in modes with 9-pixel characters."""
    def word(at: int) -> int:
        return int.from_bytes(data[at:at + 2], 'little')

    if match := re.search(rb'\xb9\x0e\0\xeb.\xbd(..)\xb9\x08\0\xeb.\xbd(..)\xb9\x10\0\xeb', data, re.DOTALL):
        for group, height in ((1, 8), (2, 16)):
            start = word(match.start(group))
            yield start, start + 256 * height, f'8x{height}'
    if match := re.search(rb'\xbe(..)\x80\xfb\x10\x74.\xbe(..)\x80\xfb\x0e\x74', data, re.DOTALL):
        for group, height in ((1, 16), (2, 14)):
            start = at = word(match.start(group))
            while word(at):
                at += 1 + height
            yield start, at + 4, f'9x{height}'  # A word follows the end: the height or the address of the next font.


def coverage(native: Native, scripts: Iterable[Script], tables: Iterable[dict]) -> list[dict]:
    """Divide the image into regions, each with what is known about it."""
    data, size = native.data, len(native.data)
    kinds: list[tuple[str, str] | None] = [None] * size

    def mark(start: int, end: int, kind: str, name: str = '') -> None:
        for at in range(max(start, 0), min(end, size)):
            if kinds[at] is None:
                kinds[at] = kind, name

    for at, code in native.code.items():
        mark(at, code.end, 'code')
    for script in scripts:
        mark(script.offset, script.end, 'script', script.name)
    for table in tables:
        for field in table['fields']:
            mark(field['offset'], field['offset'] + field['size'], 'table', table['name'])
    for table, count in native.jump_tables.items():
        mark(table, table + 2 * count, 'jump_table')
    if native.semantics['ram_trailer']:
        for script in scripts:
            if script.kind == 'ram':
                mark(script.end, script.end + 1, 'script', script.name)
    for start, end, name in _fonts(data):
        mark(start, end, 'font', name)

    if match := re.search(rb'\xbf(..)\xb9(..)\xb8\x4f\0\xc3', data, re.DOTALL):
        start, length = (int.from_bytes(match[group], 'little') for group in (1, 2))
        mark(start, start + length, 'vbe_interface')
    references, unused = native.references, set()
    shapes = {_shape(code) for code in native.code.values()}

    def gaps() -> list[tuple[int, int]]:
        found, at = [], 0
        while at < size:
            start = at
            while at < size and kinds[at] is None:
                at += 1
            if at > start:
                found.append((start, at))
            at += 1
        return found

    for start, end in gaps():
        at = data.find(VGA_PARAMETERS, start, end)
        if at >= 0:
            mark(at, at + (end - at) // 64 * 64, 'vga_parameters')
    for start, end in gaps():
        at = start
        while at < end:
            limit = min((other for other in references if at < other < end), default=end)
            block = data[at:limit]
            if limit - at >= 18 and _is_timing(block):
                mark(at, at + len(block) // 18 * 18, 'timing')
            elif at in references and len(block) >= 192 and max(block) < 64 and len(set(block)) > 8:
                mark(at, limit, 'palette')
            at = limit
        # Mode numbers of VBE start at 100h. The BIOS also reports mode 6Ah.
        for match in re.finditer(rb'(?:[\0-\xff]\x01|\x6a\0){12,}(?:\xff\xff)?', data[start:end], re.DOTALL):
            mark(start + match.start(), start + match.end(), 'mode_list')
    for start, end in gaps():
        for match in re.finditer(rb'\0{32,}|\xff{32,}', data[start:end]):
            mark(start + match.start(), start + match.end(), 'padding')
    for start, end in gaps():
        at = start
        while at < end:
            block = data[at:end]
            following = min((other for other in references if at < other < end), default=end)
            if set(block) <= {0, 0x90, 0xff} and (at not in references or len(block) > 16):
                mark(at, end, 'padding')
                break
            if at not in references and block[0] in (0, 0x90, 0xff):  # Alignment.
                skip = len(block) - len(block.lstrip(block[:1]))
                if skip > 16 or at == start and _unused_code(native, shapes, at + skip, end) > at + skip:
                    mark(at, at + skip, 'padding')
                    at += skip
                    continue
            if at in references and at != start:
                mark(at, following, 'data')
                at = following
                continue
            if (after := _unused_code(native, shapes, at, end, unused)) > at:
                mark(at, after, 'unused_code')
                while at < after:
                    unused.add(at)
                    at = x86.decode(data, at).end
                at = after
                continue
            text = re.match(rb'[ -~\r\n]{6,}\0?', block)
            if text and re.search(rb'[A-Za-z]{3}', text[0]):
                mark(at, at + len(text[0]), 'text')
                at += len(text[0])
                continue
            if at in references or at and kinds[at - 1] == ('data', ''):  # The same block goes on.
                mark(at, following, 'data')
                at = following
                continue
            stop = at + 1
            while stop < following and _unused_code(native, shapes, stop, end) == stop:
                stop += 1
            mark(at, stop, 'unknown')
            at = stop
    regions, start = [], 0
    for at in range(1, size + 1):
        if at == size or kinds[at] != kinds[start]:
            kind, name = kinds[start]
            region = dict(offset=start, end=at, kind=kind, name=name)
            if kind == 'data':
                region['used_at'] = sorted({user for other in range(start, at) for user in references.get(other, ())})[:8]
            regions.append(region)
            start = at
    return regions


def _is_timing(block: bytes) -> bool:
    """Check for EDID detailed timings: a pixel clock, sizes, and flags with bits 3 and 4 set."""
    return all(500 <= int.from_bytes(block[at:at + 2], 'little') < 30000 and block[at + 17] & 0x18 == 0x18
               and (block[at + 2] or block[at + 4] >> 4) and (block[at + 5] or block[at + 7] >> 4) for at in range(0, len(block) - 17, 18))


def format_coverage(regions: Sequence[dict]) -> list[str]:
    totals = defaultdict(int)
    for region in regions:
        totals[region['kind']] += region['end'] - region['offset']
    size = sum(totals.values())
    lines = [f'\nCoverage of {size} bytes:']
    lines.extend(f'  {totals[kind]:6}  {totals[kind] * 100 / size:5.1f}%  {label}'
                 for kind, label in KINDS.items() if totals[kind])
    return lines
