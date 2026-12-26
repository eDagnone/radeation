import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from radeation_cli import mac
from radeation_cli.__main__ import main
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument, TWEAKS
from test_mac import HD7970, R9_280X, RX580, VEGA, apple

FAN = 'pp/fan/0/PWMMin'
TDP = 'pp/powertune/0/TDP'


class TweakTests(unittest.TestCase):
    def test_each_tweak_is_a_separate_undoable_edit(self) -> None:
        doc = EditorDocument.load(RX580)
        before = doc.values()
        for tweak in TWEAKS:
            self.assertEqual(doc.tweak_state(tweak), 'source')
            doc.set_tweak(tweak, True)
            self.assertEqual([name for name in TWEAKS if doc.tweak_state(name) == 'applied'], [tweak])
            doc.set_tweak(tweak, False)
            self.assertEqual(doc.values(), before)
            doc.undo()
            doc.undo()
            self.assertEqual(doc.tweaks_off, frozenset())

    def test_later_edits_leave_a_cleared_tweak_alone(self) -> None:
        doc = EditorDocument.load(RX580)
        fan = doc.by_key[FAN].value
        doc.set_values({FAN: fan + 1})
        self.assertEqual({doc.tweak_state(tweak) for tweak in TWEAKS}, {'applied'})
        doc.set_tweak('power', False)
        doc.set_values({FAN: fan + 2})
        self.assertEqual([doc.tweak_state(tweak) for tweak in TWEAKS], ['applied', 'source', 'applied'])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'project.json'
            doc.save(path)
            reopened = EditorDocument.load(path)
        reopened.set_values({FAN: fan + 3})
        self.assertEqual(reopened.by_key[TDP].value, reopened.by_key[TDP].original)
        doc.undo()
        doc.undo()
        doc.set_values({FAN: fan + 3})
        self.assertEqual(doc.tweak_state('power'), 'applied')
        doc.set_values({TDP: 200})
        self.assertEqual(doc.tweak_state('power'), 'partial')

    def test_mac_driver_is_saved_with_other_edits_and_brings_no_tweaks(self) -> None:
        doc = EditorDocument.load(RX580)
        doc.set_values({mac.KEY: mac.ENABLE_GOP})
        self.assertEqual([binding.key for binding, _, _ in doc.changes()], [mac.KEY])
        doc.set_values({FAN: doc.by_key[FAN].value + 1})
        with tempfile.TemporaryDirectory() as folder:
            project, rom, imported = (Path(folder) / name for name in ('p.json', 'p.rom', 'cli.rom'))
            doc.save(project)
            doc.save(rom, rom=True)
            self.assertEqual(json.loads(project.read_bytes())['diffs'][mac.KEY], mac.ENABLE_GOP)
            self.assertEqual(EditorDocument.load(project).build(), rom.read_bytes())
            self.assertEqual(main(['import', str(project), str(imported)]), 0)
            self.assertEqual(imported.read_bytes(), rom.read_bytes())
            reopened = EditorDocument.load(rom)
        self.assertEqual(len(mac.drivers(reopened.original_rom)), 1)
        self.assertEqual(reopened.by_key[FAN].value, doc.by_key[FAN].value)
        reopened.set_values({mac.KEY: mac.NONE})
        self.assertEqual(mac.drivers(reopened.build()), [])

    def test_rejected_driver_changes_nothing(self) -> None:
        doc = EditorDocument.load(R9_280X)
        with self.assertRaisesRegex(ValueError, 'KB free'):
            doc.set_values({mac.KEY: mac.ENABLE_GOP})
        self.assertFalse(doc.dirty or doc.undo_stack)


class TweaksPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def open(self, path: Path):
        window = MainWindow()
        self.addCleanup(window.close)
        self.addCleanup(lambda: setattr(window, 'document', None))
        self.assertTrue(window.open_path(path))
        index = next(i for i in range(window.tabs.count()) if window.tabs.tabText(i) == 'Tweaks')
        window.tabs.setCurrentIndex(index)
        window.show()
        return window.document, window.tabs.widget(index).layout().itemAt(0).widget()

    def test_boxes_follow_the_document(self) -> None:
        doc, page = self.open(RX580)
        page.boxes['power'].click()
        self.assertEqual(doc.tweak_state('power'), 'applied')
        self.assertEqual(page.boxes['power'].checkState(), Qt.Checked)
        doc.set_values({TDP: 200})
        self.assertEqual(page.boxes['power'].checkState(), Qt.PartiallyChecked)
        page.boxes['power'].click()
        self.assertEqual(doc.tweak_state('power'), 'applied')
        page.boxes['power'].click()
        self.assertEqual(page.boxes['power'].checkState(), Qt.Unchecked)
        self.assertEqual(doc.by_key[TDP].value, doc.by_key[TDP].original)

    def test_mac_buttons(self) -> None:
        doc, page = self.open(VEGA)
        self.assertFalse(any(box.isEnabled() for box in page.boxes.values()))
        self.assertFalse(page.remove.isEnabled())
        page.enable_gop.click()
        self.assertEqual(doc.mac.value, mac.ENABLE_GOP)
        self.assertFalse(page.enable_gop.isEnabled())
        page.remove.click()
        self.assertFalse(doc.changes())

    def test_driver_of_another_card_needs_confirmation(self) -> None:
        doc, page = self.open(HD7970)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'mac.rom'
            path.write_bytes(apple(0xbc00))
            for answer, expected in ((QMessageBox.Cancel, 0), (QMessageBox.Ok, 1)):
                with patch('radeation_qt.tweaks.QFileDialog.getOpenFileName', return_value=(str(path), '')), \
                        patch('radeation_qt.tweaks.QMessageBox.question', return_value=answer) as question:
                    page.from_rom.click()
                self.assertIn('1002:1234', question.call_args.args[2])
                self.assertEqual(len(doc.changes()), expected)
        self.assertIn('Apple driver', page.current.text())
        self.assertTrue(page.enable_gop.isHidden())


if __name__ == '__main__':
    unittest.main()
