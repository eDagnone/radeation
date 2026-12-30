"""COMBIOS initialization stream decoder; all offsets are ROM file offsets."""
from __future__ import annotations

from collections.abc import Callable, Sequence
import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING

from ..binary import BiosError
from ..gcn import pci_images

if TYPE_CHECKING:
    from .emulator import Report

# Header directory documented by Linux combios_get_table_offset.
DIRECTORY = {
    'asic_init_1': 0x0c, 'bios_support': 0x14, 'dac': 0x2a,
    'color_depth': 0x2c, 'crtc': 0x2e, 'pll_info': 0x30, 'tv': 0x32,
    'dfp': 0x34, 'hw_config': 0x36, 'multimedia': 0x38, 'tv_patch': 0x3e,
    'lcd': 0x40, 'mobile': 0x42, 'pll_init': 0x46, 'mem_config': 0x48,
    'save_mask': 0x4a, 'edid': 0x4c, 'asic_init_2': 0x4e, 'connector': 0x50,
    'dyn_clk_1': 0x52, 'reserved_mem': 0x54, 'ext_tmds': 0x58,
    'mem_clk': 0x5a, 'ext_dac': 0x5c, 'misc': 0x5e, 'crt': 0x60,
    'integrated': 0x62, 'component_video': 0x64, 'fan': 0x66,
    'overdrive': 0x68, 'oem': 0x6a, 'dyn_clk_2': 0x6c,
    'power_connector': 0x6e, 'i2c': 0x70,
}
MMIO_INTERPRETER = bytes.fromhex('6633c02e8b070bc07503e9')
# The start of the MMIO interpreter, and its delay command up to the size it adds to the script pointer.
MMIO_LOOP = bytes.fromhex('6633c02e8b070bc0')
MMIO_DELAY = re.compile(rb'\x53\x2e\x8b\x5f\x02\xe8..\x5b\x83\xc3([\x04\x06])', re.DOTALL)
# Scripts hold data, so operands inside the area of the native code are not editable.
NATIVE_CODE = dict(offset=0x1000, size=0xb000)
SCRIPT_KINDS = {
    'asic_init_1': 'mmio', 'pll_init': 'pll', 'asic_init_2': 'mmio',
    'asic_init_4': 'mmio', 'ram_reset': 'ram', 'asic_init_3': 'mmio',
    'dyn_clk_1': 'pll',
}


def _locate(data: bytes | bytearray, profile: dict, entries: dict[str, int]) -> list[dict] | None:
    """Follow the calls of the interpreters. Return the ROM range of each routine if all of them match."""
    def word(at: int) -> int:
        return int.from_bytes(data[at:at + 2], 'little')

    routines = profile['routines']
    starts, variables = {}, set()
    todo = [(entry['routine'], entries[name] - entry['offset']) for name, entry in profile['entries'].items()]
    while todo:
        index, start = todo.pop()
        if index in starts:
            if starts[index] != start:
                return None
            continue
        starts[index] = start
        routine = routines[index]
        if not 0x50 <= start <= len(data) - routine['size']:
            return None
        variables.update((item['name'], word(start + item['at'])) for item in routine['variables'])
        for call in routine['calls']:
            end = start + call['at'] + call['size']
            distance = int.from_bytes(data[end - call['size']:end], 'little', signed=True)
            todo.append((call['routine'], (end + distance & 0xffff) - call['offset']))
    if len(starts) != len(routines):
        return None
    found = dict(variables)
    # The code compares PCI IDs with the PCI data structure and keeps the card's location and I/O base before it.
    if (len(found) != len(variables) or found['device'] != word(0x18) + 4
            or found['io_base'] != found['location'] + 4 or not 0x50 <= found['location'] <= word(0x18) - 6):
        return None
    code = bytearray()
    for index, routine in enumerate(routines):
        part = bytearray(data[starts[index]:starts[index] + routine['size']])
        for item in (*(call for call in routine['calls'] if call['size'] == 2), *routine['variables']):
            part[item['at']:item['at'] + 2] = bytes(2)
        code += part
    if hashlib.sha256(code).hexdigest() != profile['sha256']:
        return None
    return [dict(offset=starts[index], size=routine['size']) for index, routine in enumerate(routines)]


