from __future__ import annotations

from collections.abc import Iterable
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import subprocess
import struct

from .binary import BiosError, Image


def atomic_write(path: Path, data: bytes, force: bool) -> None:
    if path.exists() and not force:
        raise BiosError(f'{path} exists; use --force to replace it')
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if force:
            os.replace(name, path)
        else:
            os.link(name, path)
            os.unlink(name)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main(argv: Iterable[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'powerplay':
        from .powerplay import cli
        return cli(argv[1:], atomic_write)
    if argv and argv[0] == 'combios':
        from .combios.cli import cli
        return cli(argv[1:], atomic_write)
    if argv and argv[0] == 'atombios':
        from .atombios.cli import cli
        return cli(argv[1:], atomic_write)
    parser = argparse.ArgumentParser(description='Read and edit ATOM BIOS files through JSON')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('export', 'import'):
        sub = commands.add_parser(name)
        sub.add_argument('input', type=Path)
        sub.add_argument('output', type=Path)
        sub.add_argument('--force', action='store_true')
        if name == 'export':
            sub.add_argument('--fields', action='store_true', help='Write editable field values for reference')
        if name == 'import':
            sub.add_argument('--save-mode', choices=('lossless', 'atombios', 'rabit', 'vbe7'), default='lossless',
                             help='lossless preserves unedited bytes; atombios, rabit and vbe7 apply compatible save normalization')
            sub.add_argument('--timestamp', type=dt.datetime.fromisoformat,
                             help='ISO local datetime for an ATOMBIOS compatibility save')
    commands.add_parser('powerplay', help='Read or edit PowerPlay JSON; run powerplay for usage')
    commands.add_parser('combios', help='Decompile or compile COMBIOS images; run combios --help for usage')
    commands.add_parser('atombios', help='Compile ATOMBIOS images; run atombios --help for usage')
    inspect = commands.add_parser('inspect', help='List ROM headers and data/command table locations')
    inspect.add_argument('input', type=Path)
    table = commands.add_parser('extract-table')
    table.add_argument('input', type=Path)
    table.add_argument('kind', choices=('data', 'command'))
    table.add_argument('index', type=int)
    table.add_argument('output', type=Path)
    table.add_argument('--force', action='store_true')
    replace = commands.add_parser('replace-table', help='Replace a binary table and update its directory')
    replace.add_argument('input', type=Path)
    replace.add_argument('kind', choices=('data', 'command'))
    replace.add_argument('index', type=int)
    replace.add_argument('table', type=Path)
    replace.add_argument('output', type=Path)
    replace.add_argument('--timestamp', type=dt.datetime.fromisoformat)
    replace.add_argument('--force', action='store_true')
    join = commands.add_parser('join', help='Join the even and odd halves of a 16-bit BIOS')
    join.add_argument('halves', type=Path, nargs=2)
    join.add_argument('output', type=Path)
    split = commands.add_parser('split', help='Split a BIOS into its halves for cards with two BIOS chips')
    split.add_argument('input', type=Path)
    split.add_argument('even', type=Path)
    split.add_argument('odd', type=Path)
    for sub in (join, split):
        sub.add_argument('--force', action='store_true')
    args = parser.parse_args(argv)
    try:
        from .precombios import early
        if args.command in ('join', 'split'):
            inputs = args.halves if args.command == 'join' else [args.input]
            outputs = [args.output] if args.command == 'join' else [args.even, args.odd]
            if len({path.resolve() for path in (*inputs, *outputs)}) < 3:
                raise BiosError('Input and output must be different files')
            data = [path.read_bytes() for path in inputs]
            data = [early.join(*data)] if args.command == 'join' else early.split(*data)
            for path, content in zip(outputs, data):
                atomic_write(path, content, args.force)
            return 0
        if args.command == 'inspect':
            data, _ = early.read(args.input)
            from .precombios import mach64
            from . import rabit
            from .combios.startup import dump_warning
            for warning in dump_warning(data):
                print(f'radeation: {warning}', file=sys.stderr)
            for backend in (mach64, early, rabit):
                if backend.supports(data):
                    print(json.dumps(dict(backend.inspect_layout(data), size=len(data),
                                          format=backend.SCHEMA), indent=2))
                    return 0
            image = Image(data, strict=False)
            print(json.dumps(dict(size=len(image.data), layout=image.layout(), tables=image.tables,
                                  invalid_tables=image.invalid_tables, diagnostics=image.diagnostics), indent=2))
            return 0
        if args.input.resolve() == args.output.resolve():
            raise BiosError('Input and output must be different files')
        if args.command == 'extract-table':
            image = Image(args.input.read_bytes(), strict=False)
            for diagnostic in image.diagnostics:
                print(f'radeation: {diagnostic}', file=sys.stderr)
            table = image.table(args.kind, args.index)
            atomic_write(args.output, image.span(table['offset'], table['size']), args.force)
            return 0
        if args.command == 'replace-table':
            if args.table.resolve() == args.output.resolve():
                raise BiosError('Table input and output must be different files')
            from .tables import replace
            output = replace(args.input.read_bytes(), args.kind, args.index,
                             args.table.read_bytes(), args.timestamp)
            atomic_write(args.output, output, args.force)
            return 0
        from .engine import export_document
        from radeation_qt.document import EditorDocument
        if args.command == 'export':
            doc = EditorDocument(export_document(early.read(args.input)[0]))
            if args.fields:
                fields = {b.key: b.entry['value'] for b in doc.bindings if b.editable}
                output = (json.dumps(fields, indent=2) + '\n').encode()
            else:
                output = doc.project_bytes()
        else:
            doc = EditorDocument.from_project(json.loads(args.input.read_bytes()))
            output = doc.build(save_mode=args.save_mode, timestamp=args.timestamp)
        atomic_write(args.output, output, args.force)
        for warning in doc.warnings + [f'{b.key}: {b.note}' for b, _, _ in doc.changes() if b.note]:
            print(f'radeation: {warning}', file=sys.stderr)
        return 0
    except (BiosError, ValueError, OSError, KeyError, TypeError, RuntimeError, IndexError, StopIteration, struct.error, subprocess.SubprocessError) as exc:
        print(f'radeation: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
