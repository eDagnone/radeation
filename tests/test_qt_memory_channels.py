"""Check the memory channels of the Unlocking page."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import sys
import tempfile
import unittest

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as error:
    if error.name == 'PySide6':
        raise unittest.SkipTest('Install requirements-qt.txt for memory channel checks') from error
    raise

ROOT = Path(os.environ.get('RADEATION_TEST_ROOT', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radeation_cli.memory_channels import NAMES
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument
from radeation_qt.memory_channels import MemoryChannelsSection
from radeation_qt.unlocking import UnlockingPage, sections

BIOS = ROOT / 'bios'
HAWAII = BIOS / 'R9290X.Asus.4096.140805.rom'
CYPRESS = BIOS / 'HD5870.Asus.1024.090914.rom'
TAHITI = BIOS / 'R9280X.Sapphire.3072.140727.rom'
UNSUPPORTED = BIOS / 'R9380X.Asus.4096.151105.rom'


@unittest.skipUnless(all(path.exists() for path in (HAWAII, CYPRESS, TAHITI, UNSUPPORTED)), 'GCN ROM fixtures absent')
class MemoryChannelsSectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def section(self, document: EditorDocument) -> MemoryChannelsSection:
        page = UnlockingPage(document)  # It owns the section.
        self.addCleanup(page.deleteLater)
        return page.findChild(MemoryChannelsSection)

    def test_avoid_a_channel(self) -> None:
        window = MainWindow()
        self.assertTrue(window.open_path(HAWAII))
        index = next(i for i in range(window.tabs.count()) if window.tabs.tabText(i) == 'Unlocking')
        window.tabs.setCurrentIndex(index)
        window.show()  # Hidden pages postpone their refreshes.
        self.addCleanup(window.hide)
        page = window.tabs.widget(index).findChild(MemoryChannelsSection)
        document = window.document
        self.assertFalse(page.all_button.isEnabled())

        self.assertEqual((page.selected, page.status.text()[:17]), (None, '16 of 16 on, 4096'))
        self.assertFalse(page.apply_button.isEnabled())

        page.buttons[NAMES.index('C1')].click()
        self.assertFalse(document.changes(), 'Choosing alone must not edit the BIOS')
        self.assertTrue(all('C1' not in layout.names for layout in page.layouts))
        self.assertEqual([page.table.item(0, column).text() for column in range(3)], ['8 of 16', '2048 MB', '256-bit'])
        page.apply_button.click()
        self.assertEqual(len(page.current.channels), 8)
        self.assertNotIn('C1', page.current.names)
        self.assertFalse(page.apply_button.isEnabled())
        self.assertFalse([b.key for b in document.bindings if b.automatic], 'Automatic tweaks ran')
        edited = document.values()

        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / 'edited.json'
            document.save(project)
            reopened = EditorDocument.load(project)
            self.assertEqual(reopened.values(), edited)
            self.assertEqual(reopened.tweaks_off, document.tweaks_off)
            self.assertEqual(reopened.build(), document.build())

        # A second layout replaces the first one completely.
        page.table.selectRow(page.table.rowCount() - 1)
        page.apply_button.click()
        self.assertEqual(page.current.names, page.selected.names)
        document.undo()
        self.assertEqual(document.values(), edited)
        page.all_button.click()
        self.assertEqual(document.build(), document.original_rom)
        self.assertEqual((page.selected, page.buttons[NAMES.index('C1')].isChecked()), (None, False))

    def test_tahiti_groups_channels_by_controller(self) -> None:
        page = self.section(EditorDocument.load(TAHITI))
        page.buttons[NAMES.index('B0')].click()
        self.assertEqual(len(page.selected.channels), 8)
        page.apply_button.click()
        self.assertNotIn('B0', page.current.names)
        page.document.set_values({'vram/two_channel_rows/0/mcc0': 0})
        self.assertIsNone(page.current)
        self.assertTrue(page.all_button.isEnabled())

    def test_hd_5000_updates_the_memory_size(self) -> None:
        document = EditorDocument.load(CYPRESS)
        page = self.section(document)
        page.buttons[NAMES.index('A1')].click()
        self.assertEqual(page.table.item(0, 1).text(), '512 MB')
        page.apply_button.click()
        self.assertNotIn('A1', page.current.names)
        self.assertFalse([b.key for b in document.bindings if b.editable and b.automatic], 'Automatic tweaks ran')
        size = 'memory/modules/module_0/memory_size'
        self.assertEqual(document.by_key[size].value, 8)
        self.assertEqual(EditorDocument._from_rom(document.build()).by_key[size].value, 8)
        page.all_button.click()
        self.assertEqual(document.build(), document.original_rom)

    def test_marking_too_many_channels(self) -> None:
        page = self.section(EditorDocument.load(HAWAII))
        for button in page.buttons.values():
            button.click()
        self.assertEqual(page.layouts, [])
        self.assertFalse(page.apply_button.isEnabled())

    def test_unsupported_bios_has_no_section(self) -> None:
        self.assertEqual(sections(EditorDocument.load(UNSUPPORTED)), [])


if __name__ == '__main__':
    unittest.main()