def native_interpreters(data: bytes | bytearray) -> tuple[str, list[dict]] | None:
    """Identify the script interpreters by the code of every routine they reach, at any address.

    A profile hashes the routines without their call distances and variable addresses. Those are checked separately.
    """
    from .controls import PLL_INTERPRETER
    data = data[:data[2] * 512]  # Other PCI images can follow.
    entries = {}
    for name, signature, offset in (('mmio', MMIO_INTERPRETER, 4), ('pll', PLL_INTERPRETER, 6)):
        if data.count(signature) != 1:
            return None
        entries[name] = data.find(signature) - offset
    for profile in json.loads(Path(__file__).with_name('profiles.json').read_text()):
        routines = _locate(data, profile, entries)
        if routines:
            return profile['name'], routines
    return None


def native_profile(data: bytes | bytearray) -> str | None:
    interpreters = native_interpreters(data)
    return interpreters[0] if interpreters else None


def mmio_delay_size(data: bytes | bytearray) -> int | None:
    """Return the size of a delay command, read from the MMIO interpreter's code.

    Interpreters with six-byte delays have no other command for the upper half of the opcodes.
    """
    start = data.find(MMIO_LOOP, 0, 0x10000)
    match = MMIO_DELAY.search(data, start, start + 0xa0) if start >= 0 else None
    return match[1][0] if match else None


@dataclass(frozen=True)
class Instruction:
    offset: int
    size: int
    opcode: int
    operation: str
    space: str = ''
    address: int | None = None
    value: int | None = None
    and_mask: int | None = None
    operand_offset: int | None = None
    operand_size: int = 0
    shift: int = 0


@dataclass(frozen=True)
class Script:
    name: str
    kind: str
    offset: int
    end: int
    instructions: tuple[Instruction, ...]
    terminated: bool
    diagnostic: str | None = None


def decode_script(data: bytes | bytearray, offset: int, kind: str, *,
                  end: int | None = None, name: str = 'script', delay_size: int = 4) -> Script:
    """Decode one bounded stream. A truncated instruction is never returned."""
    if kind not in ('mmio', 'pll', 'ram'):
        raise ValueError(f'Unknown COMBIOS stream kind {kind}')
    limit = len(data) if end is None else min(end, len(data))
    position = offset
    instructions = []

    def read(at: int, width: int) -> int:
        if at < 0 or at + width > limit:
            raise BiosError(f'Truncated {kind} instruction at {position:#x}, bound {limit:#x}')
        return int.from_bytes(data[at:at + width], 'little')

    try:
        while True:
            start = position
            width = 2 if kind == 'mmio' else 1
            opcode = read(start, width)
            if opcode == (0xff if kind == 'ram' else 0):
                instructions.append(Instruction(start, width, opcode, 'end'))
                return Script(name, kind, offset, start + width, tuple(instructions), True)
            if kind == 'pll' and len(instructions) >= 999:
                raise BiosError('Native PLL interpreter stops before command 1000')
            args = {}
            if kind == 'mmio':
                command, address = opcode >> 13, opcode & 0x1fff
                if command < 4:
                    width = 10 if command & 2 else 6
                    args = dict(operation='mask' if command & 2 else 'write',
                                space='io' if command & 1 else 'mmio',
                                address=(address & 0xff) if command & 1 else address,
                                value=read(start + width - 4, 4),
                                operand_offset=start + width - 4, operand_size=4)
                    if command & 2:
                        args['and_mask'] = read(start + 2, 4)
                else:
                    width = delay_size
                    args = dict(operation='delay_ticks' if delay_size == 6 or command in (4, 6) else 'special_mmio',
                                address=address, value=read(start + 2, 2),
                                operand_offset=start + 2, operand_size=2)
            elif kind == 'pll':
                if opcode & 0x80:
                    width = 1
                    args = dict(operation='special_pll', address=opcode & 0x7f)
                elif opcode & 0x40:
                    width = 4
                    shift = (read(start + 1, 1) & 3) * 8
                    mask = read(start + 2, 1) << shift | (0xffffffff ^ (0xff << shift))
                    args = dict(operation='mask', space='pll', address=opcode & 0x3f,
                                value=read(start + 3, 1) << shift, and_mask=mask,
                                operand_offset=start + 3, operand_size=1, shift=shift)
                else:
                    width = 5
                    args = dict(operation='write', space='pll', address=opcode,
                                value=read(start + 1, 4), operand_offset=start + 1, operand_size=4)
            elif opcode == 0x0f:
                args = dict(operation='ram_wait')
            else:
                width = 3
                args = dict(operation='ram_reset', space='mmio', address=0x158,
                            value=read(start + 1, 2), operand_offset=start + 1, operand_size=2)
            instructions.append(Instruction(start, width, opcode, **args))
            position += width
    except BiosError as error:
        return Script(name, kind, offset, position, tuple(instructions), False, str(error))


