import hashlib
import json
from pathlib import Path
import struct
import unittest
from collections.abc import Mapping
from typing import Any

from radeation_cli.atombios.symbolic import analyze_rom


def command(body: str | bytes, ws: int = 8, ps: int = 0) -> bytes:
    if isinstance(body, str):
        body = bytes.fromhex(body)
    return struct.pack('<HBBBB', len(body) + 6, 1, 1, ws, ps) + body


def rom(commands: Mapping[int, bytes], data_tables: Mapping[int, bytes] | None = None) -> bytes:
    data = bytearray(0x4000)
    data[:3] = b'\x55\xaa\x20'
    struct.pack_into('<H', data, 0x18, 0x80)
    data[0x80:0x84] = b'PCIR'
    struct.pack_into('<HH', data, 0x84, 0x1002, 0x67b0)
    struct.pack_into('<H', data, 0x48, 0xa0)
    struct.pack_into('<H', data, 0x90, len(data) // 512)
    struct.pack_into('<H', data, 0xa0, 36)
    data[0xa4:0xa8] = b'ATOM'
    struct.pack_into('<HH', data, 0xbe, 0x100, 0x200)
    struct.pack_into('<HBB', data, 0x100, 4 + 2 * (max(commands) + 1), 1, 1)
    data_tables = data_tables or {}
    struct.pack_into('<HBB', data, 0x200, 4 + 2 * (max(data_tables, default=0) + 1), 1, 1)
    offset = 0x400
    for master, tables in ((0x100, commands), (0x200, data_tables)):
        for index, raw in sorted(tables.items()):
            struct.pack_into('<H', data, master + 4 + 2 * index, offset)
            data[offset:offset + len(raw)] = raw
            offset += len(raw) + 16
    return bytes(data)


def writes(report: dict, domain: str = 'MMIO') -> list[dict]:
    return [e for e in report['effects'] if e['kind'] == 'write' and e['target']['domain'] == domain]


def parameter(report: dict, index: int) -> int | None:
    return report['end_state']['parameters'][str(index)]['constant']


class AtomSymbolicTests(unittest.TestCase):
    def run_body(self, body: str | bytes, **kwargs: Any) -> dict:
        return analyze_rom(rom({0: command(body)}), 0, **kwargs)

    def test_known_move_reg_zero_transform_and_volatile_rmw(self) -> None:
        result = self.run_body('01 05 0000 03000000 01 05 1000 ff000000 07 05 1000 ffffff0f 5b')
        self.assertTrue(result['complete'], result['errors'])
        effects = writes(result)
        self.assertEqual(effects[0]['value']['constant'], 12)
        self.assertEqual(effects[1]['value']['constant'], 255)
        self.assertIsNone(effects[2]['value']['constant'])
        self.assertEqual(effects[2]['value']['known_mask'], 0xf0000000)
        self.assertTrue(all(e['may_execute'] for e in effects))

    def test_unknown_branch_join_different_and_same_values(self) -> None:
        # Fresh entry EQ is unknown. Both paths join at PS[1] = PS[0].
        for alternate, expected in ((7, 7), (6, None)):
            body = bytes.fromhex('44 1300 02 05 00 07000000 43 1a00 02 05 00') + struct.pack('<I', alternate) + bytes.fromhex('02 01 01 00 5b')
            result = self.run_body(body)
            self.assertTrue(result['complete'], result['errors'])
            self.assertEqual(parameter(result, 1), expected)
            if expected is None:
                self.assertEqual(result['end_state']['parameters']['1']['known_mask'], 0xfffffffe)

    def test_calls_shift_parameters_isolate_workspace_and_preserve_context(self) -> None:
        caller = command('03 05 00 09000000 02 05 01 03000000 52 01 02 02 02 00 01 05 0100 aa000000 5b', ps=4)
        child = command('03 05 00 05000000 2c 05 00 04000000 3a 2000 5b')
        result = analyze_rom(rom({0: caller, 1: child}), 0)
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(parameter(result, 1), 7)
        self.assertEqual(parameter(result, 2), 9)
        self.assertEqual(writes(result)[0]['target']['address']['constant'], 0x21)
        self.assertEqual(result['end_state']['context']['reg_block']['constant'], 0x20)

    def test_clear_old_shift_and_shl_full_dword_semantics(self) -> None:
        result = self.run_body('02 05 00 78563412 55 d8 00 14 d8 00 01 6e 6d 00 08 5b')
        # CLEAR upper word; old left-shift upper word preserves lower word.
        # SHL reads full 0x5678, shifts to 0x567800 and replaces byte1 with 0x78.
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(parameter(result, 0), 0x7878)

    def test_mul32_div32_linux_high_quotient_semantics(self) -> None:
        result = self.run_body('02 05 00 ffffffff 7b 05 00 02000000 02 02 01 40 02 02 02 41 7d 05 00 02000000 02 02 03 40 02 02 04 41 5b')
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual([parameter(result, i) for i in (1, 2, 3, 4)], [0xfffffffe, 1, 0xffffffff, 0])

    def test_iio_physical_transfers_and_explicit_selector_latch_profile(self) -> None:
        # Port5 read/write methods preserve upper selector bits and replace low16.
        methods = bytes.fromhex('01 05 02 8200 06 100000 03 8200 02 8300 09 0000 01 85 02 8200 06 100000 03 8200 08 200000 03 8300 09 0000')
        iio = struct.pack('<HBB', len(methods) + 4, 1, 1) + methods
        body = command('01 05 8200 040250c0 37 0500 01 05 a401 09005100 5b')
        profile = {'indirect_pairs': [{'index': 0x82, 'data': 0x83, 'domain': 'SMC'}]}
        result = analyze_rom(rom({0: body}, {23: iio}), 0, register_profile=profile)
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(writes(result, 'SMC')[0]['target']['address']['constant'], 0xc05001a4)
        self.assertEqual(writes(result, 'SMC')[0]['value']['constant'], 0x510009)
        generic = analyze_rom(rom({0: body}, {23: iio}), 0)
        self.assertFalse(writes(generic, 'SMC'))
        self.assertTrue(writes(generic, 'MMIO'))

    def test_local_loop_effect_is_widened_and_terminates_analysis(self) -> None:
        result = self.run_body('02 05 00 00000000 01 01 1000 00 2c 05 00 01000000 3d 05 00 03000000 45 0d00 5b')
        self.assertTrue(result['complete'], result['errors'])
        self.assertLess(result['steps'], 200)
        self.assertIsNone(writes(result)[0]['value']['constant'])
        self.assertEqual(len(writes(result)), 1)

    def test_malformed_bytecode_and_bounds_stop_paths(self) -> None:
        for body in ('53 01 05 1000 01000000 5b', '01 05 1000 00', '43 ffff', '03 05 20 01000000 01 05 1000 01000000 5b', '66 00 02 04 00 ffff 5b', '66 64 5b', '52 64 5b'):
            with self.subTest(body=body):
                result = self.run_body(body)
                self.assertFalse(result['complete'])
                self.assertFalse(writes(result))
        limited = self.run_body('5a 5a 5b', max_steps=1)
        self.assertFalse(limited['complete'])
        self.assertIn('step bound', limited['errors'][0]['reason'])

    def test_real_r9290x_rom_is_unchanged_and_both_entries_analyze(self) -> None:
        path = Path(__file__).resolve().parents[1] / 'bios/R9290X.Asus.4096.140805.rom'
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        for entry in (71, 0):
            with self.subTest(entry=entry):
                result = analyze_rom(data, entry)
                self.assertTrue(result['complete'], result['errors'])
                self.assertTrue(writes(result))
                self.assertEqual(result['source_sha256'], digest)
                self.assertTrue(all(e['may_execute'] for e in result['effects']))
                json.dumps(result)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)


if __name__ == '__main__':
    unittest.main()
