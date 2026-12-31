"""Window that compares the edited BIOS with the source BIOS in the emulator."""
from __future__ import annotations

from pathlib import Path
import sys

from PySide6.QtCore import QProcess, Qt, QTemporaryDir
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QProgressBar, QTextEdit, QVBoxLayout, QWidget

from radeation_cli.binary import BiosError, Image
from radeation_cli.combios.scripts import discover

from .document import EditorDocument

RUNNING = 'Starting both BIOSes and setting every old display mode. This takes from a few seconds to a few minutes.'
SAME = 'No differences in startup and the display modes.'
DIFFERENT = 'The edited BIOS behaves differently. Check that you wanted each difference.'
INTEGRITY = ('The integrity data in the image is out of date. This is normal for edits of HD 2000 and later cards, because the '
             'editor only updates the checksum byte that the system BIOS checks.')
LIMITS = '''This test only covers startup and the display modes. It does not run what the driver does later, such as \
changing clocks, voltages, memory timings or fan speeds. It also cannot tell if a setting is stable. Keep a way to \
restore the original BIOS.'''


def bios_kind(rom: bytes) -> str | None:
    """Return the command that can test this BIOS, or None."""
    for kind, check in (('atombios', lambda: Image(rom, strict=False)), ('combios', lambda: discover(rom))):
        try:
            check()
            return kind
        except BiosError:
            pass
    return None


class EmulatorTest(QDialog):
    """Run the test in a process of its own, so that the window stays responsive and Cancel works."""

    def __init__(self, document: EditorDocument, kind: str, parent: QWidget | None = None) -> None:
        folder = QTemporaryDir()
        if not folder.isValid():
            raise BiosError(f'Cannot create a temporary folder: {folder.errorString()}')
        paths = [Path(folder.path()) / name for name in ('original.rom', 'edited.rom')]
        for path, rom in zip(paths, (document.original_rom, document.build())):
            path.write_bytes(rom)
        super().__init__(parent)
        self.folder = folder
        self.setWindowTitle('Test in emulator')
        self.resize(760, 420)
        layout = QVBoxLayout(self)
        self.summary = QLabel(RUNNING)
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet('font-size: 16px; font-weight: bold')
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        limits = QLabel(LIMITS)
        limits.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.buttons.rejected.connect(self.reject)
        for widget in (self.summary, self.progress, self.details, limits, self.buttons):
            layout.addWidget(widget)

        # RaBiT edits update the integrity data, so there it would be a real problem.
        self.outdated_expected = document.data.get('format') != 'atombios-rabit-v1'
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(Path(__file__).resolve().parents[1]))
        self.process.finished.connect(self.show_result)
        self.process.errorOccurred.connect(self.show_error)
        self.process.start(sys.executable, ['-m', 'radeation_cli', kind, 'test', *map(str, paths)])

    def show_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.FailedToStart:  # Otherwise the finished signal follows.
            self.show_result(-1, QProcess.CrashExit)

    def show_result(self, code: int, status: QProcess.ExitStatus) -> None:
        from radeation_cli.combios.compiler.emulator import STALE  # Loading Unicorn would slow down the start of the editor.
        lines = bytes(self.process.readAllStandardOutput()).decode(errors='replace').splitlines()
        report = {kind: [line[9:] for line in lines if line.startswith(kind)] for kind in ('PROBLEM', 'SKIPPED', 'ok')}
        problems, notes = report['PROBLEM'], report['SKIPPED']
        worked = status == QProcess.NormalExit and bool(lines) and code == bool(problems)
        if self.outdated_expected and STALE in problems:
            problems.remove(STALE)
            notes.append(INTEGRITY)
        if not worked:
            self.summary.setText('The test did not work.')
            self.details.setPlainText(bytes(self.process.readAllStandardError()).decode(errors='replace').strip()
                                      or self.process.errorString())
        else:
            self.summary.setText(DIFFERENT if problems else SAME)
            self.details.setPlainText('\n\n'.join(f'{title}\n' + '\n'.join(f'  • {text}' for text in texts) for title, texts in (
                ('Differences', problems), ('Same as before', report['ok']), ('Notes', notes)) if texts))
        self.summary.setStyleSheet(self.summary.styleSheet() + ('' if self.summary.text() == SAME else '; color: #ffcc80'))
        self.progress.hide()
        self.buttons.setStandardButtons(QDialogButtonBox.Close)

    def done(self, result: int) -> None:
        self.process.finished.disconnect()
        self.process.kill()
        self.process.waitForFinished()  # Before the folder with its files goes away
        self.folder.remove()
        super().done(result)
        self.deleteLater()  # Otherwise it stays until the main window closes.
