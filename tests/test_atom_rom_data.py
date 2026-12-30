from dataclasses import asdict
import hashlib
from pathlib import Path
import time
import unittest
from typing import Any

from radeation_cli.atombios.decompile import decompile_rom, lift_table, render_function, render_program
from radeation_cli.atombios.ir import Function, Program
from radeation_cli.atombios.meaning import FunctionSummary, Meaning, ValueFact, analyze_meaning


ROM = Path(__file__).resolve().parents[1] / 'bios/R9290X.Asus.4096.140805.rom'


def table(body: str, index: int = 0, offset: int = 0x100, ps: int = 0) -> tuple[bytes, Function]:
    body = bytes.fromhex(body)
    raw = (len(body) + 6).to_bytes(2, 'little') + bytes((1, 1, 8, ps)) + body
    return raw, lift_table(raw, dict(index=index, offset=offset, size=len(raw),
                                    format=1, revision=1), present_tables={0, 1})


def explain(rom: bytes, *functions: Function, **kwargs: Any) -> Meaning:
    program = Program(hashlib.sha256(rom).hexdigest(), list(functions), [], [], [], {})
    return analyze_meaning(program, rom=rom, **kwargs)


def output(summary: FunctionSummary, name: str = 'PS[0]') -> ValueFact | None:
    return next(a.output for a in summary.accesses if a.location == name)


class ClassificationTests(unittest.TestCase):

    def test_complete_frames_and_unknown_suffix(self) -> None:
        raw, f = table('5b 7a 0200 1122 7a 0000 ff')
        self.assertEqual([s['size'] for s in f.classified_spans], [5, 3])
        self.assertEqual(f.unknown_spans[0]['raw'], 'ff')
        self.assertEqual(f.coverage['classified_data_bytes'], 8)
        self.assertEqual(f.coverage['source_instructions'], 1)
        for span in f.classified_spans:
            self.assertEqual(bytes.fromhex(span['raw']), raw[span['offset']:span['offset'] + span['size']])
            self.assertEqual(span['rom_offset'], 0x100 + span['offset'])
            self.assertEqual(span['payload']['classification'], 'unknown')
            self.assertEqual(span['confidence'], 'structural')
            self.assertFalse(span['reachable'])
        self.assertEqual(f.classified_spans[1]['payload']['size'], 0)

    def test_truncated_and_unanchored_candidates_remain_unknown(self) -> None:
        for tail in ('7a', '7a 02', '7a 0200 11', '7b 0000', 'ff 7a 0000'):
            with self.subTest(tail=tail):
                _, f = table('5b ' + tail)
                self.assertEqual(f.classified_spans, [])
                self.assertEqual(f.unknown_spans[0]['raw'], bytes.fromhex(tail).hex())

    def test_frame_cannot_extend_into_reachable_instruction(self) -> None:
        _, f = table('43 0c00 7a 0100 5b')
        self.assertEqual(f.classified_spans, [])
        self.assertEqual(f.unknown_spans[0]['raw'], '7a0100')
        self.assertTrue(f.complete)

    def test_patch_stamp(self) -> None:
        _, f = table('5b fd 41535553 0c 05 d407')
        span, = f.classified_spans
        self.assertEqual((span['classification'], span['stamp']), ('patch_stamp', dict(tag='ASUS', date='2004-05-12')))
        for wrong in ('fd 41535553 0c 0d d407', 'fd 41530053 0c 05 d407'):
            self.assertEqual(table('5b ' + wrong)[1].classified_spans, [])

    def test_frame_whose_length_is_the_table_size(self) -> None:
        _, f = table('5b 7a 0c00 aabb')
        span, = f.classified_spans
        self.assertEqual((span['classification'], span['payload']['raw']), ('process_ds_tail', 'aabb'))

    def test_unreachable_code_must_decode_and_branch_to_instructions(self) -> None:
        _, f = table('5b 02050002000000 5b')
        span, = f.classified_spans
        self.assertEqual(span['classification'], 'unreachable_code')
        self.assertEqual([i['name'] for i in span['instructions']], ['MOVE', 'EOT'])
        self.assertEqual((f.coverage['unreachable_code_bytes'], f.coverage['classified_data_bytes']), (8, 0))
        self.assertIn('unreachable', render_function(f))
        _, f = table('5b 440800 5b')  # Jumps into itself.
        self.assertEqual((f.classified_spans, f.unknown_spans[0]['raw']), ([], '4408005b'))

    def test_long_chain_of_bad_jumps_is_unknown(self) -> None:
        # EOT, then jumps that each need the next one. The last leaves the table, which invalidates one jump per pass.
        count = 2000
        targets = [*range(10, 7 + 3 * count, 3), 0xfff0]
        body = b'\x5b' + b''.join(b'\x43' + target.to_bytes(2, 'little') for target in targets)
        raw = (len(body) + 6).to_bytes(2, 'little') + bytes((1, 1, 0, 0)) + body
        started = time.monotonic()
        function = lift_table(raw, dict(index=0, offset=0x1000, size=len(raw), format=1, revision=1))
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(function.coverage['unknown_bytes'], 3 * count)


