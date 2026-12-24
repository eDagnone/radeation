import hashlib
from pathlib import Path
import unittest

from radeation_cli.atom_disasm import decode_instruction, disassemble_table, disassemble_rom
from radeation_cli.binary import BiosError


def table(body: bytes) -> bytes:
    return (len(body) + 6).to_bytes(2, 'little') + b'\x01\x01\x00\x00' + body


class AtomDisassemblyTests(unittest.TestCase):
    def test_conditional_branch_decodes_both_paths_and_backward_loop(self) -> None:
        # At +6 branch to +12, fall through to +9; +9 loops to +6.
        result = disassemble_table(table(bytes.fromhex('44 0c00 43 0600 5b')))
        self.assertFalse(result['errors'])
        self.assertEqual([i['offset'] for i in result['instructions']], [6, 9, 12])
        self.assertEqual(result['instructions'][0]['successors'], [12, 9])

    def test_switch_targets_and_default_are_relative_to_header(self) -> None:
        # SWITCH byte PS[0], case 7 -> +16; default EOT is at +15.
        result = disassemble_table(table(bytes.fromhex('42 21 00 63 07 1000 5a5a 5b 5b')))
        self.assertFalse(result['errors'])
        self.assertEqual(result['instructions'][0]['cases'], [dict(value=7, target=16)])
        self.assertEqual(result['instructions'][0]['successors'], [16, 15])

    def test_embedded_data_is_skipped_not_decoded_as_instructions(self) -> None:
        result = disassemble_table(table(bytes.fromhex('7a 0300 00ff53 5b')))
        self.assertFalse(result['errors'])
        self.assertEqual([i['name'] for i in result['instructions']], ['PROCESS_DS', 'EOT'])

    def test_eot_preserves_trailing_data_as_uncovered(self) -> None:
        result = disassemble_table(table(bytes.fromhex('5b 00ff53')))
        self.assertTrue(result['reachable_decode_complete'])
        self.assertEqual(result['uncovered_ranges'], [dict(offset=7, size=3, raw='00ff53')])

    def test_unsupported_opcode_stops_without_guessing(self) -> None:
        result = disassemble_table(table(bytes.fromhex('53 5b')))
        self.assertFalse(result['reachable_decode_complete'])
        self.assertEqual(result['instructions'], [])
        self.assertIn('unsupported opcode', result['errors'][0]['reason'])

    def test_jump_outside_body_and_into_operand_fail(self) -> None:
        for body in ('43 ffff', '43 0700', '44 0700 5b'):
            with self.subTest(body=body):
                self.assertTrue(disassemble_table(table(bytes.fromhex(body)))['errors'])

    def test_truncated_operands_switch_and_payload_fail(self) -> None:
        for body in ('01 05 0010 00', '42 21 00 63 07', '7a ffff'):
            with self.subTest(body=body):
                self.assertTrue(disassemble_table(table(bytes.fromhex(body)))['errors'])

    def test_source_and_destination_alignment_and_mask(self) -> None:
        # MASK REG[0x170].byte1 with 0xe3, then OR 8.
        instruction = decode_instruction(table(bytes.fromhex('5c 65 7001 e3 08')), 6)
        self.assertEqual(instruction['name'], 'MASK')
        self.assertEqual([(o['space'], o['value'], o['bits'], o['low'])
                          for o in instruction['operands']],
                         [('REG', 0x170, 8, 8), ('IMM', 0xe3, 8, 0), ('IMM', 8, 8, 0)])

    def test_clear_and_old_shift_use_source_alignment_not_destination_bits(self) -> None:
        for body in ('54 d8 7001', '13 d8 7001 03'):
            instruction = decode_instruction(table(bytes.fromhex(body)), 6)
            self.assertEqual(instruction['operands'][0]['low'], 16)
            self.assertEqual(instruction['operands'][0]['bits'], 16)

    def test_indirect_data_and_extended_math_encodings(self) -> None:
        instruction = decode_instruction(table(bytes.fromhex('7b 14 02 3412')), 6)
        self.assertEqual(instruction['name'], 'MUL32')
        self.assertEqual(instruction['size'], 5)
        self.assertEqual(instruction['operands'][1]['space'], 'ID')
        self.assertEqual(instruction['operands'][1]['value'], 0x1234)
        self.assertEqual(instruction['operands'][1]['low'], 8)

    def test_r9_fixtures_decode_without_changing_rom(self) -> None:
        root = Path(__file__).resolve().parents[1] / 'bios'
        for name in ('R9290X.Asus.4096.140805.rom', 'R9285.Gigabyte.2048.F4.rom',
                     'R9280X.Sapphire.3072.140727.rom'):
            with self.subTest(rom=name):
                raw = (root / name).read_bytes()
                original_hash = hashlib.sha256(raw).hexdigest()
                report = disassemble_rom(raw)
                self.assertEqual(report['source_sha256'], original_hash)
                self.assertFalse([e for t in report['tables'] for e in t['errors']])
                for t in report['tables']:
                    instructions = t['instructions']
                    starts = {i['offset'] for i in instructions}
                    for i in instructions:
                        self.assertTrue(set(i['successors']) <= starts)
                        p = i['rom_offset']
                        self.assertEqual(bytes.fromhex(i['raw']), raw[p:p + i['size']])
                if 'R9280X' not in name:
                    fan = next(t for t in report['tables'] if t['table']['index'] == 57)
                    self.assertEqual([i['name'] for i in fan['instructions']], ['EOT'])
                self.assertEqual(hashlib.sha256((root / name).read_bytes()).hexdigest(), original_hash)

    def test_missing_command_table_rejected(self) -> None:
        path = Path(__file__).resolve().parents[1] / 'bios/R9290X.Asus.4096.140805.rom'
        with self.assertRaisesRegex(BiosError, 'absent'):
            disassemble_rom(path.read_bytes(), 999)


if __name__ == '__main__':
    unittest.main()
