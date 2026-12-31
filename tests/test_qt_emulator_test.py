"""Test the window that runs the emulator test."""
import importlib.util
import os
from pathlib import Path
import unittest

try:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QApplication
    from radeation_qt.app import MainWindow
    from radeation_qt.emulator_test import DIFFERENT, DIGEST, SAME, EmulatorTest
except ModuleNotFoundError as error:
    if not (error.name or '').startswith('PySide6'):
        raise
    raise unittest.SkipTest('PySide6 required')

BIOS = Path(__file__).resolve().parents[1] / 'bios'
HAS_UNICORN = importlib.util.find_spec('unicorn') is not None


class EmulatorTestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def window(self, name: str) -> MainWindow:
        if not (BIOS / name).is_file():
            self.skipTest(f'{name} unavailable')
        window = MainWindow()
        self.assertTrue(window.open_path(BIOS / name))
        self.addCleanup(window.deleteLater)
        return window

    def result(self, window: MainWindow) -> tuple[str, str]:
        dialog = EmulatorTest(window.document, window.bios_kind, window)
        loop = QEventLoop()
        dialog.process.finished.connect(loop.quit)
        loop.exec()
        folder = Path(dialog.folder.path())
        dialog.close()
        dialog.folder.remove()
        self.assertFalse(folder.exists())
        return dialog.summary.text(), dialog.details.toPlainText()

    def test_button_needs_an_edit_and_a_supported_card(self) -> None:
        window = self.window('13832.rom')
        action = window.actions['Test in emulator']
        self.assertFalse(action.isEnabled())
        window.document.set_values({'memory.timings.tras': window.document.by_key['memory.timings.tras'].value - 1})
        self.assertTrue(action.isEnabled())
        window.document.undo()
        self.assertFalse(action.isEnabled())
        window = self.window('3DRAGE.VBI')
        binding = next(b for b in window.document.bindings if b.editable and type(b.value) is int and b.value > 1)
        window.document.set_values({binding.key: binding.value - 1})
        self.assertFalse(window.actions['Test in emulator'].isEnabled())

    @unittest.skipUnless(HAS_UNICORN, 'Unicorn required')
    def test_results(self) -> None:
        for name, key, summary, expected in (
                ('13832.rom', 'memory.timings.tras', DIFFERENT, 'Startup writes other register values: 1 of 1135, in mmio 0x144'),
                ('13832.rom', 'overdrive.1.mclk', SAME, 'Startup writes the same 1135 register values'),
                ('HD7770.Asus.2048.130410.rom', 'pp/clocks/1/VDDC', SAME, DIGEST)):
            with self.subTest(name=name, key=key):
                window = self.window(name)
                window.document.set_values({key: window.document.by_key[key].value - 1}, adjust=False)
                text = self.result(window)
                self.assertEqual(text[0], summary, text[1])
                self.assertIn(expected, text[1])

    @unittest.skipUnless(HAS_UNICORN, 'Unicorn required')
    def test_cancel(self) -> None:
        window = self.window('13832.rom')
        dialog = EmulatorTest(window.document, window.bios_kind, window)
        self.assertTrue(dialog.process.waitForStarted())
        dialog.reject()
        self.assertEqual(dialog.process.state(), dialog.process.ProcessState.NotRunning)

    @unittest.skipIf(HAS_UNICORN, 'Only without Unicorn')
    def test_without_unicorn(self) -> None:
        summary, details = self.result(self.window('13832.rom'))
        self.assertEqual(summary, 'The test did not work.')
        self.assertIn('pip install unicorn', details)
