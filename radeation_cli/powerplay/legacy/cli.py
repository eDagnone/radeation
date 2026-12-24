"""Standalone Python CLI with atomic output and input-alias protection."""
import argparse
from collections.abc import Sequence
import json
import os
from pathlib import Path
import sys
import tempfile
from .binary import PowerPlayError
from .document import canonicalize_table, read_document, write_table


def atomic_write(destination: str | Path, data: bytes, force: bool = False) -> None:
    destination = Path(destination)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.powerplay-', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if force:
            os.replace(temporary, destination)
        else:
            os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='powerplay', description='Read and structurally edit legacy PowerPlay tables')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('read', 'write', 'format'):
        sub = commands.add_parser(name)
        sub.add_argument('input', type=Path)
        if name == 'write':
            sub.add_argument('document', type=Path)
        sub.add_argument('output', type=Path)
        sub.add_argument('--force', action='store_true')
    args = parser.parse_args(argv)
    try:
        sources = [args.input] + ([args.document] if args.command == 'write' else [])
        if any(source.resolve() == args.output.resolve() or
               (args.output.exists() and source.samefile(args.output)) for source in sources):
            raise PowerPlayError('Output must differ from input BIOS and JSON paths')
        if args.output.exists() and not args.force:
            raise PowerPlayError('Output exists; use --force to replace it')
        data = args.input.read_bytes()
        if args.command == 'read':
            output = (json.dumps(read_document(data), indent=2) + '\n').encode()
        elif args.command == 'write':
            output = write_table(data, json.loads(args.document.read_text()))
        else:
            output = canonicalize_table(data)
        atomic_write(args.output, output, args.force)
        return 0
    except (PowerPlayError, OSError, ValueError, TypeError, KeyError, IndexError) as error:
        print(f'powerplay: {error}', file=sys.stderr)
        return 1
