"""Behavior checks for the semantic IR, including volatile access multiplicity."""
from collections.abc import Iterable, Sequence
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

from radeation_cli.atom_decompile import (RenderRegion, decompile_rom, lift_table,
    render_function, render_program, structure_function, validate_function, validate_render_plan)
from radeation_cli.atom_ir import Expr, Function, Terminator
from radeation_cli.binary import BiosError, Image


ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'bios/R9290X.Asus.4096.140805.rom'


def table(body: str | bytes, ws: int = 8, ps: int = 0) -> bytes:
    if isinstance(body, str):
        body = bytes.fromhex(body)
    return (len(body) + 6).to_bytes(2, 'little') + bytes((1, 1, ws, ps)) + body


class Machine:
    """Execute typed operations, with ordered fresh hardware input values.

    This intentionally knows no ATOM opcodes. Tests compare observed values and
    accesses with hand-derived Linux semantics, independently of rendering.
    """
    def __init__(self, ps: Sequence[int] | None = None, reads: Iterable[int] = ()) -> None:
        self.ps = dict(enumerate(ps or [0] * 8))
        self.ws, self.registers = {}, {}
        self.variables = {'PS': 0, 'WS': 0, 'PS_count': len(self.ps), 'scratch_size_bytes': 4096}
        self.variables.update({'ctx.' + k: 0 for k in ('equal', 'above', 'quotient',
            'remainder', 'data_block', 'shift', 'reg_block', 'fb_base', 'io_attr', 'io_mode')})
        self.inputs = iter(reads)
        self.accesses = []
        self.steps = 0

    def expression(self, e: Expr) -> int:
        if e.kind == 'constant':
            value = e.value
        elif e.kind == 'variable':
            value = self.variables[e.value]
        elif e.kind == 'select':
            value = self.expression(e.args[1] if self.expression(e.args[0]) else e.args[2])
        else:
            a = [self.expression(x) for x in e.args]
            if e.kind == 'binary':
                x, y = a
                value = {'+': lambda: x + y, '-': lambda: x - y, '*': lambda: x * y,
                    '/': lambda: x // y, '%': lambda: x % y, '&': lambda: x & y,
                    '|': lambda: x | y, '^': lambda: x ^ y, '<<': lambda: x << y,
                    '>>': lambda: x >> y, '==': lambda: x == y, '>': lambda: x > y,
                    '||': lambda: bool(x or y)}[e.value]()
            elif e.kind == 'unary':
                value = ~a[0] if e.value == '~' else not a[0]
            elif e.value.startswith('u') and e.value[1:].isdigit():
                value = a[0] & ((1 << int(e.value[1:])) - 1)
            elif e.value == 'extract':
                value = (a[0] >> a[1]) & ((1 << a[2]) - 1)
            elif e.value == 'insert':
                old, x, lo, bits = a
                mask = ((1 << bits) - 1) << lo
                value = (old & ~mask) | ((x << lo) & mask)
            elif e.value in ('shl32', 'shr32'):
                x, count = a
                if count >= 32:
                    raise ValueError('Linux undefined shift')
                value = x << count if e.value == 'shl32' else x >> count
            elif e.value == 'ws_bit':
                if a[0] >= 31:
                    raise ValueError('Linux undefined mask shift')
                value = 1 << a[0]
            elif e.value in ('ps_read', 'ws_read'):
                _, index, count = a
                memory = self.ps if e.value == 'ps_read' else self.ws
                value = memory.get(index, 0) if index < count else 0xcdcdcdcd
            elif e.value in ('reg_read', 'pll_read', 'mc_read'):
                index = a[1] if e.value == 'reg_read' else a[0]
                value = next(self.inputs)
                self.accesses.append((e.value, index, value))
            else:
                raise AssertionError(e)
        return int(value) & ((1 << e.bits) - 1)

    def run(self, function: Function, limit: int = 100) -> "Machine":
        blocks = {b.offset: b for b in function.blocks}
        self.ws = {i: 0 for i in range(function.workspace_dwords)}
        offset = 6
        while True:
            self.steps += 1
            if self.steps > limit:
                raise AssertionError('execution budget exhausted')
            block = blocks[offset]
            for op in block.operations:
                if op.kind in ('assign', 'read'):
                    self.variables[op.target.value] = self.expression(op.value)
                elif op.kind == 'write':
                    a = [self.expression(e) for e in op.arguments]
                    if op.name in ('ps_write', 'ws_write'):
                        _, index, count, value = a
                        memory = self.ps if op.name == 'ps_write' else self.ws
                        if index < count:
                            memory[index] = value
                    elif op.name == 'reg_write':
                        mode, index, attr, value = a
                        if mode == 0 and index == 0:
                            value = (value << 2) & 0xffffffff
                        self.accesses.append((op.name, index, value))
                    else:
                        self.accesses.append((op.name, *a))
                elif op.kind == 'effect' and op.name == 'discard':
                    self.expression(op.arguments[0])
                elif op.kind != 'noop':
                    raise AssertionError(op)
            t = block.terminator
            if t.kind == 'return':
                return self
            if t.kind == 'goto':
                offset = t.targets[0]
            elif t.kind == 'branch':
                offset = t.targets[0 if self.expression(t.condition) else 1]
            elif t.kind == 'switch':
                value = self.expression(t.condition)
                offset = next((target for case, target in t.cases if case == value),
                              block.instructions[-1].table_offset + block.instructions[-1].size)
            else:
                raise AssertionError(t)


