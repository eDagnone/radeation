from dataclasses import asdict
import hashlib
from pathlib import Path
import unittest
from typing import Any

from radeation_cli.atom_decompile import decompile_rom, lift_table, render_program
from radeation_cli.atom_disasm import disassemble_rom, format_listing
from radeation_cli.atom_ir import Function, Program
from radeation_cli.atom_meaning import FunctionSummary, Meaning, ValueFact, analyze_meaning
from radeation_cli.atom_rom_data import classify_spans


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
    def test_disassembly_exports_classification_without_decoding_more_code(self) -> None:
        report = disassemble_rom(ROM.read_bytes(), 57)
        record = report['tables'][0]
        self.assertEqual(len(record['instructions']), 1)
        self.assertEqual(record['classified_spans'][0]['size'], 3)
        self.assertEqual(record['classified_spans'][0]['table_index'], 57)
        self.assertEqual(record['unknown_ranges'], [])
        self.assertIn('payload meaning unknown', format_listing(report))

    def test_declared_ranges_cannot_invent_bytes_or_duplicate_frames(self) -> None:
        metadata = dict(index=1, offset=100)
        report = dict(instructions=[], uncovered_ranges=[dict(offset=6, size=3)])
        classified, unknown = classify_spans(bytes(6) + b'\x7a', metadata, report)
        self.assertFalse(classified)
        self.assertEqual([(s['size'], s['raw']) for s in unknown], [(1, '7a')])
        report['uncovered_ranges'] *= 2
        classified, unknown = classify_spans(bytes(6) + bytes.fromhex('7a0000'), metadata, report)
        self.assertEqual(len(classified), 1)
        self.assertEqual(classified[0]['raw'], '7a0000')
        self.assertFalse(unknown)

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

    def test_reachable_frame_does_not_increase_unknown_classification_count(self) -> None:
        _, f = table('7a 0200 1122 5b')
        self.assertEqual(f.coverage['source_instructions'], 2)
        self.assertEqual(f.coverage['classified_data_bytes'], 0)
        self.assertEqual(f.coverage['embedded_data_bytes'], 2)
        self.assertTrue(f.classified_spans[0]['reachable'])
        self.assertEqual(f.unknown_spans, [])

    def test_alias_coverage_counts_physical_bytes_once(self) -> None:
        raw, _ = table('5b 7a 0400 12345678')
        rom = bytearray(512)
        rom[:2] = b'\x55\xaa'
        rom[0x18:0x1a] = (0x60).to_bytes(2, 'little')
        rom[0x48:0x4a] = (0x80).to_bytes(2, 'little')
        rom[0x60:0x64] = b'PCIR'
        rom[0x70:0x72] = (len(rom) // 512).to_bytes(2, 'little')
        rom[0x80:0x82] = (36).to_bytes(2, 'little')
        rom[0x84:0x88] = b'ATOM'
        rom[0x9e:0xa0] = (0xc0).to_bytes(2, 'little')
        rom[0xc0:0xc8] = bytes.fromhex('08000101 0001 0001')
        rom[0x100:0x100 + len(raw)] = raw
        p = decompile_rom(bytes(rom))
        self.assertEqual(p.coverage['source_instructions'], 1)
        self.assertEqual(p.coverage['logical_table_instructions'], 2)
        self.assertEqual(p.coverage['classified_data_bytes'], 7)
        self.assertEqual(p.coverage['unknown_bytes'], 0)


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

    def test_hash_mismatch_is_rejected_and_new_program_reads_changed_bytes(self) -> None:
        _, f = table('66 00 02 04 00 2000 5b')
        old = bytes(32) + b'\x01\0\0\0'
        new = bytes(32) + b'\x02\0\0\0'
        p = Program(hashlib.sha256(old).hexdigest(), [f], [], [], [], {})
        with self.assertRaisesRegex(ValueError, 'SHA256'):
            analyze_meaning(p, rom=new)
        self.assertEqual(output(explain(old, f).functions[0]).integer, 1)
        self.assertEqual(output(explain(new, f).functions[0]).integer, 2)

    def test_calls_preserve_read_and_address_evidence(self) -> None:
        _, caller = table('66 00 52 01 2c 05 00 01000000 5b')
        _, child = table('02 04 00 2000 5b', index=1)
        rom = bytes(32) + b'\x09\0\0\0'
        m = explain(rom, caller, child)
        self.assertEqual(output(m.functions[0]).integer, 10)
        self.assertIsNone(output(m.functions[1]).integer)
        returned = dict(m.functions[0].calls[0].outputs)['PS[0]']
        self.assertEqual(returned.integer, 9)
        self.assertEqual(output(m.functions[0]).rom_reads, returned.rom_reads)
        self.assertEqual(returned.rom_reads[0].source.table_index, 1)
        self.assertEqual({s.table_index for s in output(m.functions[0]).provenance}, {0, 1})

    def test_branch_join_retains_read_provenance(self) -> None:
        _, f = table('66 00 44 1300 02 04 00 2000 43 1800 02 04 00 2400 5b')
        self.assertTrue(f.complete, f.errors)
        rom = bytes(32) + b'\x09\0\0\0\x09\0\0\0'
        value = output(explain(rom, f).functions[0])
        self.assertEqual(value.integer, 9)
        self.assertEqual({r.rom_offset for r in value.rom_reads}, {32, 36})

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

    def test_directory_pointer_bounds_do_not_create_constants(self) -> None:
        _, f = table('66 04 02 04 00 0000 5b')
        for length in (0x49, 0x60, 0x80):
            rom = bytearray(length)
            if length >= 0x4a:
                rom[0x48:0x4a] = (0xff).to_bytes(2, 'little')
            self.assertIsNone(output(explain(rom, f).functions[0]).integer)

    def test_reads_link_partial_overlaps_and_aliases(self) -> None:
        raw, f = table('66 00 02 04 00 0c01 5b 7a 0400 12345678')
        _, alias = table('66 00 02 04 00 0c01 5b 7a 0400 12345678', index=1)
        rom = bytearray(0x200)
        rom[0x100:0x100 + len(raw)] = raw
        m = explain(rom, f, alias)
        read = output(m.functions[0]).rom_reads[0]
        self.assertEqual(read.containers, ('t0+0xe', 't1+0xe'))
        self.assertEqual(read.rom_offset, 0x10c)
        self.assertEqual(len(m.to_dict()['classified_spans']), 2)

    def test_address_arithmetic_uses_the_lifted_unsigned_width(self) -> None:
        _, f = table('02 04 00 0100 5b')
        rom = bytearray(0x10004)
        rom[0x10000:] = b'\x17\0\0\0'
        m = explain(rom, f, entry_context={'data_block': 0xffff})
        self.assertEqual(output(m.functions[0]).integer, 23)
        self.assertEqual(output(m.functions[0]).rom_reads[0].rom_offset, 0x10000)

    def test_rom_evidence_survives_instruction_provenance_bound(self) -> None:
        _, f = table('66 00 02 04 00 2000 ' + '2c 05 00 01000000 ' * 30 + '5b')
        value = output(explain(bytes(32) + b'\x01\0\0\0', f).functions[0])
        self.assertEqual(value.integer, 31)
        self.assertEqual(len(value.provenance), 24)
        self.assertEqual(value.rom_reads[0].raw, '01000000')

    def test_hardware_and_scratch_reads_stay_unknown(self) -> None:
        _, f = table('66 00 02 00 00 2000 02 03 01 20 5b')
        m = explain(bytes(256), f)
        self.assertIsNone(output(m.functions[0]).integer)
        self.assertIsNone(output(m.functions[0], 'PS[1]').integer)
        self.assertFalse(m.functions[0].rom_reads)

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
