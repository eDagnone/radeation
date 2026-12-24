import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from radeation_cli import atom_decompile, modern
from radeation_cli.atom_meaning import analyze_meaning, analyze_rom_reads
from radeation_cli.binary import Image

BIOS = Path(__file__).resolve().parents[1] / 'bios'
ROMS = ('RX5700XT.Dicasver.8192.230213.rom', 'RX6700XT.Biostar.12288.210125.rom',
        'RX7700XT.XFX.12288.230801.rom', 'RX9070XT.PowerColor.16384.250813.rom', 'RXVega64.AMD.8192.170320.rom')
NAVI10 = ROMS[0]


def images(name: str) -> list[Image]:
    distinct = {image.data: image for _, image, _ in modern._instances((BIOS / name).read_bytes())}
    return list(distinct.values())


def fresh(image: Image) -> modern._Analysis:
    modern._analyze.cache_clear()
    return modern._analyze(image)


def facts(analysis: modern._Analysis) -> tuple:
    """Everything an export takes from an analysis. The export supplies the ROM hash itself."""
    reads = [(r.key, r.source, r.rom_offset, r.size, r.raw, r.value, r.containers, r.purpose, r.claim)
             for r in analysis.reads]
    return analysis.bytecode_complete, analysis.coverage, analysis.functions, reads


class ModernAnalysisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(modern._analyze.cache_clear)

    def test_analysis_depends_only_on_its_recorded_bytes(self) -> None:
        for name in ROMS:
            for image in images(name):
                with self.subTest(rom=name):
                    expected = fresh(image)
                    used = {i for offset, raw in expected.dependencies for i in range(offset, offset + len(raw))}
                    # A read that was not recorded would now return the complement of its byte.
                    other = Image(bytes(b if i in used else b ^ 0xff for i, b in enumerate(image.data)))
                    self.assertTrue(expected.covers(other.data))
                    actual = fresh(other)
                    self.assertIsNot(actual, expected)
                    self.assertEqual(facts(actual), facts(expected))
                    self.assertEqual(actual.dependencies, expected.dependencies)

    def test_changed_dependency_or_size_is_analyzed_again(self) -> None:
        image, = images(NAVI10)
        analysis = fresh(image)
        self.assertTrue(analysis.covers(image.data))
        self.assertFalse(analysis.covers(image.data + b'\0'))
        self.assertFalse(analysis.covers(image.data[:-1]))
        for offset, raw in analysis.dependencies:
            for position in {offset, offset + len(raw) - 1}:
                changed = bytearray(image.data)
                changed[position] ^= 1
                self.assertFalse(analysis.covers(bytes(changed)), hex(position))

    def test_edited_rom_shares_the_analysis_and_exports_the_same_document(self) -> None:
        data = (BIOS / NAVI10).read_bytes()
        document = modern.export_document(data)
        field = next(f for f in document['fields'] if f['path'].endswith('/smc_pptable/SocketPowerLimitAc/0'))
        edited = copy.deepcopy(document)
        next(f for f in edited['fields'] if f['path'] == field['path'])['value'] += 1
        for policy in edited['powerplay']:
            for section in policy['sections'].values():
                for record in section['records']:
                    for nested in record['fields'].values():
                        if nested['path'] == field['path']:
                            nested['value'] = field['value'] + 1
        output = modern.import_document(edited, baseline=document)
        self.assertNotEqual(output, data)
        with patch.object(atom_decompile, 'decompile_rom', wraps=atom_decompile.decompile_rom) as decompile:
            shared = modern.export_document(output)
            self.assertEqual(decompile.call_count, 0)
            modern._analyze.cache_clear()
            self.assertEqual(json.dumps(shared), json.dumps(modern.export_document(output)))
            self.assertEqual(decompile.call_count, 1)
        # The reads name the exported ROM, not the one that was analyzed first.
        digest = hashlib.sha256(output[:shared['roms'][0]['size']]).hexdigest()
        self.assertEqual({r['source_sha256'] for r in shared['roms'][0]['decompiler']['rom_reads']}, {digest})

    def test_edited_rom_read_is_not_reused(self) -> None:
        data = (BIOS / NAVI10).read_bytes()
        modern._analyze.cache_clear()
        read = next(r for r in modern.export_document(data)['roms'][0]['decompiler']['rom_reads']
                    if r['purpose'] == 'rom_read32le')
        changed = bytearray(data)
        changed[read['offset']] ^= 1
        shared = modern.export_document(bytes(changed))
        modern._analyze.cache_clear()
        self.assertEqual(json.dumps(shared), json.dumps(modern.export_document(bytes(changed))))
        self.assertIn(read['value'] ^ 1, [r['value'] for r in shared['roms'][0]['decompiler']['rom_reads']])

    def test_rom_read_analysis_agrees_with_the_full_meaning(self) -> None:
        for name in ROMS:
            for image in images(name):
                with self.subTest(rom=name):
                    program = atom_decompile.decompile_rom(image.data)
                    options = dict(rom=image.data, max_steps=100, entry_context=modern._ENTRY_CONTEXT)
                    actual, meaning = analyze_rom_reads(program, **options), analyze_meaning(program, **options)
                    self.assertEqual([r.key for r in actual.reads], list(meaning.to_dict()['rom_reads']))
                    self.assertEqual(actual.functions, tuple((f.table_index, tuple(f.limitations)) for f in meaning.functions))
                    self.assertTrue(all(f.complete == (not f.limitations) for f in meaning.functions))

    def test_identical_documents_have_identical_json(self) -> None:
        document = dict(a=[1, 'x', None, True, 1.5], b=dict(c=[]))
        self.assertTrue(modern._identical(document, json.loads(json.dumps(document))))
        for a, b in [(1, True), (1, 1.0), (0, False), (0.0, -0.0), ((1,), [1]), ({1: 2}, {'1': 2}), ([1], [1, 2]),
                     (dict(a=1), dict(b=1)), (dict(a=None), dict(b=None)), (float('nan'), 1.0), ('1', 1), (b'', '')]:
            with self.subTest(a=a, b=b):
                self.assertFalse(modern._identical(dict(v=a), dict(v=b)))
                self.assertFalse(modern._identical(dict(v=b), dict(v=a)))


if __name__ == '__main__':
    unittest.main()
