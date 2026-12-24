"""Pages are built on first use, catch up with edits when shown and are freed with their document."""
import gc
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest
import weakref

try:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication, QTabWidget
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for Qt page checks') from error
    raise

from radeation_qt.app import MainWindow
from radeation_qt.widgets import Spreadsheet

ROM = Path(__file__).resolve().parents[1] / 'bios/RX580.Asus.8192.170328.rom'


class LazyPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = QApplication.instance() or QApplication([])
        self.window = MainWindow()
        self.addCleanup(self.window.deleteLater)
        self.window.show()
        self.assertTrue(self.window.open_path(ROM))
        self.app.processEvents()

    def test_pages_are_built_when_shown_and_catch_up_with_edits(self) -> None:
        tabs = self.window.register_tabs
        self.assertFalse(self.window.findChildren(Spreadsheet))
        self.window.tabs.setCurrentIndex(1)
        page = QTabWidget.widget(tabs, 0)
        self.assertEqual(len(self.window.findChildren(Spreadsheet)), 1)
        updates = []
        page.findChild(Spreadsheet).model().dataChanged.connect(lambda *_: updates.append(1))
        self.window.document.set_values({'pp/fan/0/PWMMin': 2200})
        self.assertEqual(len(updates), 1)
        tabs.setCurrentIndex(2)
        self.window.document.undo()
        self.assertEqual(len(updates), 1, 'A hidden page must wait')
        tabs.setCurrentIndex(0)
        tabs.setCurrentIndex(2)
        tabs.setCurrentIndex(0)
        self.assertEqual(len(updates), 2, 'A page must catch up once')

    def test_reopening_frees_the_previous_document(self) -> None:
        self.window.tabs.setCurrentIndex(1)
        self.window.tabs.setCurrentIndex(2)
        document = weakref.ref(self.window.document)
        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)
        self.assertTrue(self.window.open_path(ROM))
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertIsNone(document(), 'The document must not wait for the garbage collector')


if __name__ == '__main__':
    unittest.main()