class RomReadTests(unittest.TestCase):
    def test_full_read_extraction_and_arithmetic_keep_evidence(self) -> None:
        # Read a byte from ID, then add 2. The read still consumes a full dword.
        _, f = table('02 05 00 00000000 66 00 02 24 00 2000 2c 05 00 02000000 5b')
        rom = bytes(32) + bytes.fromhex('12345678')
        m = explain(rom, f)
        value = output(m.functions[0])
        self.assertEqual(value.integer, 0x14)
        self.assertEqual(len(value.rom_reads), 1)
        read = value.rom_reads[0]
        self.assertEqual((read.rom_offset, read.size, read.raw, read.value), (32, 4, '12345678', 0x78563412))
        self.assertEqual(read.source.table_offset, 15)
        doc = m.to_dict()
        key = doc['functions'][0]['accesses'][0]['output']['rom_reads'][0]
        self.assertEqual(doc['rom_reads'][key]['source_sha256'], hashlib.sha256(rom).hexdigest())
        self.assertIn(doc['rom_reads'][key]['source'], doc['sources'])

    def test_unknown_address_absent_rom_and_out_of_bounds_never_read(self) -> None:
        _, inherited = table('02 04 00 2000 5b')
        rom = bytes(36)
        m = explain(rom, inherited)
        self.assertIsNone(output(m.functions[0]).integer)
        self.assertFalse(m.functions[0].rom_reads)
        _, f = table('66 00 02 24 00 2000 5b')
        for rom in (bytes(32), bytes(33), bytes(34), bytes(35)):
            with self.subTest(length=len(rom)):
                m = explain(rom, f)
                self.assertIsNone(output(m.functions[0]).integer)
                self.assertFalse(m.functions[0].rom_reads)
        program = Program('synthetic', [f], [], [], [], {})
        m = analyze_meaning(program)
        self.assertIsNone(output(m.functions[0]).integer)
        self.assertIsNone(m.source_sha256)

    def test_raw_directory_slot_and_table_local_base(self) -> None:
        _, f = table('66 04 02 04 00 0000 5b')
        rom = bytearray(512)
        rom[0x48:0x4a] = (0x80).to_bytes(2, 'little')
        rom[0xa0:0xa2] = (0xc0).to_bytes(2, 'little')
        rom[0xcc:0xce] = (0x180).to_bytes(2, 'little')
        rom[0x180:0x184] = bytes.fromhex('12345678')
        value = output(explain(rom, f).functions[0])
        self.assertEqual(value.integer, 0x78563412)
        self.assertEqual([(r.rom_offset, r.size) for r in value.rom_reads], [(0x48, 2), (0xa0, 2), (0xcc, 2), (0x180, 4)])
        # Directory length is zero, but Linux reads the raw slot. An absent slot is zero.
        rom[0xcc:0xce] = bytes(2)
        rom[:4] = b'\x07\0\0\0'
        self.assertEqual(output(explain(rom, f).functions[0]).integer, 7)
        _, local = table('66 ff 02 04 00 0000 5b', offset=0x180)
        self.assertEqual(output(explain(rom, local).functions[0]).integer, 0x78563412)

    def test_real_rom_classification_and_ir_invariance(self) -> None:
        raw = ROM.read_bytes()
        plain = decompile_rom(raw)
        explained = decompile_rom(raw, explain=True)
        self.assertEqual([asdict(f.blocks[0]) for f in plain.functions],
                         [asdict(f.blocks[0]) for f in explained.functions])
        self.assertEqual(plain.coverage['source_instructions'], 3460)
        self.assertEqual(plain.coverage['classified_data_bytes'], 1993)
        self.assertEqual(plain.coverage['unknown_bytes'], 0)
        self.assertEqual(plain.coverage['undecoded_payload_bytes'], 1942)
        spans = [s for f in plain.functions for s in f.classified_spans if not s['reachable']]
        self.assertEqual(len(spans), 17)
        self.assertTrue(explained.meaning.to_dict()['rom_reads'])
        self.assertIn('ROM read source SHA256', render_program(explained))


if __name__ == '__main__':
    unittest.main()
