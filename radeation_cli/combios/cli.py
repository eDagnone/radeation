"""The combios commands."""
from __future__ import annotations

from collections.abc import Callable, Sequence
import argparse
import json
from pathlib import Path
import sys
from types import ModuleType
from typing import TYPE_CHECKING

from ..binary import BiosError

if TYPE_CHECKING:
    from .compiler.emulator import Report


def cli(argv: Sequence[str], write: Callable[[Path, bytes, bool], None]) -> int:
    parser = argparse.ArgumentParser(description='Decompile, change and compile COMBIOS images')
    commands = parser.add_subparsers(dest='operation', required=True)
    for name, text in (('disasm', 'Print the initialization scripts'), ('decompile', 'Print everything as pseudocode')):
        command = commands.add_parser(name, help=text)
        command.add_argument('input', type=Path)
        command.add_argument('--json', action='store_true')
        command.add_argument('--native', action='store_true', help='also list the x86 code of the BIOS')
    add_compiler(commands, '8,15,16,24,32')
    args = parser.parse_args(argv)
    try:
        data = args.input.read_bytes()
        if args.operation in ('source', 'compile', 'add-mode', 'test'):
            from .compiler import emulator, modes, source
            return run_compiler(args, data, write, source, modes, emulator)
        from .decompile import decompile, format_disassembly, format_decompilation
        if args.operation == 'decompile':
            result = decompile(data, native_code=args.native)
            rendered = format_decompilation(result)
        else:
            from .scripts import disassemble
            result = disassemble(data, native_code=args.native)
            rendered = format_disassembly(result)
        print(json.dumps(result, indent=2) if args.json else rendered)
        return 0
    except (BiosError, OSError, UnicodeDecodeError) as error:
        print(f'combios: {error}', file=sys.stderr)
        return 1


def add_compiler(commands: argparse._SubParsersAction, depths: str | None = None) -> None:
    """Add the commands that COMBIOS and ATOMBIOS images have in common."""
    for name, text in (('source', 'Write source code that compile turns back into an image'),
                       ('compile', 'Turn source code into an image'),
                       ('add-mode', 'Add display modes, and test the result in an emulator')):
        command = commands.add_parser(name, help=text)
        command.add_argument('input', type=Path)
        command.add_argument('output', type=Path)
        command.add_argument('--force', action='store_true', help='replace an existing output')
    command.add_argument('modes', nargs='+', help='such as 1920x1080 or 1600x900@75')
    command.add_argument('--depths', default=depths, help=f'bits per pixel (default: {depths or "all that the BIOS has"})')
    command.add_argument('--untested', action='store_true', help='write the image without the test in the emulator')
    command = commands.add_parser('test', help='Compare how two images behave in an emulator')
    command.add_argument('input', type=Path, help='the original image')
    command.add_argument('changed', type=Path)


def run_compiler(args: argparse.Namespace, data: bytes, write: Callable[[Path, bytes, bool], None],
                 source: ModuleType, modes: ModuleType, emulator: ModuleType) -> int:
    if args.operation == 'test':
        return _print_report(emulator.compare(data, args.changed.read_bytes()))
    if args.input.resolve() == args.output.resolve():
        raise BiosError('Input and output must be different files')
    if args.output.exists() and not args.force:
        raise BiosError(f'{args.output} already exists. Use --force to replace it')
    notes: list[str] = []
    if args.operation == 'source':
        result = source.write(data).encode()
    elif args.operation == 'compile':
        result, notes = source.compile_source(data.decode())
    else:
        wanted = [modes.parse_mode(text) for text in args.modes]
        depths = modes.parse_depths(args.depths) if args.depths else []
        result, notes = modes.add_modes(data, wanted, depths)
    print('\n'.join(notes), end='\n' if notes else '')
    if args.operation == 'add-mode' and not args.untested and _print_report(modes.check_modes(data, result, wanted, depths)):
        print('The changed image failed the test, so it was not written', file=sys.stderr)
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