def discover(data: bytes) -> tuple[list[Script], list[str]]:
    """Find directory-referenced streams without scanning arbitrary ROM bytes."""
    images = pci_images(data)
    if images[0]['code_type'] != 0:
        raise BiosError('COMBIOS analysis requires a legacy PCI image')
    size = images[0]['size']

    def read(at: int, width: int) -> int:
        if at < 0 or at + width > size:
            raise BiosError(f'COMBIOS directory range {at:#x}+{width} exceeds PCI image')
        return int.from_bytes(data[at:at + width], 'little')

    header = read(0x48, 2)
    from .controls import HEADER_REVISIONS
    if data[0x30:0x3a] != b' 761295520' or data[header:header + 2] not in HEADER_REVISIONS:
        raise BiosError('Unsupported COMBIOS signature or header revision')
    header_size = read(header + 6, 1)
    if header < 0x50 or header_size < 0x34 or header + header_size > size:
        raise BiosError('Invalid COMBIOS header bounds')
    directory = {name: read(header + relative, 2) for name, relative in DIRECTORY.items()
                 if relative + 2 <= header_size}
    diagnostics = []
    for name, pointer in list(directory.items()):
        if pointer and not 0x50 <= pointer < size:
            diagnostics.append(f'{name}: invalid table pointer {pointer:#x}')
            directory[name] = 0
    bounds = {size, header, header + header_size, images[0]['pcir']}
    bounds.update(pointer for pointer in directory.values() if pointer)
    integrity = read(header + 14, 2)
    if integrity:
        bounds.add(integrity)
    misc = directory.get('misc', 0)
    if misc:
        try:
            misc_end = min(bound for bound in bounds if bound > misc)
            revision = read(misc, 1)
            used = misc + 2 + read(misc + 2, 1)
            related = {}
            for name, relative in (('asic_init_3', 3), ('asic_init_4', 5),
                                   ('detected_mem', 7), ('asic_init_5', 9)):
                if revision > 0 and misc + relative < used and (name != 'asic_init_5' or revision == 2):
                    if misc + relative + 2 > misc_end:
                        raise BiosError('misc: relative pointer exceeds containing table bound')
                    pointer = read(misc + relative, 2)
                    if pointer and not 0x50 <= pointer < size:
                        raise BiosError(f'{name}: invalid table pointer {pointer:#x}')
                    related[name] = pointer
            directory.update(related)
            bounds.update(pointer for pointer in related.values() if pointer)
        except BiosError as error:
            diagnostics.append(str(error))
    config = directory.get('mem_config', 0)
    if config:
        limit = min(bound for bound in bounds if bound > config)
        position = config
        while position < limit and data[position]:
            position += 1
        if position + 3 < limit:
            directory['ram_reset'] = position + 3
        else:
            diagnostics.append('mem_config: missing bounded RAM reset stream')
    scripts = []
    delay_size = mmio_delay_size(data)
    for name, kind in SCRIPT_KINDS.items():
        start = directory.get(name, 0)
        if not start:
            continue
        limit = min(bound for bound in bounds if bound > start)
        if delay_size is None and kind == 'mmio':
            scripts.append(Script(name, kind, start, start, (), False, 'Unrecognized MMIO interpreter'))
        else:
            scripts.append(decode_script(data, start, kind, end=limit, name=name, delay_size=delay_size or 4))
    from .controls import discover as discover_controls
    controls = discover_controls(data, header, size)
    known = {script.offset for script in scripts}
    for index, region in enumerate(controls['scripts']):
        if region['offset'] not in known:
            scripts.append(decode_script(data, region['offset'], 'pll',
                end=region['offset'] + region['size'], name=f'pll_native_{index}'))
    from .power import clock_ranges
    try:
        scripts.extend(script for script in clock_ranges(data)[1] if script.offset not in known)
    except BiosError as error:
        diagnostics.append(str(error))
    return scripts, diagnostics


