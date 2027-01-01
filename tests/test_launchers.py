from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

# Stands in for .venv/bin/python: records each pip run's requirements and each launch.
PYTHON = '''#!/usr/bin/env bash
if [[ "$2" == pip ]]; then
    [[ ! -e "$VIRTUAL_ENV/offline" ]] || exit 1
    requirements=$(cat "$5")
    [[ ! -e "$VIRTUAL_ENV/no-unicorn" || "$requirements" != *unicorn* ]] || exit 1
    { echo pip; echo "$requirements"; } >> "$VIRTUAL_ENV/log"
else
    echo "run ${*:2}" >> "$VIRTUAL_ENV/log"
fi
'''


class LauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'a checkout'
        self.venv = self.root / '.venv'
        (self.venv / 'bin').mkdir(parents=True)
        for name in ('radeation', 'radeation-cli'):
            shutil.copy(ROOT / name, self.root / name)
        self.require('PySide6_Essentials>=6.8,<7', 'example>=1')
        (self.venv / 'bin/activate').touch()
        python = self.venv / 'bin/python'
        python.write_text(PYTHON)
        python.chmod(0o755)

    def require(self, *lines: str) -> None:
        (self.root / 'requirements-qt.txt').write_text('\n'.join(lines) + '\n')

    def launch(self, name: str, *args: str, status: int = 0) -> list[str]:
        """Run a launcher and return what it asked Python to do."""
        log = self.venv / 'log'
        log.write_text('')
        run = subprocess.run([str(self.root / name), *args], capture_output=True, text=True)
        self.assertEqual(run.returncode, status, run.stderr)
        self.assertEqual(run.stderr, '')
        return log.read_text().splitlines()

    def test_cli_first_then_editor_adds_qt(self) -> None:
        cli, editor = 'run radeation_cli --help', 'run radeation_qt a b.rom'
        self.assertEqual(self.launch('radeation-cli', '--help'), ['pip', 'example>=1', cli])
        self.assertEqual(self.launch('radeation-cli', '--help'), [cli])
        self.assertEqual(self.launch('radeation', 'a b.rom'),
                         ['pip', 'PySide6_Essentials>=6.8,<7', 'example>=1', editor])
        self.assertEqual(self.launch('radeation', 'a b.rom'), [editor])
        self.assertEqual(self.launch('radeation-cli', '--help'), [cli])

    def test_editor_first_covers_cli(self) -> None:
        self.assertIn('pip', self.launch('radeation'))
        self.assertEqual(self.launch('radeation-cli'), ['run radeation_cli'])

    def test_venv_from_old_launcher(self) -> None:
        (self.venv / '.requirements-installed').write_text('PySide6>=6.8,<7\nexample>=1\n')
        self.assertEqual(self.launch('radeation-cli'), ['run radeation_cli'])
        self.assertIn('PySide6_Essentials>=6.8,<7', self.launch('radeation'))
        self.assertEqual(self.launch('radeation'), ['run radeation_qt'])

    def test_requirement_changes(self) -> None:
        self.launch('radeation')
        self.require('PySide6_Essentials>=6.9,<7', 'example>=1')
        self.assertEqual(self.launch('radeation-cli'), ['run radeation_cli'])
        self.assertIn('PySide6_Essentials>=6.9,<7', self.launch('radeation'))
        self.require('PySide6_Essentials>=6.9,<7', 'example>=1.5')
        self.assertEqual(self.launch('radeation-cli'), ['pip', 'example>=1.5', 'run radeation_cli'])
        self.assertIn('pip', self.launch('radeation'))
        # Dropping a requirement needs no install, even when the CLI has none left.
        self.require('PySide6_Essentials>=6.9,<7')
        self.assertEqual(self.launch('radeation'), ['run radeation_qt'])
        (self.venv / '.requirements-installed').unlink()
        self.assertEqual(self.launch('radeation-cli'), ['run radeation_cli'])

    def test_failed_install_is_retried(self) -> None:
        offline = self.venv / 'offline'
        offline.touch()
        self.assertEqual(self.launch('radeation-cli', status=1), [])
        offline.unlink()
        self.assertIn('pip', self.launch('radeation-cli'))

    def test_unicorn_is_optional(self) -> None:
        self.require('PySide6_Essentials>=6.8,<7', 'unicorn>=2.1')
        missing = self.venv / 'no-unicorn'
        missing.touch()
        self.assertEqual(self.launch('radeation'), ['pip', 'PySide6_Essentials>=6.8,<7', 'run radeation_qt'])
        self.assertEqual(self.launch('radeation-cli'), ['run radeation_cli'])
        missing.unlink()
        self.assertEqual(self.launch('radeation'), ['pip', 'PySide6_Essentials>=6.8,<7', 'unicorn>=2.1', 'run radeation_qt'])
        self.assertEqual(self.launch('radeation'), ['run radeation_qt'])
        (self.venv / 'offline').touch()
        self.assertEqual(self.launch('radeation-cli'), ['run radeation_cli'])


if __name__ == '__main__':
    unittest.main()
