import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from collections.abc import Mapping
from typing import Any

from radeation_cli.atom_symbolic import analyze_rom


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

    def test_field_annotations_preserve_partial_unknowns(self) -> None:
        profile = {'registers': {'MMIO': {'16': {'name': 'CONTROL', 'fields': [
            {'name': 'HIGH', 'mask': 0xf0000000, 'shift': 28},
            {'name': 'MIXED', 'mask': 0xff000000, 'shift': 24},
            {'name': 'UNKNOWN', 'mask': 0xff, 'shift': 0},
        ]}}}}
        result = self.run_body('07 05 1000 ffffff0f 5b', register_profile=profile)
        effect = writes(result)[0]
        self.assertEqual(effect['target']['name'], 'CONTROL')
        fields = {field['name']: field for field in effect['fields']}
        self.assertEqual(fields['HIGH']['value'], 0)
        self.assertEqual(fields['MIXED']['known_mask'], 0xf0)
        self.assertIsNone(fields['MIXED']['value'])
        self.assertNotIn('UNKNOWN', fields)

    def test_unknown_register_address_includes_possible_indirect_write(self) -> None:
        profile = {'indirect_pairs': [{'index': 0x82, 'data': 0x83, 'domain': 'SMC'}]}
        result = self.run_body('03 01 48 00 01 05 8300 07000000 5b', register_profile=profile)
        self.assertTrue(result['complete'], result['errors'])
        self.assertTrue(writes(result, 'MMIO'))
        indirect = writes(result, 'SMC')[0]
        self.assertIsNone(indirect['target']['address']['constant'])
        self.assertEqual(7 & indirect['value']['known_mask'], indirect['value']['known_value'])

    def test_special_mask_undefined_shifts_stop_before_write(self) -> None:
        for shift in (31, 32):
            result = self.run_body(f'03 05 43 {shift:02x}000000 01 02 1000 44 5b')
            self.assertFalse(result['complete'])
            self.assertFalse(writes(result))
            self.assertIn('mask shift', result['errors'][0]['reason'])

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

    def test_test_preserves_above_and_fresh_flags_are_unknown(self) -> None:
        result = self.run_body('02 05 00 02000000 3d 05 00 01000000 4b 05 00 00000000 5b')
        flags = result['end_state']['flags']
        self.assertEqual(flags, dict(equal=True, above=True))
        fresh = self.run_body('5b')
        self.assertEqual(fresh['end_state']['flags'], dict(equal=None, above=None))

    def test_calls_shift_parameters_isolate_workspace_and_preserve_context(self) -> None:
        caller = command('03 05 00 09000000 02 05 01 03000000 52 01 02 02 02 00 01 05 0100 aa000000 5b', ps=4)
        child = command('03 05 00 05000000 2c 05 00 04000000 3a 2000 5b')
        result = analyze_rom(rom({0: caller, 1: child}), 0)
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(parameter(result, 1), 7)
        self.assertEqual(parameter(result, 2), 9)
        self.assertEqual(writes(result)[0]['target']['address']['constant'], 0x21)
        self.assertEqual(result['end_state']['context']['reg_block']['constant'], 0x20)

    def test_special_workspace_truncation_masks_and_arithmetic_outputs(self) -> None:
        result = self.run_body('03 05 43 24000000 03 05 48 45230100 02 02 00 48 02 05 01 07000000 20 05 01 03000000 02 02 02 40 26 05 01 03000000 02 02 03 40 02 02 04 41 5b')
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(parameter(result, 0), 0x2345)
        self.assertEqual(parameter(result, 2), 21)
        self.assertEqual(parameter(result, 3), 2)
        self.assertEqual(parameter(result, 4), 1)
        self.assertEqual(result['end_state']['context']['shift']['constant'], 0x24)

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

    def test_constant_id_read(self) -> None:
        data = struct.pack('<HBBI', 8, 1, 1, 0x12345678)
        result = analyze_rom(rom({0: command('66 04 02 04 00 0400 5b')}, {4: data}), 0)
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(parameter(result, 0), 0x12345678)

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

    def test_iio_clear_set_and_attribute_transfers(self) -> None:
        methods = bytes.fromhex('01 85 04 0800 05 0408 07 040010 03 1000 09 0000')
        iio = struct.pack('<HBB', len(methods) + 4, 1, 1) + methods
        body = command('03 05 47 05000000 37 0500 01 05 0000 00000000 5b')
        result = analyze_rom(rom({0: body}, {23: iio}), 0)
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(writes(result)[0]['value']['constant'], 0xcdc5cf00)

    def test_conflicting_branch_flags_join_to_unknown(self) -> None:
        result = self.run_body('44 1300 3d 05 00 00000000 43 1a00 3d 05 00 01000000 5b', parameters={0: 0})
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(result['end_state']['flags'], dict(equal=None, above=False))

    def test_undefined_iio_stops_before_later_effect(self) -> None:
        result = self.run_body('37 0500 01 05 0400 07000000 37 0000 01 05 1000 01000000 5b')
        self.assertFalse(result['complete'])
        self.assertFalse(writes(result))
        self.assertIn('undefined IIO', result['errors'][0]['reason'])

    def test_local_loop_effect_is_widened_and_terminates_analysis(self) -> None:
        result = self.run_body('02 05 00 00000000 01 01 1000 00 2c 05 00 01000000 3d 05 00 03000000 45 0d00 5b')
        self.assertTrue(result['complete'], result['errors'])
        self.assertLess(result['steps'], 200)
        self.assertIsNone(writes(result)[0]['value']['constant'])
        self.assertEqual(len(writes(result)), 1)

    def test_unaligned_fb_base_reports_actual_dword_address(self) -> None:
        result = self.run_body('3b 05 01000000 04 05 00 07000000 02 03 01 00 5b')
        self.assertTrue(result['complete'], result['errors'])
        self.assertEqual(parameter(result, 1), 7)
        self.assertEqual(writes(result, 'FB')[0]['target']['address']['constant'], 0)

    def test_unknown_fb_write_invalidates_alias(self) -> None:
        result = self.run_body('04 05 00 07000000 3b 01 00 04 05 00 09000000 3b 05 00000000 02 03 01 00 5b')
        self.assertTrue(result['complete'], result['errors'])
        self.assertIsNone(parameter(result, 1))

    def test_malformed_bytecode_and_bounds_stop_paths(self) -> None:
        for body in ('53 01 05 1000 01000000 5b', '01 05 1000 00', '43 ffff', '03 05 20 01000000 01 05 1000 01000000 5b', '66 00 02 04 00 ffff 5b', '66 64 5b', '52 64 5b'):
            with self.subTest(body=body):
                result = self.run_body(body)
                self.assertFalse(result['complete'])
                self.assertFalse(writes(result))
        limited = self.run_body('5a 5a 5b', max_steps=1)
        self.assertFalse(limited['complete'])
        self.assertIn('step bound', limited['errors'][0]['reason'])

    def test_recursive_calls_hit_explicit_bound(self) -> None:
        result = self.run_body('52 00 5b')
        self.assertFalse(result['complete'])
        self.assertTrue(any('recursion' in e['reason'] for e in result['errors']))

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

    def test_cli_incomplete_exit_status_and_json(self) -> None:
        path = Path(__file__).resolve().parents[1] / 'bios/R9290X.Asus.4096.140805.rom'
        run = subprocess.run([sys.executable, '-m', 'radeation_cli.atom_symbolic', str(path), '--format', 'json', '--max-steps', '1'], capture_output=True, text=True)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertFalse(json.loads(run.stdout)['complete'])


if __name__ == '__main__':
    unittest.main()