def disassemble(data: bytes, *, native_code: bool = False) -> dict:
    from .lift import Lifter
    from .native import Native
    scripts, diagnostics = discover(data)
    native = Native(data)
    scripts += native.scripts(scripts)
    decoded = []
    for script in scripts:
        record = asdict(script)
        for instruction in record['instructions']:
            start = instruction['offset']
            instruction['raw'] = data[start:start + instruction['size']].hex()
        decoded.append(record)
    result = dict(format='atombios-combios-disassembly-v1',
                  source_sha256=hashlib.sha256(data).hexdigest(),
                  native_profile=native_profile(data),
                  semantics='COMBIOS stream encodings; native effects depend on the interpreter. Hardware execution is not simulated',
                  scripts=decoded, diagnostics=diagnostics)
    if native_code:
        result['native'] = Lifter(native, scripts).routines()
    return result


def cli(argv: Sequence[str], write: Callable[[Path, bytes, bool], None]) -> int:
    parser = argparse.ArgumentParser(description='Decompile, change and compile COMBIOS images')
    commands = parser.add_subparsers(dest='operation', required=True)
    for name, text in (('disasm', 'Print the initialization scripts'), ('decompile', 'Print everything as pseudocode')):
        command = commands.add_parser(name, help=text)
        command.add_argument('input', type=Path)
        command.add_argument('--json', action='store_true')
        command.add_argument('--native', action='store_true', help='also list the x86 code of the BIOS')
    for name, text in (('source', 'Write source code that compile turns back into an image'),
                       ('compile', 'Turn source code into an image'),
                       ('add-mode', 'Add display modes, and test the result in an emulator')):
        command = commands.add_parser(name, help=text)
        command.add_argument('input', type=Path)
        command.add_argument('output', type=Path)
        command.add_argument('--force', action='store_true', help='replace an existing output')
    command.add_argument('modes', nargs='+', help='such as 1920x1080 or 1600x900@75')
    command.add_argument('--depths', default='8,15,16,24,32', help='bits per pixel (default: %(default)s)')
    command.add_argument('--untested', action='store_true', help='write the image without the test in the emulator')
    command = commands.add_parser('test', help='Compare how two images behave in an emulator')
    command.add_argument('input', type=Path, help='the original image')
    command.add_argument('changed', type=Path)
    args = parser.parse_args(argv)
    try:
        data = args.input.read_bytes()
        if args.operation == 'test':
            from .emulator import compare
            return _print_report(compare(data, args.changed.read_bytes()))
        if args.operation in ('source', 'compile', 'add-mode'):
            return _convert(args, data, write)
        from .decompile import decompile, format_disassembly, format_decompilation
        if args.operation == 'decompile':
            result = decompile(data, native_code=args.native)
            rendered = format_decompilation(result)
        else:
            result = disassemble(data, native_code=args.native)
            rendered = format_disassembly(result)
        print(json.dumps(result, indent=2) if args.json else rendered)
        return 0
    except (BiosError, OSError, UnicodeDecodeError) as error:
        print(f'combios: {error}', file=sys.stderr)
        return 1


def _convert(args: argparse.Namespace, data: bytes, write: Callable[[Path, bytes, bool], None]) -> int:
    if args.input.resolve() == args.output.resolve():
        raise BiosError('Input and output must be different files')
    if args.output.exists() and not args.force:
        raise BiosError(f'{args.output} already exists. Use --force to replace it')
    from . import modes, source
    notes: list[str] = []
    if args.operation == 'source':
        result = source.write(data).encode()
    elif args.operation == 'compile':
        result, notes = source.compile_source(data.decode())
    else:
        wanted = [modes.parse_mode(text) for text in args.modes]
        depths = modes.parse_depths(args.depths)
        result, notes = modes.add_modes(data, wanted, depths)
    print('\n'.join(notes), end='\n' if notes else '')
    if args.operation == 'add-mode' and not args.untested and _print_report(modes.check_modes(data, result, wanted, depths)):
        print('combios: The changed image failed the test, so it was not written', file=sys.stderr)
        return 1
    write(args.output, result, args.force)
    return 0


def _print_report(report: Report) -> int:
    for text in report.passed:
        print('ok      ', text)
    for text in report.unchecked:
        print('SKIPPED ', text)
    for text in report.problems:
        print('PROBLEM ', text)
    return 1 if report.problems else 0
