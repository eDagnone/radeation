import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'tests/powerplay/reference/HD6970.ATI.2048.101124.rom.input.bin'


class CliTests(unittest.TestCase):
    def run_cli(self, *args: str | Path) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        return subprocess.run([sys.executable, '-m', 'radeation_cli.powerplay.legacy', *map(str, args)], env=env, capture_output=True, text=True)

    def test_read_write_format(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            doc, table, canonical = [Path(directory) / name for name in ('doc.json', 'out.bin', 'format.bin')]
            for args in (('read', SOURCE, doc), ('write', SOURCE, doc, table), ('format', SOURCE, canonical)):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(table.read_bytes(), canonical.read_bytes())
            self.assertEqual(json.loads(doc.read_text())['format'], 'atombios-powerplay-v1')

    def test_output_safety_and_error_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.bin'
            source.write_bytes(SOURCE.read_bytes())
            output = root / 'out'
            output.write_bytes(b'keep')
            for args in (('format', source, output), ('format', source, source, '--force'),
                         ('read', source, output, 'extra'), ('write', source, source, output, '--force')):
                result = self.run_cli(*args)
                self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_bytes(), b'keep')
            self.assertEqual(source.read_bytes(), SOURCE.read_bytes())
            for alias in ('hardlink', 'symlink'):
                target = root / alias
                os.link(source, target) if alias == 'hardlink' else target.symlink_to(source)
                self.assertNotEqual(self.run_cli('format', source, target, '--force').returncode, 0)
                self.assertEqual(target.read_bytes(), SOURCE.read_bytes())
            self.assertFalse(list(root.glob('.powerplay-*')))
            self.assertEqual(self.run_cli('format', source, output, '--force').returncode, 0)

    def test_document_cannot_be_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            doc = Path(directory) / 'edit.json'
            doc.write_text('{"format":"atombios-powerplay-v1"}')
            before = doc.read_bytes()
            result = self.run_cli('write', SOURCE, doc, doc, '--force')
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(doc.read_bytes(), before)
