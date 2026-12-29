import copy
import json
import os
from pathlib import Path
import re
import struct
import tempfile
import unittest

from radeation_cli.combios import decompile as combios_decompile, power as combios_power, scripts as combios
from radeation_cli import engine
from radeation_cli.binary import BiosError
from radeation_cli.gcn_fields import Fields
from radeation_cli.rabit_integrity import normalize
from radeation_qt.document import EditorDocument

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(os.environ.get('RADEATION_EVAL_BIOS', ROOT / 'bios'))
PROFILE_FILE = ROOT / 'radeation_cli/combios/profiles.json'
SAMPLES = ('R9700.R300.021024.rom', 'X550.RV370.256.050809.rom')
RADEDIT_CLOCKS = ('ATI Radeon 9600 Pro__9600PRO_Sapphire_392-446mhz.VBI', 'ATI Radeon 9800 Pro__RAD9800.VBI')
R300_CARD = re.compile(r'ATI (?:FireGL [XZ]1|Radeon 9[5-8]00)')
# Script interpreter and number of named parameters.
PROFILES = {
    SAMPLES[0]: ('R300', 31), SAMPLES[1]: ('RV370', 31),
    'ATI Radeon 9500 PRO__9500pro.vbi': ('R300', 31),
    RADEDIT_CLOCKS[0]: ('R300', 29),
    'ATI Radeon 9700 PRO__9700PRO.VBI': ('R300', 31),
    'ATI Radeon 9700TX (AGP) (Infineon) (113-94216-102) (2002-09-23).bin': ('R300', 31),
    RADEDIT_CLOCKS[1]: ('R300', 31),
    '13832.rom': ('RV370', 31), '32021.rom': ('RV370', 31),
    'ATI Radeon X300 LE__RV370asus.rom': ('RV370', 31),
    'ATI Radeon X300 SE__X300SE_371-392mhz.VBI': ('RV370', 31),
    'ATI Radeon X300 SE__x300se.VBI': ('RV370', 31),
    'ATI Radeon X550__ATI Radeon X550.rom': ('RV370', 31),
    'ATI Radeon X550__RV370_sapphire.rom': ('RV370', 31),
    'ATI Radeon X600__X600_sapphire.VBI': ('RV370', 31),
}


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

    def test_six_byte_delays(self) -> None:
        raw = (struct.pack('<HHH', 0x8003, 0x96, 0) + struct.pack('<HHH', 0xa001, 0x96, 0)
               + struct.pack('<HI', 0x0180, 1) + bytes(2))
        script = combios.decode_script(raw, 0, 'mmio', delay_size=6)
        self.assertTrue(script.terminated)
        self.assertEqual([(i.size, i.operation) for i in script.instructions],
                         [(6, 'delay_ticks'), (6, 'delay_ticks'), (6, 'write'), (2, 'end')])

    def test_writes_through_index_registers_name_the_selected_register(self) -> None:
        def text(*writes: bytes) -> str:
            script = combios.decode_script(b''.join(writes) + bytes(2), 0, 'mmio')
            return combios_decompile.lift_script(script)['statements'][len(writes) - 1]['text']

        memory, clock = struct.pack('<HI', 0x01fc, 5), struct.pack('<HI', 0x000c, 5)
        self.assertEqual(text(struct.pack('<HI', 0x01f8, 0x119), memory), 'mc[MC_CHP_IO_CNTL_A0] = 0x00000005;')
        self.assertEqual(text(struct.pack('<HII', 0x4008, 0xffffff00, 0x92), clock), 'pll[MCLK_CNTL] = 0x00000005;')
        self.assertEqual(text(struct.pack('<HI', 0x2008, 0x92), struct.pack('<HI', 0x200c, 5)),
                         'pll[MCLK_CNTL] = 0x00000005;')
        self.assertEqual(text(struct.pack('<HII', 0x6008, 0xffffff00, 0x12), struct.pack('<HII', 0x6008, 0xffffffff, 0x80),
                              struct.pack('<HI', 0x200c, 5)), 'pll[MCLK_CNTL] = 0x00000005;')
        # The write enable bit is clear, or an unknown part of the index remains.
        self.assertEqual(text(struct.pack('<HI', 0x01f8, 0x19), memory), 'mmio[MC_IND_DATA] = 0x00000005;')
        self.assertEqual(text(struct.pack('<HII', 0x4008, 0xffffffff, 0x92), clock),
                         'mmio[CLOCK_CNTL_DATA] = 0x00000005;')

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