class AtomDecompileTests(unittest.TestCase):
    def test_real_corpus_all_sources_lift_and_render_with_valid_graph(self) -> None:
        raw = ROM.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        program = decompile_rom(raw)
        self.assertTrue(program.complete)
        self.assertEqual(program.coverage['functions'], 58)
        self.assertEqual(program.coverage['source_instructions'], 3460)
        self.assertEqual(program.coverage['lifted_instructions'], 3460)
        self.assertEqual(program.coverage['decode_errors'], 0)
        self.assertEqual(program.coverage['unlifted_instructions'], 0)
        self.assertEqual(program.coverage['unknown_bytes'], 0)
        self.assertEqual(program.coverage['classified_data_bytes'], 1993)
        kinds = set()
        for function in program.functions:
            self.assertEqual(validate_function(function), [])
            regions = structure_function(function)
            self.assertEqual(validate_render_plan(function, regions), [])
            kinds.update(r.kind for r in regions)
            for source in function.instructions:
                self.assertEqual(bytes.fromhex(source.raw), raw[source.rom_offset:source.rom_offset + source.size])
        self.assertTrue({'loop', 'diamond'} <= kinds)
        output = render_program(program)
        self.assertEqual(output.count('@source '), 3460)
        self.assertIn('do {', output)
        self.assertEqual(hashlib.sha256(ROM.read_bytes()).hexdigest(), digest)
        self.assertEqual(json.loads(json.dumps(program.to_dict()))['complete'], True)

    def test_volatile_reads_are_fresh_and_rmw_reads_once(self) -> None:
        # MOVE PS0, REG10 twice, then ADD REG10, REG10. The ADD has two reads.
        f = lift_table(table('02 00 00 1000 02 00 01 1000 2b 00 1000 1000 5b'))
        m = Machine(reads=(1, 2, 3, 4)).run(f)
        self.assertEqual([m.ps[0], m.ps[1]], [1, 2])
        self.assertEqual(m.accesses, [('reg_read', 16, 1), ('reg_read', 16, 2),
            ('reg_read', 16, 3), ('reg_read', 16, 4), ('reg_write', 16, 7)])

    def test_move_partial_preserves_other_bits_and_clear_still_reads(self) -> None:
        # MOVE byte1 and CLEAR full register. CLEAR reads even when discarded.
        f = lift_table(table('01 65 1000 12 54 00 1000 5b'))
        m = Machine(reads=(0xaabbccdd, 0x12345678)).run(f)
        self.assertEqual(m.accesses, [('reg_read', 16, 0xaabbccdd),
            ('reg_write', 16, 0xaabb12dd), ('reg_read', 16, 0x12345678), ('reg_write', 16, 0)])
        self.assertEqual(render_function(f).count('reg_read('), 2)

    def test_move_dword_skips_destination_and_register_zero_write_shifts(self) -> None:
        f = lift_table(table('01 05 0000 01000000 5b'))
        self.assertEqual(Machine().run(f).accesses, [('reg_write', 0, 4)])

    def test_old_and_new_shift_families_are_distinct(self) -> None:
        # Old SHL shifts the extracted byte; new SHL shifts the full saved dword.
        old = lift_table(table('14 28 00 08 5b'))
        new = lift_table(table('6e 65 00 08 5b'))
        a = Machine([0x12345678]).run(old).ps[0]
        b = Machine([0x12345678]).run(new).ps[0]
        self.assertEqual(a, 0x12340078)
        self.assertEqual(b, 0x12347878)
        # Source shift is truncated to uint8 before executing the C shift.
        f = lift_table(table('6e 05 00 01010000 5b'))
        self.assertEqual(Machine([3]).run(f).ps[0], 6)

    def test_special_arithmetic_and_divide_by_zero(self) -> None:
        mul = lift_table(table('20 05 00 03000000 5b'))
        m = Machine([0xffffffff]); m.variables['ctx.remainder'] = 9
        m.run(mul)
        self.assertEqual((m.variables['ctx.quotient'], m.variables['ctx.remainder']), (0xfffffffd, 9))
        mul32 = lift_table(table('7b 05 00 03000000 5b'))
        m = Machine([0xffffffff]).run(mul32)
        self.assertEqual((m.variables['ctx.quotient'], m.variables['ctx.remainder']), (0xfffffffd, 2))
        div32 = lift_table(table('7d 05 00 03000000 5b'))
        m = Machine([1]); m.variables['ctx.remainder'] = 4
        m.run(div32)
        q = ((4 << 32) | 1) // 3
        self.assertEqual((m.variables['ctx.quotient'], m.variables['ctx.remainder']), (q & 0xffffffff, q >> 32))
        div = lift_table(table('26 05 00 00000000 5b'))
        m = Machine([123]); m.variables['ctx.remainder'] = 9
        m.run(div)
        self.assertEqual((m.variables['ctx.quotient'], m.variables['ctx.remainder']), (0, 0))

    def test_context_ws_widths_and_read_only_masks(self) -> None:
        # WS shift truncates to u8. OR_MASK writes discard the computed result.
        f = lift_table(table('03 05 43 01010000 03 05 44 00000000 02 02 00 44 5b'))
        m = Machine().run(f)
        self.assertEqual(m.variables['ctx.shift'], 1)
        self.assertEqual(m.ps[0], 2)

    def test_mask_shift_31_is_undefined_in_reference(self) -> None:
        f = lift_table(table('03 05 43 1f000000 02 02 00 44 5b'))
        with self.assertRaisesRegex(ValueError, 'undefined mask shift'):
            Machine().run(f)

    def test_two_block_loop_preserves_both_branch_roles(self) -> None:
        for jump in ('44', '49'):
            if jump == '44':
                body = '3d 05 00 03000000 44 1a00 2c 05 00 01000000 43 0600 5b'
            else:
                body = '3d 05 00 03000000 49 1100 5b 2c 05 00 01000000 43 0600'
            f = lift_table(table(body))
            self.assertTrue(f.complete, f.errors)
            self.assertEqual(Machine([0]).run(f).ps[0], 3)
            regions = structure_function(f)
            self.assertIn('while', [r.kind for r in regions])
            self.assertEqual(validate_render_plan(f, regions), [])
            self.assertIn('while (true)', render_function(f))

    def test_word_move_to_full_destination_retains_volatile_read(self) -> None:
        f = lift_table(table('01 cd 1000 3412 5b'))
        m = Machine(reads=(0xdeadbeef,)).run(f)
        self.assertEqual(m.accesses, [('reg_read', 16, 0xdeadbeef), ('reg_write', 16, 0x1234)])

    def test_other_r9_corpora_lift_without_semantic_drops(self) -> None:
        for name in ('R9285.Gigabyte.2048.F4.rom', 'R9280X.Sapphire.3072.140727.rom'):
            with self.subTest(name=name):
                p = decompile_rom((ROOT / 'bios' / name).read_bytes())
                self.assertTrue(p.complete)
                self.assertEqual(p.coverage['source_instructions'], p.coverage['lifted_instructions'])
                self.assertEqual(p.coverage['decode_errors'], 0)

    def test_safe_compare_recovery_uses_snapshots_after_parameter_changes(self) -> None:
        # COMPARE PS0,7; MOVE PS0,9; JUMP EQUAL -> EOT instead of CLEAR PS1.
        f = lift_table(table('3d 05 00 07000000 02 05 00 09000000 44 1a00 55 00 01 5b'))
        m = Machine([7, 11]).run(f)
        self.assertEqual(m.ps[1], 11)
        branch = next(b for b in f.blocks if b.terminator.kind == 'branch')
        self.assertIn('lhs_', str(branch.terminator.condition))
        self.assertNotIn('ps_read', str(branch.terminator.condition))

    def test_calls_carry_parameter_shift_and_kill_flag_recovery(self) -> None:
        f = lift_table(table('3d 05 00 07000000 52 01 44 1200 5b 5b', ps=12), present_tables={0, 1})
        call = next(op for b in f.blocks for op in b.operations if op.kind == 'call')
        self.assertEqual(call.details['parameter_shift_dwords'], 3)
        self.assertEqual(call.arguments[2].args[1].value, 3)
        branch = next(b.terminator for b in f.blocks if b.terminator.kind == 'branch')
        self.assertEqual(branch.condition.value, 'ctx.equal')
        absent = lift_table(table('52 ff 5b'))
        self.assertEqual(absent.blocks[0].operations[0].name, 'absent_table_call')

    def test_rom_calls_distinguish_empty_slots_from_out_of_directory_indices(self) -> None:
        data = bytearray(ROM.read_bytes())
        image = Image(data)
        master = image.u16(image.header + 30)
        count = (image.u16(master) - 4) // 2
        offset = image.table('command', 57)['offset']
        data[master + 4 + 2 * (count - 1):master + 4 + 2 * count] = b'\0\0'
        for index in (count - 1, count, 255):
            with self.subTest(index=index):
                replacement = table(bytes((0x52, index, 0x5b)))
                data[offset:offset + len(replacement)] = replacement
                if index < count:
                    program = decompile_rom(bytes(data), 57)
                    self.assertTrue(program.complete)
                    self.assertIn('absent_table_call', render_program(program))
                else:
                    with self.assertRaisesRegex(BiosError, 'outside command directory'):
                        decompile_rom(bytes(data), 57)

    def test_self_loop_diamond_switch_and_irreducible_fallback(self) -> None:
        loop = lift_table(table('2c 05 00 01000000 3d 05 00 03000000 49 0600 5b'))
        self.assertEqual(Machine([0]).run(loop).ps[0], 3)
        self.assertIn('do {', render_function(loop))
        # Branch +6 to +15 / +9, each arm jumps to +21.
        diamond = lift_table(table('44 0f00 5a 43 1500 5a 5a 43 1500 5a 5a 5b'))
        self.assertIn('diamond', [r.kind for r in structure_function(diamond)])
        switch = lift_table(table('42 21 00 63 07 1000 5a5a 5b 5b'))
        self.assertEqual(Machine([7]).run(switch).steps, 2)
        self.assertIn('case 0x7:', render_function(switch))
        irreducible = lift_table(table('44 0c00 43 0c00 44 0900 5b'))
        self.assertTrue(irreducible.complete)
        self.assertIn('goto L_0009', render_function(irreducible))

    def test_graph_and_render_plan_validation_catch_lost_transfers(self) -> None:
        f = lift_table(table('44 0c00 43 0600 5b'))
        old = f.blocks[0].terminator
        f.blocks[0].terminator = Terminator('goto', (12,), source=old.source)
        self.assertTrue(any('edges' in e['reason'] for e in validate_function(f)))
        f.blocks[0].terminator = old
        broken = [RenderRegion('forever', f.blocks[0])] + [RenderRegion('block', b) for b in f.blocks[1:]]
        self.assertTrue(validate_render_plan(f, broken))

    def test_unknown_data_malformed_code_and_missing_table_are_explicit(self) -> None:
        f = lift_table(table('5b 00ff53'))
        self.assertTrue(f.complete)
        self.assertEqual(f.coverage['unknown_bytes'], 3)
        self.assertEqual(f.unknown_spans[0]['classification'], 'unknown')
        for body in ('53 5b', '43 ffff', '43 0700', '01 05 1000 01'):
            with self.subTest(body=body):
                f = lift_table(table(body))
                self.assertFalse(f.complete)
                self.assertTrue(f.errors)
        with self.assertRaises(BiosError):
            decompile_rom(ROM.read_bytes(), 999)
        with self.assertRaises(BiosError):
            decompile_rom(b'bad')

    def test_cli_json_text_profile_and_nonzero_errors(self) -> None:
        for fmt in ('text', 'json'):
            p = subprocess.run([sys.executable, '-m', 'radeation_cli.atom_decompile', str(ROM),
                '--table', '57', '--format', fmt], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            if fmt == 'json':
                self.assertTrue(json.loads(p.stdout)['complete'])
            else:
                self.assertIn('return 0;', p.stdout)
        p = decompile_rom(ROM.read_bytes(), 71, profile='hawaii', max_symbolic_steps=1)
        self.assertTrue(p.complete)
        self.assertFalse(p.symbolic_annotations['complete'])
        self.assertEqual(p.symbolic_annotations['max_steps'], 1)
        self.assertIn('Symbolic may-effects', render_program(p))
        wrong = bytearray(ROM.read_bytes())
        pcir = int.from_bytes(wrong[0x18:0x1a], 'little')
        wrong[pcir + 6:pcir + 8] = b'\x00\x00'
        with self.assertRaisesRegex(BiosError, 'profile does not cover'):
            decompile_rom(bytes(wrong), 57, profile='hawaii')


if __name__ == '__main__':
    unittest.main()
