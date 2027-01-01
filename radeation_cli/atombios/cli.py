"""The atombios commands."""
from __future__ import annotations

from collections.abc import Callable, Sequence
import argparse
from pathlib import Path
import sys

from ..binary import BiosError
from ..compiler.cli import add_compiler, run_compiler


def cli(argv: Sequence[str], write: Callable[[Path, bytes, bool], None]) -> int:
    parser = argparse.ArgumentParser(description='Change and compile ATOMBIOS images')
    add_compiler(parser.add_subparsers(dest='operation', required=True))
    args = parser.parse_args(argv)
    try:
        from .compiler import emulator, modes, source
        return run_compiler(args, args.input.read_bytes(), write, source, modes, emulator)
    except (BiosError, OSError, UnicodeDecodeError) as error:
        print(f'atombios: {error}', file=sys.stderr)
        return 1
