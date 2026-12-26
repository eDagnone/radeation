import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from radeation_cli import mac
from radeation_cli.__main__ import main
from radeation_qt.document import EditorDocument
from radeation_qt.tweaks import TweaksPage
from test_mac import BIOS, driver

FAN = 'pp/fan/0/PWMMin'
TDP = 'pp/powertune/0/TDP'


class TweaksPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def open(self, name: str) -> tuple[EditorDocument, TweaksPage]:
        document = EditorDocument.load(BIOS / name)
        return document, TweaksPage(document)

    def test_boxes(self) -> None:
        doc, page = self.open('RX580.Asus.8192.170328.rom')
        for tweak, box in page.boxes.items():
            box.click()
            self.assertEqual([name for name in page.boxes if page.boxes[name].isChecked()], [tweak])
            box.click()
            self.assertFalse(doc.changes())
        doc, page = self.open('RX580.Asus.8192.170328.rom')
        doc.set_values({FAN: 30})
        self.assertTrue(all(box.isChecked() for box in page.boxes.values()))
        page.boxes['maximum'].click()
        doc.set_values({FAN: 31})
        with tempfile.TemporaryDirectory() as folder:
            doc.save(Path(folder) / 'project.json')
            reopened = EditorDocument.load(Path(folder) / 'project.json')
        for document in (doc, reopened):
            document.set_values({TDP: 200})
            document.set_values({FAN: 32})
            self.assertEqual(document.by_key[TDP].value, 200)
            self.assertTrue(document.tweak_applied('spread') and document.tweak_applied('headroom'))
        for _ in range(4):
            doc.undo()
        doc.set_values({FAN: 33})
        self.assertTrue(page.boxes['maximum'].isChecked())

    def test_mac_driver(self) -> None:
        doc, page = self.open('RX580.Asus.8192.170328.rom')
        page.enable_gop.click()
        self.assertEqual([binding.key for binding, _, _ in doc.changes()], [mac.KEY])
        doc.set_values({FAN: 30})
        with tempfile.TemporaryDirectory() as folder:
            project, saved, imported = (Path(folder) / name for name in ('p.json', 'p.rom', 'cli.rom'))
            doc.save(project)
            doc.save(saved, rom=True)
            self.assertEqual(EditorDocument.load(project).build(), saved.read_bytes())
            self.assertEqual(main(['import', str(project), str(imported)]), 0)
            self.assertEqual(imported.read_bytes(), saved.read_bytes())
            reopened = EditorDocument.load(saved)
        TweaksPage(reopened).remove.click()
        self.assertEqual(mac.drivers(reopened.build()), [])
        page.remove.click()
        self.assertEqual(doc.by_key[mac.KEY].value, mac.SOURCE)

    def test_driver_from_a_file(self) -> None:
        doc, page = self.open('R9280X.Sapphire.3072.140727.rom')
        with patch('radeation_qt.tweaks.QMessageBox.warning') as warning:
            page.enable_gop.click()
        self.assertIn('KB free', warning.call_args.args[2])
        self.assertFalse(doc.changes())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'mac.rom'
            path.write_bytes(driver(0xbc00))
            with patch('radeation_qt.tweaks.QFileDialog.getOpenFileName', return_value=(str(path), '')):
                page.from_rom.click()
        self.assertEqual(page.status.text(), 'Mac driver: from a Mac ROM')


if __name__ == '__main__':
    unittest.main()
