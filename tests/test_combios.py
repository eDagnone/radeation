import copy
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from radeation_cli import combios, combios_decompile, engine
from radeation_cli.binary import BiosError
from radeation_cli.rabit_integrity import normalize
from radeation_qt.document import EditorDocument

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
SAMPLES = ('R9700.R300.021024.rom', 'X550.RV370.256.050809.rom')


def pll(payload: str) -> combios.Script:
    return combios.decode_script(bytes.fromhex(payload), 0, 'pll', name='fixture')


class DecoderTests(unittest.TestCase):
    def test_mmio_native_widths_and_io_address(self) -> None:
        raw = (struct.pack('<HI', 0x0180, 0x12345678)
               + struct.pack('<HI', 0x23c4, 0xabcd)
               + struct.pack('<HII', 0x4180, 0xffff00ff, 0x1200)
               + struct.pack('<HII', 0x63c4, 0xffffff00, 0x55)
               + struct.pack('<HH', 0x8001, 0x168)
               + struct.pack('<HH', 0xa001, 7) + bytes(2))
        script = combios.decode_script(raw, 0, 'mmio')
        self.assertTrue(script.terminated)
        self.assertEqual([i.size for i in script.instructions], [6, 6, 10, 10, 4, 4, 2])
        self.assertEqual([(i.space, i.address) for i in script.instructions[:4]],
                         [('mmio', 0x180), ('io', 0xc4), ('mmio', 0x180), ('io', 0xc4)])
        self.assertEqual(script.instructions[4].operation, 'delay_ticks')
        self.assertEqual(script.instructions[5].operation, 'special_mmio')

    def test_pll_bit7_priority_and_selector_low_bits(self) -> None:
        script = pll('c1 4d fe f0 03 0d 78563412 00')
        self.assertTrue(script.terminated)
        self.assertEqual([i.size for i in script.instructions], [1, 4, 5, 1])
        self.assertEqual(script.instructions[0].operation, 'special_pll')
        masked = script.instructions[1]
        self.assertEqual((masked.shift, masked.and_mask, masked.value), (16, 0xfff0ffff, 0x30000))
        self.assertEqual(script.instructions[2].value, 0x12345678)

    def test_ram_native_widths_and_truncation(self) -> None:
        script = combios.decode_script(bytes.fromhex('01 3412 0f ff'), 0, 'ram')
        self.assertEqual([i.size for i in script.instructions], [3, 1, 1])
        self.assertTrue(script.terminated)
        for kind, raw in [('mmio', struct.pack('<HII', 0x4180, 0, 1)),
                          ('pll', bytes.fromhex('4d 02 ff 01')),
                          ('ram', bytes.fromhex('01 3412'))]:
            for end in range(len(raw)):
                with self.subTest(kind=kind, end=end):
                    decoded = combios.decode_script(raw, 0, kind, end=end)
                    self.assertFalse(decoded.terminated)
                    self.assertEqual(decoded.instructions, ())
                    self.assertIn('Truncated', decoded.diagnostic)

    def test_native_pll_instruction_limit(self) -> None:
        accepted = combios.decode_script(b'\x81' * 999 + b'\0', 0, 'pll')
        self.assertTrue(accepted.terminated)
        self.assertEqual(len(accepted.instructions), 1000)
        for count in (1000, 1001, 2000):
            with self.subTest(count=count):
                rejected = combios.decode_script(b'\x81' * count + b'\0', 0, 'pll')
                self.assertFalse(rejected.terminated)
                self.assertEqual(len(rejected.instructions), 999)
                self.assertEqual(combios_decompile.recover_parameters([rejected]), [])
        # Even a recoverable literal before the interpreter limit cannot authorize editing.
        rejected = combios.decode_script(bytes.fromhex('0d 00000100') + b'\x81' * 999 + b'\0', 0, 'pll')
        self.assertFalse(rejected.terminated)
        self.assertEqual(combios_decompile.recover_parameters([rejected]), [])

    def test_symbolic_known_bits_match_all_unknown_byte_inputs(self) -> None:
        script = pll('4d 00 f0 03 00')
        state = combios_decompile.lift_script(script)['registers'][0]
        possible = [(value & 0xfffffff0) | 3 for value in range(256)]
        known_low = state['known_mask'] & 255
        for value in possible:
            self.assertEqual(value & known_low, state['value'] & known_low)
        varying = 0
        for value in possible:
            varying |= value ^ possible[0]
        self.assertEqual(known_low, 255 ^ varying)
        full = combios_decompile.lift_script(pll('0d 78563412 4d 01 f0 03 00'))['registers'][0]
        self.assertEqual((full['known_mask'], full['value']), (0xffffffff, 0x12345378))

    def test_indirect_banks_and_io_aliases_discard_prior_facts(self) -> None:
        bank = (struct.pack('<HI', 0x01fc, 0x12345678)
                + struct.pack('<HI', 0x01f8, 2) + bytes(2))
        script = combios.decode_script(bank, 0, 'mmio')
        registers = combios_decompile.lift_script(script)['registers']
        self.assertNotIn(0x1fc, [r['address'] for r in registers])
        alias = (struct.pack('<HI', 0x0180, 0x1200)
                 + struct.pack('<HI', 0x2380, 0x3400) + bytes(2))
        script = combios.decode_script(alias, 0, 'mmio')
        self.assertEqual([r['space'] for r in combios_decompile.lift_script(script)['registers']], ['io'])
        self.assertEqual(combios_decompile.recover_parameters([script]), [])

    def test_parameter_recovery_requires_complete_direct_literal(self) -> None:
        direct = pll('0d 00000100 00')
        self.assertTrue(combios_decompile.recover_parameters([direct]))
        for script in [pll('0d 00000100'), pll('0d 00000100 ff 00'),
                       pll('4d 02 ff 01 00')]:
            with self.subTest(script=script):
                self.assertEqual(combios_decompile.recover_parameters([script]), [])
        untouched = pll('4d 02 ff 00 00')
        self.assertEqual(combios_decompile.recover_parameters([untouched]), [])
        self.assertEqual(combios_decompile.lift_script(untouched)['registers'][0]['known_mask'], 0)
        self.assertTrue(combios_decompile.recover_parameters([direct, untouched]))
        opaque = combios_decompile.lift_script(pll('0d 00000100 ff 00'))
        self.assertEqual(opaque['registers'], [])
        self.assertTrue(opaque['unknowns'])
        incomplete_pll = combios.decode_script(bytes.fromhex('0d 00000100'), 0,
                                              'pll', name='pll_init')
        self.assertEqual(combios_decompile.recover_operands([incomplete_pll]), [])
        opaque_pll = combios.decode_script(bytes.fromhex('0d 00000100 ff 00'), 0,
                                          'pll', name='pll_init')
        self.assertEqual(combios_decompile.recover_operands([opaque_pll]), [])


class RealRomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not all((FIXTURES / name).exists() for name in SAMPLES):
            raise unittest.SkipTest('COMBIOS ROM fixtures unavailable')

    def test_directory_bounds_and_no_scan_of_unreferenced_data(self) -> None:
        source = (FIXTURES / SAMPLES[0]).read_bytes()
        scripts, diagnostics = combios.discover(source)
        self.assertFalse(diagnostics)
        self.assertTrue(all(s.terminated for s in scripts))
        header = int.from_bytes(source[0x48:0x4a], 'little')
        data = bytearray(source)
        data[header + 0xc:header + 0xe] = (len(data) - 1).to_bytes(2, 'little')
        data[-1] = 1
        broken, _ = combios.discover(data)
        self.assertFalse(next(s for s in broken if s.name == 'asic_init_1').terminated)
        data[header + 0xc:header + 0xe] = bytes(2)
        self.assertNotIn('asic_init_1', [s.name for s in combios.discover(data)[0]])
        data[header + 0xc:header + 0xe] = b'\x01\x00'
        self.assertTrue(combios.discover(data)[1])
        self.assertEqual(combios_decompile.decompile(data)['parameters'], [])

    def test_unverified_native_interpreter_withholds_editable_fields(self) -> None:
        # Entry points independently recorded in native-evidence/*.asm.
        for name, entry in ((SAMPLES[0], 0x6cd6), (SAMPLES[1], 0x6f76)):
            data = bytearray((FIXTURES / name).read_bytes())
            self.assertIsNotNone(combios.native_profile(data))
            data[entry] ^= 1
            self.assertIsNone(combios.native_profile(data))
            result = combios_decompile.decompile(data)
            self.assertTrue(result['diagnostics'])
            self.assertEqual(result['parameters'], [])
            self.assertFalse(any(f['path'].startswith('combios.')
                                 for f in engine.export_document(bytes(data))['fields']))

    def test_misc_pointers_cannot_cross_into_next_directory_table(self) -> None:
        data = bytearray((FIXTURES / SAMPLES[0]).read_bytes())
        header = int.from_bytes(data[0x48:0x4a], 'little')
        data[header + 0x5e:header + 0x60] = (0x2000).to_bytes(2, 'little')
        data[header + 0x2a:header + 0x2c] = (0x2001).to_bytes(2, 'little')
        data[0x2000:0x200b] = bytes.fromhex('01 00 00 00 21 00 00 00 00 00 00')
        data[0x2100:0x2108] = bytes.fromhex('80 01 00 12 00 00 00 00')
        scripts, diagnostics = combios.discover(data)
        self.assertTrue(any('misc' in diagnostic for diagnostic in diagnostics))
        self.assertNotIn('asic_init_3', [script.name for script in scripts])
        self.assertEqual(combios_decompile.decompile(data)['parameters'], [])

    def test_pll_direct_write_helper_is_covered_by_fingerprint(self) -> None:
        data = bytearray((FIXTURES / SAMPLES[1]).read_bytes())
        self.assertIsNotNone(combios.native_profile(data))
        self.assertNotEqual(data[0x7489], 0xc3)
        data[0x7489] = 0xc3
        self.assertIsNone(combios.native_profile(data))
        result = combios_decompile.decompile(data)
        self.assertTrue(result['diagnostics'])
        self.assertEqual(result['parameters'], [])
        self.assertFalse(any(f['path'].startswith('combios.')
                             for f in engine.export_document(bytes(data))['fields']))

    def test_opaque_pll_special_withholds_rows_in_affected_stream(self) -> None:
        for name in SAMPLES:
            data = bytearray((FIXTURES / name).read_bytes())
            script = next(s for s in combios.discover(data)[0] if s.name == 'pll_init')
            special = next(i for i in script.instructions if i.operation == 'special_pll')
            data[special.offset] = 0xff
            self.assertIsNotNone(combios.native_profile(data))
            document = engine.export_document(bytes(data))
            self.assertFalse(any(f.get('script') == 'pll_init' or f['path'].startswith('combios.pll_init.')
                                 for f in document['fields']))

    def test_cli_disassembly_and_decompilation(self) -> None:
        for name in SAMPLES:
            for operation in ('disasm', 'decompile'):
                with self.subTest(name=name, operation=operation):
                    result = subprocess.run([sys.executable, '-m', 'radeation_cli', 'combios',
                                             operation, str(FIXTURES / name), '--json'],
                                            cwd=ROOT, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    output = json.loads(result.stdout)
                    self.assertTrue(output['scripts'])
                    self.assertFalse(output['diagnostics'])
                    if operation == 'decompile':
                        self.assertTrue(output['parameters'])

    def test_exact_previous_export_migration_and_spoof_denial(self) -> None:
        for name in SAMPLES:
            source = (FIXTURES / name).read_bytes()
            original = engine.export_document(source)
            previous = copy.deepcopy(original)
            previous['fields'] = [f for f in previous['fields'] if not f['path'].startswith('combios.')]
            self.assertEqual(engine.import_document(previous), source)
            named = copy.deepcopy(original)
            named['fields'] = [f for f in named['fields']
                               if not f['path'].startswith('combios.operands.')]
            self.assertEqual(len(named['fields']) - len(previous['fields']), 31)
            self.assertEqual(engine.import_document(named), source)
            chosen = next(f for f in named['fields'] if f['path'].startswith('combios.'))
            chosen['value'] ^= 1
            migrated = engine.export_document(engine.import_document(named))
            self.assertEqual(next(f['value'] for f in migrated['fields']
                                  if f['path'] == chosen['path']), chosen['value'])
            incomplete = copy.deepcopy(original)
            incomplete['fields'].pop()
            with self.assertRaises(BiosError):
                engine.import_document(incomplete)
            previous['fields'][0]['offset'] += 1
            with self.assertRaises(BiosError):
                engine.import_document(previous)
            for metadata in ('offset', 'size', 'low', 'bits', 'editable'):
                forged = copy.deepcopy(original)
                field = next(f for f in forged['fields'] if f['path'].startswith('combios.'))
                field[metadata] = not field[metadata] if metadata == 'editable' else field[metadata] + 1
                with self.subTest(name=name, metadata=metadata), self.assertRaises(BiosError):
                    engine.import_document(forged)
            # Values that compare equal must still have the exported type.
            for metadata, convert in (('size', float), ('editable', int), ('bits', float)):
                forged = copy.deepcopy(original)
                field = next(f for f in forged['fields'] if f['path'].startswith('combios.'))
                field[metadata] = convert(field[metadata])
                self.assertEqual(forged, original)
                with self.subTest(name=name, converted=metadata), self.assertRaises(BiosError):
                    engine.import_document(forged)

    def test_each_new_parameter_save_reopen_changes_only_literal_and_integrity(self) -> None:
        for name in SAMPLES:
            source = (FIXTURES / name).read_bytes()
            baseline = engine.export_document(source)
            fields = [f for f in baseline['fields'] if f['path'].startswith('combios.') and f['editable']]
            self.assertTrue(fields)
            for field in fields:
                for value in {0, (1 << field['bits']) - 1} - {field['value']}:
                    with self.subTest(name=name, path=field['path'], value=value), tempfile.TemporaryDirectory() as tmp:
                        editor = EditorDocument(baseline)
                        editor.set_values({field['path']: value})
                        destination = Path(tmp) / 'edited.rom'
                        editor.save(destination, rom=True)
                        actual = destination.read_bytes()
                        expected = bytearray(source)
                        start, size, low = field['offset'], field['size'], field['low']
                        raw = int.from_bytes(expected[start:start + size], 'little')
                        mask = ((1 << field['bits']) - 1) << low
                        raw = (raw & ~mask) | (value << low)
                        expected[start:start + size] = raw.to_bytes(size, 'little')
                        self.assertEqual(actual, normalize(bytes(expected), source))
                        reopened = EditorDocument.load(destination)
                        self.assertEqual(reopened.by_key[field['path']].value, value)
                        self.assertEqual(sum(actual) & 255, 0)
                        for other in fields:
                            if other['path'] != field['path']:
                                self.assertEqual(reopened.by_key[other['path']].value, other['value'])

    def test_all_pll_script_storage_is_covered_once_with_source_values(self) -> None:
        for name in SAMPLES:
            source = (FIXTURES / name).read_bytes()
            document = engine.export_document(source)
            self.assertEqual(engine.import_document(document), source)
            rows = [f for f in document['fields'] if f['path'].startswith('combios.operands.')]
            self.assertTrue(rows)
            coverage = {}
            for field in document['fields']:
                if field['path'].startswith('radedit.'):
                    for target in (field, *field.get('aliases', [])):
                        start = target['offset'] * 8 + target.get('low', 0)
                        for bit in range(start, start + target.get('bits', target['size'] * 8)):
                            self.assertNotIn(bit, coverage)
                            coverage[bit] = field
                    continue
                if not field['path'].startswith('combios.'):
                    continue
                start = field['offset'] * 8 + field['low']
                for bit in range(start, start + field['bits']):
                    self.assertNotIn(bit, coverage)
                    coverage[bit] = field
                raw = int.from_bytes(source[field['offset']:field['offset'] + field['size']], 'little')
                self.assertEqual((raw >> field['low']) & ((1 << field['bits']) - 1), field['value'])
            for script in combios.discover(source)[0]:
                if script.name not in ('pll_init', 'dyn_clk_1'):
                    continue
                for bit in range(script.offset * 8, script.end * 8):
                    self.assertIn(bit, coverage)
                for row in (f for f in rows if f['script'] == script.name):
                    self.assertEqual(row['instruction_offset'] - script.offset,
                                     row['instruction_relative_offset'])
                    self.assertIn(row['instruction_offset'], [i.offset for i in script.instructions])
            for row in rows:
                if not row['editable']:
                    self.assertTrue(row['reason'])
                    editor = EditorDocument(document)
                    with self.assertRaises(ValueError):
                        editor.set_values({row['path']: row['value'] ^ 1})
                    forged = copy.deepcopy(document)
                    next(f for f in forged['fields'] if f['path'] == row['path'])['value'] ^= 1
                    with self.assertRaises(BiosError):
                        engine.import_document(forged)

    def test_clock_edits_and_raw_literals_coexist_without_overwrites(self) -> None:
        for name in SAMPLES:
            source = (FIXTURES / name).read_bytes()
            document = engine.export_document(source)
            control = document['bios']['clock_control']
            feedback = [f for f in document['fields'] if f.get('operand_kind') == 'write_literal'
                        and f['offset'] == control['ref_fb']]
            self.assertTrue(all(not f['editable'] for f in feedback if f['low'] < 24))
            top = next(f for f in feedback if f['low'] == 24)
            self.assertTrue(top['editable'])
            editor = EditorDocument(document)
            editor.set_values({top['path']: top['value'] ^ 255,
                               'boot.mclk': 29700, 'boot.sclk': 43200})
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'clocks.rom'
                editor.save(output, rom=True)
                reopened = EditorDocument.load(output)
                self.assertEqual(reopened.by_key[top['path']].value, top['value'] ^ 255)
                for key in ('boot.mclk', 'boot.sclk'):
                    self.assertEqual(reopened.by_key[key].value, editor.by_key[key].value)
                actual = output.read_bytes()
                self.assertEqual(actual[control['ref_fb'] + 1:control['ref_fb'] + 3], bytes((44, 64)))

    def test_aliased_stream_pointers_do_not_duplicate_editable_storage(self) -> None:
        for name in SAMPLES:
            data = bytearray((FIXTURES / name).read_bytes())
            header = int.from_bytes(data[0x48:0x4a], 'little')
            data[header + 0x52:header + 0x54] = data[header + 0x46:header + 0x48]
            document = engine.export_document(bytes(data))
            occupied = set()
            for field in document['fields']:
                if field['path'].startswith('radedit.'):
                    for target in (field, *field.get('aliases', [])):
                        start = target['offset'] * 8 + target.get('low', 0)
                        for bit in range(start, start + target.get('bits', target['size'] * 8)):
                            self.assertNotIn(bit, occupied)
                            occupied.add(bit)
                    continue
                if not field['path'].startswith('combios.'):
                    continue
                start = field['offset'] * 8 + field['low']
                bits = set(range(start, start + field['bits']))
                self.assertFalse(occupied & bits, field['path'])
                occupied.update(bits)
            self.assertEqual(engine.import_document(document), bytes(data))

    def test_script_literals_overlapping_native_code_are_read_only(self) -> None:
        data = bytearray((FIXTURES / SAMPLES[0]).read_bytes())
        header = int.from_bytes(data[0x48:0x4a], 'little')
        data[header + 0x52:header + 0x54] = (0x1000).to_bytes(2, 'little')
        self.assertIsNotNone(combios.native_profile(data))
        document = engine.export_document(bytes(data))
        literals = [f for f in document['fields'] if f.get('script') == 'dyn_clk_1'
                    and f['operand_kind'] == 'write_literal']
        self.assertTrue(literals)
        for field in literals:
            self.assertFalse(field['editable'])
            self.assertIn('overlaps verified native interpreter code', field['reason'])
        self.assertEqual(engine.import_document(document), bytes(data))

    def test_script_literals_overlapping_generated_integrity_are_read_only(self) -> None:
        data = bytearray((FIXTURES / SAMPLES[0]).read_bytes())
        header = int.from_bytes(data[0x48:0x4a], 'little')
        integrity = int.from_bytes(data[header + 14:header + 16], 'little')
        data[integrity + 12:integrity + 28] = bytes(16)
        data[header + 0x52:header + 0x54] = (integrity + 31).to_bytes(2, 'little')
        data[integrity + 31] = 2
        data[integrity + 36] = 0
        source = normalize(bytes(data))
        self.assertEqual(sum(source) & 255, 0)
        self.assertIsNotNone(combios.native_profile(source))
        document = engine.export_document(source)
        path = 'combios.operands.dyn_clk_1.0000.write_literal.0'
        field = next(f for f in document['fields'] if f['path'] == path)
        self.assertEqual(field['offset'], integrity + 32)
        self.assertFalse(field['editable'])
        self.assertIn('generated ROM integrity data', field['reason'])
        cli_field = next(f for f in combios_decompile.decompile(source)['operands'] if f['path'] == path)
        self.assertEqual((cli_field['editable'], cli_field['reason']),
                         (field['editable'], field['reason']))
        self.assertEqual(engine.import_document(document), source)
        editor = EditorDocument(document)
        with self.assertRaises(ValueError):
            editor.set_values({path: field['value'] ^ 1})
        proposed = copy.deepcopy(document)
        next(f for f in proposed['fields'] if f['path'] == path)['value'] ^= 1
        with self.assertRaises(BiosError):
            engine.import_document(proposed)

    def test_qt_operand_rows_flags_edit_save_and_reopen(self) -> None:
        try:
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication
            from radeation_qt.widgets import FieldModel
        except ImportError:
            self.skipTest('PySide6 unavailable')
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
        for name in SAMPLES:
            editor = EditorDocument(engine.export_document((FIXTURES / name).read_bytes()))
            bindings = [b for b in editor.bindings if b.key.startswith('combios.operands.')]
            self.assertTrue(all(b.category == 'Other fields' for b in bindings))
            model = FieldModel(editor, bindings)
            editable_row = None
            for index, binding in enumerate(bindings):
                cell = model.index(index, 2)
                self.assertEqual(bool(model.flags(cell) & Qt.ItemIsEditable), binding.editable)
                if binding.editable:
                    editable_row = index
                else:
                    self.assertIn(binding.reason, model.data(model.index(index, 5)))
            binding = bindings[editable_row]
            value = binding.value ^ 1
            self.assertTrue(model.setData(model.index(editable_row, 2), str(value)))
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'qt-edited.rom'
                editor.save(output, rom=True)
                self.assertEqual(EditorDocument.load(output).by_key[binding.key].value, value)
            app.processEvents()


if __name__ == '__main__':
    unittest.main()
