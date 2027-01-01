"""The combios commands."""
from __future__ import annotations

from collections.abc import Callable, Sequence
import argparse
import json
from pathlib import Path
import sys

from ..binary import BiosError
from ..compiler.cli import add_compiler, run_compiler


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
