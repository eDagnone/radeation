"""Whole-ROM compatibility-save regression."""
import datetime as dt
import hashlib
from pathlib import Path
import unittest

from radeation_cli import engine

ROOT = Path(__file__).resolve().parents[1]


class NativeCommandRepairTests(unittest.TestCase):
    def test_damaged_rom_compatibility_save_matches_original(self) -> None:
        data = (ROOT / 'bios/HD6770.172721.rom').read_bytes()
        document = engine.export_document(data)
        saved = engine.import_document(document, save_mode='atombios',
                                       timestamp=dt.datetime(2026, 11, 28, 16, 4, 12,
                                                             tzinfo=dt.timezone(dt.timedelta(hours=-5))))
        self.assertEqual(hashlib.sha256(saved).hexdigest(),
                         'ebae63b52136cf60de8cf6c828f622f1c6d45ef68447cce7736d4ddce59168f2')
        self.assertEqual(engine.import_document(engine.export_document(saved)), saved)

