import os
from pathlib import Path
import unittest

from radeation_cli.binary import BiosError, Image
from radeation_cli.gcn_fields import Fields
from radeation_cli.gcn_commands import parse

ROOT = Path(os.environ.get('RADEATION_TEST_ROOT', Path(__file__).resolve().parents[1]))
ROM = ROOT / 'bios/HD7970.XFX.3072.120715.rom'


def fields_for(data: bytes | bytearray) -> list[dict]:
    fields = Fields(data)
    parse(Image(data), fields)
    return fields.items


class CommandTests(unittest.TestCase):
    def test_original_fan_and_clock_registers_are_editable(self) -> None:
        fields = fields_for(ROM.read_bytes())
        editable = [field for field in fields if field['editable']]
        self.assertEqual(len(editable), 20)
        fan = {field['name']: field for field in editable}
        self.assertEqual(fan['FDO_STATIC_DUTY']['value'], 47)
        self.assertEqual(fan['FDO_PWM_MODE']['value'], 2)
        self.assertEqual(fan['CG_CLKPIN_CNTL_OSC_EN']['value'], 1)

    def test_instruction_reordering_moves_fields_with_register_operands(self) -> None:
        raw = bytearray(ROM.read_bytes())
        t = Image(raw).table('command', 57)
        start = t['offset'] + 9
        before = {field['name']: field for field in fields_for(raw)}
        raw[start:start + 16] = raw[start + 8:start + 16] + raw[start:start + 8]
        after = {field['name']: field for field in fields_for(raw)}
        self.assertEqual(after['CG_FDO_CTRL0']['offset'], before['CG_FDO_CTRL0']['offset'] + 8)
        self.assertEqual(after['CG_FDO_CTRL1']['offset'], before['CG_FDO_CTRL1']['offset'] - 8)
        self.assertEqual(after['FDO_STATIC_DUTY']['value'], before['FDO_STATIC_DUTY']['value'])

    def test_empty_fan_command_has_no_fabricated_fan_values(self) -> None:
        raw = (ROOT / 'bios/RX580.Asus.8192.170328.rom').read_bytes()
        self.assertFalse(any(field['group'] == 'Fan initialization registers'
                             for field in fields_for(raw)))

    def test_truncated_command_operand_fails(self) -> None:
        raw = bytearray(ROM.read_bytes())
        t = Image(raw).table('command', 57)
        raw[t['offset']:t['offset'] + 2] = (7).to_bytes(2, 'little')
        with self.assertRaisesRegex(BiosError, 'command operand'):
            fields_for(raw)




class IndirectClockTests(unittest.TestCase):
    def execute(self, data: bytes) -> list[tuple[int, int, str, int, int]]:
        from radeation_cli.atom_decompile import decompile_rom
        from tools.gcn_oracle.execute_atom_ir import Machine
        machine = Machine(data, decompile_rom(data, 71).to_dict())
        machine.call(71)
        result = machine.result()
        self.assertEqual(result.classification, 'complete')
        return result.writes

    def test_every_added_control_changes_only_its_executed_register_bits(self) -> None:
        from radeation_cli import gcn
        names = ('R7260X.Asus.2048.140611.rom', 'R9290X.Asus.4096.140805.rom',
                 'R9380X.Asus.4096.151105.rom', 'R9285.Gigabyte.2048.F4.rom',
                 'RX480.MSI.8192.161128_1.rom', 'RX580.Asus.8192.170328.rom')
        for name in names:
            data = (ROOT / 'bios' / name).read_bytes()
            original = self.execute(data)
            document = gcn.export_document(data)
            controls = [f for f in document['fields'] if '/smc/' in f['path'] and f['editable']]
            self.assertEqual(len(controls), 14)
            self.assertEqual(gcn.import_document(document), data)
            for control in controls:
                with self.subTest(rom=name, field=control['name']):
                    old = control['value']
                    control['value'] ^= (1 << control['bits']) - 1
                    changed = gcn.import_document(document)
                    control['value'] = old
                    allowed = {0x21, *range(control['offset'], control['offset'] + control['size'])}
                    self.assertTrue(all(i in allowed for i, (a, b) in enumerate(zip(data, changed)) if a != b))
                    trace = self.execute(changed)
                    expected = list(original)
                    site = int(control['path'].split('/')[4])
                    position = next(i for i, w in enumerate(original) if w[1] == site and w[3] == 0x83)
                    event = original[position]
                    mask = ((1 << control['bits']) - 1) << control['low']
                    expected[position] = (*event[:4], event[4] ^ mask)
                    self.assertEqual(trace, expected)

    def test_unproven_transport_selector_and_device_do_not_get_clock_fields(self) -> None:
        data = (ROOT / 'bios/RX580.Asus.8192.170328.rom').read_bytes()
        self.assertEqual(len([f for f in fields_for(data) if '/smc/' in f['path']]), 16)
        image = Image(data)
        indirect = image.table('data', 23)
        method = bytes.fromhex('0282000610000003820008200000038300097600')
        offset = data.index(method, indirect['offset'], indirect['offset'] + indirect['size'])
        mutations = ((offset + 10, 7),  # Different source for the IIO write.
                     (offset + len(method) - 1, 1),  # Different method terminator.
                     (image.pcir + 6, 0),  # No audited chip identity.
                     (image.table('command', 71)['offset'] + 29, 0xc1))  # Different selector high byte.
        for offset, value in mutations:
            raw = bytearray(data)
            raw[offset] = value
            with self.subTest(offset=offset):
                self.assertFalse(any('/smc/' in f['path'] for f in fields_for(raw)))

    def test_command_descriptions_explain_encoded_initialization_operands(self) -> None:
        fields = fields_for(ROM.read_bytes())
        self.assertTrue(all('description' in f for f in fields if f['editable']))

    def test_partial_literal_does_not_fabricate_unwritten_fields(self) -> None:
        raw = bytearray((ROOT / 'bios/RX580.Asus.8192.170328.rom').read_bytes())
        table = Image(raw).table('command', 71)
        # Select SMC c050xxxx, then replace only bits 7:0 of CG_CLKPIN_CNTL_2.
        body = bytes.fromhex('37000001058200040250c03705000125a401095b')
        raw[table['offset']:table['offset'] + 2] = (6 + len(body)).to_bytes(2, 'little')
        raw[table['offset'] + 6:table['offset'] + 6 + len(body)] = body
        fields = [f for f in fields_for(raw) if '/smc/' in f['path']]
        self.assertEqual({f['name'] for f in fields},
                         {'CG_CLKPIN_CNTL_2', 'ENABLE_XCLK', 'FORCE_BIF_REFCLK_EN'})
        self.assertTrue(all(f['size'] == 1 for f in fields))
        enable = next(f for f in fields if f['name'] == 'ENABLE_XCLK')
        self.assertIn('Enable XCLK', enable['description'])

    def test_non_move_selector_write_invalidates_indirect_address_proof(self) -> None:
        raw = bytearray((ROOT / 'bios/RX580.Asus.8192.170328.rom').read_bytes())
        table = Image(raw).table('command', 71)
        # CLEAR the SMC selector after its full immediate assignment.
        body = bytes.fromhex('37000001058200040250c0540582003705000105a401090040005b')
        raw[table['offset']:table['offset'] + 2] = (6 + len(body)).to_bytes(2, 'little')
        raw[table['offset'] + 6:table['offset'] + 6 + len(body)] = body
        self.assertFalse(any('/smc/' in f['path'] for f in fields_for(raw)))


if __name__ == '__main__':
    unittest.main()
