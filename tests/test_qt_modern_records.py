"""Modern record views preserve policy identity without implying graph semantics."""
import json
from pathlib import Path
import tempfile
import unittest

from radeation_cli import engine
from radeation_qt.document import EditorDocument

ROOT = Path(__file__).resolve().parents[1]
NAMES = ('RXVega64.AMD.8192.170320', 'RX5700XT.Dicasver.8192.230213',
         'RX6700XT.Biostar.12288.210125', 'RX7700XT.XFX.12288.230801',
         'RX9070XT.PowerColor.16384.250813')


class ModernRecordDocumentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sources = {name: (ROOT / 'bios' / (name + '.rom')).read_bytes() for name in NAMES}
        cls.exports = {name: engine.export_document(data) for name, data in cls.sources.items()}

    def test_existing_exports_import_and_gain_sections_without_changing_source(self) -> None:
        for name in NAMES:
            historical = ROOT / 'bios/json' / (name + '.json')
            for omit_sections in (False, True):
                with (self.subTest(sample=name, omit_sections=omit_sections),
                      tempfile.TemporaryDirectory() as folder):
                    old = json.loads(historical.read_text())
                    source = historical
                    if omit_sections:
                        for policy in old['powerplay']:
                            policy.pop('sections', None)
                        source = Path(folder) / 'without-sections.json'
                        source.write_text(json.dumps(old))
                    self.assertEqual(engine.import_document(old), self.sources[name])
                    doc = EditorDocument(old, source)
                    self.assertEqual(doc.data, self.exports[name])
                    output = Path(folder) / 'normalized.json'
                    rom = Path(folder) / 'unchanged.rom'
                    doc.save(output)
                    doc.save(rom, rom=True)
                    self.assertEqual(rom.read_bytes(), self.sources[name])
                    self.assertEqual(EditorDocument.load(output).values(), doc.values())
                    self.assertFalse(doc.dirty)
