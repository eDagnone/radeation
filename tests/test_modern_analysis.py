"""One command analysis serves every ROM whose analyzed bytes are the same."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from radeation_cli.atombios import decompile as atom_decompile
from radeation_cli import modern
from radeation_cli.binary import Image

BIOS = Path(__file__).resolve().parents[1] / 'bios'
NAVI10 = 'RX5700XT.Dicasver.8192.230213.rom'
ROMS = (NAVI10, 'RX6700XT.Biostar.12288.210125.rom', 'RX7700XT.XFX.12288.230801.rom',
        'RX9070XT.PowerColor.16384.250813.rom', 'RXVega64.AMD.8192.170320.rom')


def export(data: bytes, *, fresh: bool = False) -> str:
    if fresh:
        modern._analyze.cache_clear()
    return json.dumps(modern.export_document(data))


class ModernAnalysisTests(unittest.TestCase):
    def test_analysis_depends_only_on_its_recorded_bytes(self) -> None:
        def analyze(image: Image) -> tuple:
            modern._analyze.cache_clear()
            program, reads = modern._analyze(image, dict(data_block=0, reg_block=0, fb_base=0))
            self.assertEqual([read.key for read in reads], list(program.meaning.to_dict()['rom_reads']))
            return (program.coverage, [(f.table_index, f.limitations) for f in program.meaning.functions],
                    [(read.key, read.raw, read.containers) for read in reads])

        for name in ROMS:
            with self.subTest(rom=name):
                image = modern._instances((BIOS / name).read_bytes())[0][1]
                expected = analyze(image)
                (_, _, dependencies, _, _), = modern._analyses
                # A read that was not recorded would now return the complement of its byte.
                other = bytearray(byte ^ 0xff for byte in image.data)
                for start, raw in dependencies:
                    other[start:start + len(raw)] = raw
                self.assertEqual(analyze(Image(bytes(other))), expected)

    def test_edits_share_the_analysis_unless_they_change_its_bytes(self) -> None:
        data = (BIOS / NAVI10).read_bytes()
        document = modern.export_document(data)
        unread = next(f for f in document['fields'] if f['editable'])
        read = next(r for r in document['roms'][0]['decompiler']['rom_reads'] if r['purpose'] == 'rom_read32le')
        for offset, analyses in (unread['offset'], 0), (read['offset'], 1):
            with self.subTest(offset=offset):
                edited = bytearray(data)
                edited[offset] ^= 1
                export(data, fresh=True)
                with patch.object(atom_decompile, 'decompile_rom', wraps=atom_decompile.decompile_rom) as decompile:
                    shared = export(bytes(edited))
                self.assertEqual(decompile.call_count, analyses)
                self.assertEqual(shared, export(bytes(edited), fresh=True))

    def test_analysis_is_not_shared_between_entry_contexts(self) -> None:
        data = (BIOS / 'RXVega64.AMD.8192.170320.rom').read_bytes()
        expected = export(data, fresh=True)
        modern._analyze.cache_clear()
        modern._analyze(modern._instances(data)[0][1], {})
        self.assertEqual(export(data), expected)

    def test_identical_requires_identical_json(self) -> None:
        document = dict(a=[1, 'x', None, True, 1.5], b=dict(c=[]))
        self.assertTrue(modern._identical(document, json.loads(json.dumps(document))))
        for a, b in (1, True), (1, 1.0), (0.0, -0.0), ((1,), [1]), ([1], [1, 2]), (dict(a=1), dict(b=1)), ('1', 1):
            with self.subTest(a=a, b=b):
                self.assertFalse(modern._identical([a], [b]))


if __name__ == '__main__':
    unittest.main()