def power_image(**tables: bytes) -> bytearray:
    """Return an image that has a header and the given tables, each at its own page."""
    data = bytearray(0x4000)
    data[:3] = b'\x55\xaa\x20'
    data[0x18:0x1a] = struct.pack('<H', 0x60)
    data[0x60:0x78] = struct.pack('<4sHHHHB3sHHBBH', b'PCIR', 0x1002, 0x4e54, 0, 24, 0, bytes(3), 0x20, 0, 0, 0x80, 0)
    data[0x48:0x4a] = struct.pack('<H', 0x100)
    data[0x100:0x107] = b'\x08\xa0\0\0\0\0\x72'
    for page, (name, table) in enumerate(tables.items()):
        offset = 0x200 + page * 0x100
        data[offset:offset + len(table)] = table
        if name in combios.DIRECTORY:
            at = 0x100 + combios.DIRECTORY[name]
            data[at:at + 2] = struct.pack('<H', offset)
    return data


class PowerTests(unittest.TestCase):
    # A mobile table at 0x200 leads to the PowerPlay table at 0x300. A voltage table is at 0x400.
    MOBILE = bytes((6, 0x1c)) + bytes(15) + struct.pack('<HHHH', 0x300, 0, 0, 0) + bytes(3)

    def states(self, revision: int, *states: bytes) -> bytes:
        return bytes((revision, 5 + sum(map(len, states)), len(states))) + bytes(2) + b''.join(states)

    def fields(self, data: bytearray) -> dict:
        fields = Fields(data)
        combios_power.add_fields(data, fields.add, [])
        return {field['path']: field for field in fields.items}

    def test_early_states_store_the_voltage_pin(self) -> None:
        low = struct.pack('<HIIBHBH', 0x6c, 10500, 12000, 0, 0x67, 15, 0x200)
        full = struct.pack('<HIIBHBH', 0x8020, 20250, 27000, 0, 0x67, 15, 0)
        data = power_image(mobile=self.MOBILE, powerplay=self.states(5, low, full))
        power = combios_power.discover(data)
        self.assertEqual(power['diagnostics'], [])
        self.assertEqual([(s['mclk'], s['sclk'], s['low_voltage'], s['voltage_delay_us']) for s in power['states']],
                         [(10500, 12000, True, 66), (20250, 27000, False, 0)])
        self.assertEqual(power['states'][0]['voltage_pins'], [dict(register=0x19c, bit=15)])
        fields = self.fields(data)
        self.assertEqual((fields['powerplay.0.low_voltage']['value'], fields['powerplay.1.low_voltage']['value']), (1, 0))
        self.assertTrue(fields['powerplay.0.low_voltage']['editable'])
        power['gpio_outputs'] = [dict(script='asic_init_1', port='GPIOPAD', register=0x19c, bit=15, level=0, driven=False)]
        text = '\n'.join(combios_power.format_power(power))
        self.assertIn('GPIOPAD bit 15 selects it, and 1 is the lower level', text)
        self.assertIn('asic_init_1 selects the higher level and then releases the pin', text)

    def test_later_states_refer_to_a_voltage_table(self) -> None:
        state = struct.pack('<HIIBBHHB', 0x64, 12000, 10500, 0, 2, 0x400, 0, 16)
        data = power_image(mobile=self.MOBILE, powerplay=self.states(7, state), voltage=bytes.fromhex('67000f 6b0002'))
        (found,) = combios_power.discover(data)['states']
        self.assertEqual(found['voltage_pins'], [dict(register=0x19c, bit=15), dict(register=0x1ac, bit=2)])
        self.assertEqual((found['low_voltage_level'], found['pcie_lanes']), (0, 16))

    def test_states_without_a_pin_have_no_voltage_control(self) -> None:
        data = power_image(mobile=self.MOBILE, powerplay=self.states(2, struct.pack('<HII6x', 2, 6600, 6600)))
        power = dict(combios_power.discover(data), gpio_outputs=[])
        self.assertIn('does not describe a switchable regulator', '\n'.join(combios_power.format_power(power)))
        self.assertFalse(self.fields(data)['powerplay.0.low_voltage']['editable'])

    def test_bad_tables_give_a_diagnostic_and_no_fields(self) -> None:
        state = struct.pack('<HIIBHBH', 0x6c, 10500, 12000, 0, 0x67, 15, 0)
        for table in (self.states(9, state), self.states(5, state)[:1] + b'\x40' + self.states(5, state)[2:]):
            data = power_image(mobile=self.MOBILE, powerplay=table)
            self.assertEqual(len(combios_power.discover(data)['diagnostics']), 1)
            self.assertEqual(self.fields(data), {})
        # A mobile table that ends before the pointer has no states.
        short = power_image(mobile=b'\x02\x11' + self.MOBILE[2:], powerplay=self.states(5, state))
        self.assertEqual(combios_power.discover(short)['states'], [])

    def test_memory_clock_ranges_and_their_scripts(self) -> None:
        table = bytes.fromhex('01 1027 204e 03 0003 04 0004 06 0005 05 0006 01 204e 3075 03 0003 05 0000 ff')
        clock = bytes.fromhex('0d fffdffff 00000200 10 00000000 fe000000 ff')
        timing = bytes.fromhex('5100 00000000 1111251a ffff')
        data = power_image(mem_clk=table, pll=clock, mmio=timing, mc=bytes.fromhex('19 00000000 55599999 ff'),
                           ram=bytes.fromhex('01 3412 0f ff'))
        ranges, scripts = combios_power.clock_ranges(data)
        self.assertEqual([(item['minimum'], item['maximum'], len(item['scripts'])) for item in ranges],
                         [(10000, 20000, 4), (20000, 30000, 1)])
        self.assertEqual([combios_decompile.lift_script(script)['statements'][0]['text'] for script in scripts[:3]],
                         ['pll[SCLK_CNTL] = (pll[SCLK_CNTL] & 0xfffffdff) | 0x00020000;',
                          'mmio[MEM_TIMING_CNTL] = 0x1a251111;', 'mc[MC_CHP_IO_CNTL_A0] = 0x99995955;'])
        self.assertTrue(all(script.terminated for script in scripts))
        data[0x200] = 2
        with self.assertRaises(BiosError):
            combios_power.clock_ranges(data)

    def test_fan_table_is_a_list_of_lm63_registers(self) -> None:
        values = {0x4a: 0x38, 0x4d: 23, **{0x50 + i: i + 20 for i in range(16)}}
        body = b''.join(bytes((register, 0xc0, value)) for register, value in values.items()) + b'\x4a\xc0\x18'
        table = bytes((0, len(body) + 6, 0x98, 5)) + body + b'\xff\xff'
        offset, size, registers = combios_power.fan_registers(power_image(fan=table))
        self.assertEqual((offset, size), (0x200, len(table)))
        self.assertEqual(registers[0x4a], (0x200 + len(table) - 3, 0x18, False))
        self.assertIsNone(combios_power.fan_registers(power_image(fan=table[:5] + b'\xc1' + table[6:])))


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

    def test_every_radeon_image_decodes_completely(self) -> None:
        sizes = {}
        for path in sorted(filter(Path.is_file, FIXTURES.iterdir())):
            data = path.read_bytes()
            try:
                scripts, diagnostics = combios.discover(data)
            except BiosError:
                continue
            with self.subTest(name=path.name):
                self.assertEqual(diagnostics, [])
                self.assertEqual([script.diagnostic for script in scripts if not script.terminated], [])
                sizes[path.name] = combios.mmio_delay_size(data)
                at = data.find(combios.MMIO_LOOP)
                damaged = data[:at] + bytes(8) + data[at + 8:]
                self.assertFalse(any(s.terminated for s in combios.discover(damaged)[0]
                                     if s.kind == 'mmio' and not s.name.startswith('mem_clk')))
        self.assertLessEqual(set(sizes.values()), {4, 6})
        self.assertEqual(sizes[SAMPLES[0]], 4)
        self.assertEqual(sizes.get('ati-radeon-7200-32mb-sdr.BIN', 6), 6)

    def test_laptop_power_states_and_voltage_switch(self) -> None:
        path = FIXTURES / 'ATI Mobility Radeon X600__ThinkPad_T43-R52.bin'
        if not path.exists():
            self.skipTest('Laptop fixture unavailable')
        source = path.read_bytes()
        document = engine.export_document(source)
        fields = {field['path']: field for field in document['fields']}
        self.assertEqual([[fields[f'powerplay.{i}.{name}']['value'] for name in
                           ('sclk', 'mclk', 'low_voltage', 'pcie_lanes')] for i in range(3)],
                         [[10500, 12000, 1, 1], [25000, 22950, 0, 16], [21000, 18300, 1, 16]])
        fields['powerplay.2.low_voltage']['value'] = 0
        text = combios_decompile.format_decompilation(combios_decompile.decompile(engine.import_document(document)))
        self.assertIn('Voltage: GPIOPAD bit 15 selects it, and 1 is the lower level.', text)
        self.assertIn('PowerPlay state 2: core 210 MHz, memory 183 MHz, full voltage, 16 PCIe lanes', text)

    def test_overdrive_clocks_and_temperatures_are_editable(self) -> None:
        path = FIXTURES / '13832.rom'
        if not path.exists():
            self.skipTest('Overdrive fixture unavailable')
        source = path.read_bytes()
        document = engine.export_document(source)
        fields = {field['path']: field for field in document['fields']}
        self.assertEqual([[fields[f'overdrive.{i}.{name}']['value'] for name in
                           ('minimum_temperature', 'maximum_temperature', 'sclk', 'mclk')] for i in range(3)],
                         [[64, 127, 35000, 25000], [44, 67, 36300, 25000], [0, 47, 37700, 25000]])
        fields['overdrive.2.sclk']['value'] = 40000
        output = engine.import_document(document)
        power = combios_decompile.decompile(output)['power']
        self.assertEqual([state['sclk'] for state in power['overdrive']], [35000, 36300, 40000])
        self.assertEqual(power['thermal']['controller'], 'LM63')
        self.assertEqual(normalize(output, source=output), output)

    def test_unverified_native_interpreter_withholds_editable_fields(self) -> None:
        # Entry points independently recorded in native-evidence/*.asm.
        for name, entry in ((SAMPLES[0], 0x6cd6), (SAMPLES[1], 0x6f76)):
            data = bytearray((FIXTURES / name).read_bytes())
            profile, routines = combios.native_interpreters(data)
            code = {at for item in routines for at in range(item['offset'], item['offset'] + item['size'])}
            self.assertIn(entry, code)
            for at in code:
                data[at] ^= 1
                self.assertIsNone(combios.native_profile(data), hex(at))
                data[at] ^= 1
            # Only the pointer to the PCI data structure matters outside the interpreters.
            other = bytearray(value if at in code or at in (0x18, 0x19) else value ^ 1 for at, value in enumerate(data))
            self.assertEqual(combios.native_profile(other), profile)
            data[entry] ^= 1
            self.assertIsNone(combios.native_profile(data))
            result = combios_decompile.decompile(data)
            self.assertTrue(result['diagnostics'])
            self.assertEqual(result['parameters'], [])
            self.assertFalse(any(f['path'].startswith('combios.')
                                 for f in engine.export_document(bytes(data))['fields']))

    def test_only_the_first_image_and_real_variables_identify_an_interpreter(self) -> None:
        data = (FIXTURES / SAMPLES[1]).read_bytes()
        profile, routines = combios.native_interpreters(data)
        self.assertEqual(combios.native_profile(data + combios.MMIO_INTERPRETER), profile)
        # Move the location and I/O base variables to the start of the ROM.
        moved = bytearray(data)
        layout = next(item for item in json.loads(PROFILE_FILE.read_text()) if item['name'] == profile)
        for found, routine in zip(routines, layout['routines']):
            for variable in routine['variables']:
                if variable['name'] != 'device':
                    at = found['offset'] + variable['at']
                    moved[at:at + 2] = bytes((4 if variable['name'] == 'io_base' else 0, 0))
        self.assertIsNone(combios.native_profile(moved))

    def test_interpreters_are_found_at_any_address(self) -> None:
        found = {}
        for path in sorted(FIXTURES.iterdir()):
            if path.is_file() and path.stat().st_size <= 0x20000 and (name := combios.native_profile(path.read_bytes())):
                found[path.name] = name
        for name, (profile, parameters) in PROFILES.items():
            path = FIXTURES / name
            if path.exists():
                with self.subTest(name=name):
                    self.assertEqual(found.pop(name), profile)
                    fields = engine.export_document(path.read_bytes())['fields']
                    self.assertEqual(sum(field['path'].startswith('combios.') and '.operands.' not in field['path']
                                         for field in fields), parameters)
        others = [path.name for path in FIXTURES.iterdir() if R300_CARD.match(path.name) and path.name not in PROFILES]
        self.assertEqual(found, dict.fromkeys(others, 'R300'))

    def test_script_bytes_of_the_radedit_clock_calculation_are_read_only(self) -> None:
        for name in RADEDIT_CLOCKS:
            with self.subTest(name=name):
                source = (FIXTURES / name).read_bytes()
                document = engine.export_document(source)
                controls = document['bios']['radedit']
                clock = {*controls['timing'], *controls['inactive']}
                self.assertEqual(len(clock), 4)
                for field in document['fields']:
                    if field['path'].startswith('combios.') and field['editable']:
                        low = field['offset'] * 8 + field['low']
                        self.assertFalse(clock & {bit // 8 for bit in range(low, low + field['bits'])}, field['path'])
                        field['value'] ^= (1 << field['bits']) - 1
                for field in document['fields']:
                    if field['path'] == 'boot.mclk':
                        field['value'] = 30000
                clocks = engine.export_document(source)
                next(field for field in clocks['fields'] if field['path'] == 'boot.mclk')['value'] = 30000
                at = document['bios']['clock_control']['ref_fb']
                self.assertEqual(engine.import_document(document)[at:at + 3], engine.import_document(clocks)[at:at + 3])

    def test_incomplete_and_forged_documents_are_rejected(self) -> None:
        for name in SAMPLES:
            original = engine.export_document((FIXTURES / name).read_bytes())
            incomplete = copy.deepcopy(original)
            incomplete['fields'].pop()
            with self.assertRaises(BiosError):
                engine.import_document(incomplete)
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


if __name__ == '__main__':
    unittest.main()
