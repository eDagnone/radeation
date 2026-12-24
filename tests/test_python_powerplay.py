"""Python structural backend integration, independent of local internal tools."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from radeation_cli import powerplay
from radeation_cli.__main__ import atomic_write

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'tests/powerplay/reference/HD6970.ATI.2048.101124.rom.input.bin'


class PythonPowerPlayTests(unittest.TestCase):
    def test_package_cli_matches_main_cli(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for command in ('read', 'format'):
                outputs = []
                for index, entry in enumerate((['radeation_cli', 'powerplay'], ['radeation_cli.powerplay'])):
                    output = root / f'{command}-{index}'
                    result = subprocess.run(
                        [sys.executable, '-m', *entry, command, str(SOURCE), str(output)],
                        cwd=ROOT, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    outputs.append(output.read_bytes())
                self.assertEqual(*outputs)

    def test_legacy_write_and_ppgen_format_do_not_spawn_processes(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch('subprocess.run', side_effect=AssertionError('External process')):
            root = Path(directory)
            doc = root / 'edits.json'
            doc.write_text(json.dumps({'format': 'atombios-powerplay-v1', 'parameters': {'voltageDelay': 1234}}))
            output = root / 'out.bin'
            self.assertEqual(powerplay.cli(['write', str(SOURCE), str(doc), str(output)], atomic_write), 0)
            self.assertEqual(powerplay.legacy_backend.read_document(output.read_bytes())['parameters']['voltageDelay']['value'], 1234)
            self.assertEqual(powerplay.cli(['format', str(SOURCE), str(output), '--force', '--save-mode', 'ppgen'], atomic_write), 0)
            self.assertEqual(output.read_bytes(), SOURCE.with_name('HD6970.ATI.2048.101124.rom.bin').read_bytes())

    def test_invalid_legacy_write_preserves_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            root = Path(directory)
            doc, output = root / 'bad.json', root / 'out.bin'
            doc.write_text('{"format":"atombios-powerplay-v1", "parameters":{"voltageDelay":-1}}')
            output.write_bytes(b'keep')
            self.assertEqual(powerplay.cli(['write', str(SOURCE), str(doc), str(output), '--force'], atomic_write), 2)
            self.assertEqual(output.read_bytes(), b'keep')
