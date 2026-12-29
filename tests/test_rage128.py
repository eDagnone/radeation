"""Rage 128 clocks, memory timings and display settings."""
import unittest
from pathlib import Path

from radeation_cli import crt_modes, engine
from radeation_cli.precombios import rage128
from radeation_cli.binary import BiosError

BIOS = Path(__file__).resolve().parents[1] / 'bios'
FURY = 'video__ati_rage128__FuryMAXX_zerostate.VBI'
CLOCKS = {FURY: (11800, 14000), 'video__ati_rage128__Rage128gl_xpert128pci_zerostate.VBI': (9000, 9000),
          'video__ati_rage128__Rage128progl_zerostate.VBI': (12000, 12000),
          'video__ati_rage128__all-in-wonder128pci_zerostate.bin': (9000, 9000),
          'video__ati_rage128__mobility-m3_004.039.bin': (10500, 10500),
          'video__ati_rage128__mobility-m3_latitude-c600.bin': (10500, 10500),
          'video__ati_rage128__mobility-m4_inspiron-8000.bin': (10500, 10500),
          'video__ati_rage128__mobility-m4_latitude-c800.bin': (10500, 10500)}


def fields(data: bytes) -> dict[str, dict]:
    return {field['path']: field for field in engine.export_document(data)['fields']}


def edit(data: bytes, values: dict[str, object]) -> bytes:
    document = engine.export_document(data)
    for field in document['fields']:
        field['value'] = values.get(field['path'], field['value'])
    return engine.import_document(document)


class Rage128Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = (BIOS / FURY).read_bytes()

    def test_each_bios(self) -> None:
        for name, (sclk, mclk) in CLOCKS.items():
            with self.subTest(name):
                data = (BIOS / name).read_bytes()
                found = fields(data)
                self.assertEqual((found['boot.sclk']['value'], found['boot.mclk']['value']), (sclk, mclk))
                self.assertEqual({key: found['memory.timings.' + key]['value'] for key in ('tcl', 'trp', 'trcd', 'tras', 'trrd')},
                                 dict(tcl=3, trp=2, trcd=2, tras=5, trrd=1))
                self.assertEqual(engine.import_document(engine.export_document(data)), data)
                output = edit(data, {'boot.mclk': 15000, 'boot.sclk': 13000, 'display.refresh.1024x768': 1})
                self.assertEqual(len(output), len(data))
                self.assertEqual(sum(output[:output[2] * 512]) % 256, 0)
                changed = fields(output)
                self.assertEqual((changed['boot.sclk']['value'], changed['boot.mclk']['value']), (13000, 15000))
                # The code sets the clocks. PLL_Info has a copy.
                pll = next(table for table in engine.export_document(output)['bios']['tables'] if table['name'] == 'PLL_Info')
                self.assertEqual(output[pll['offset'] + 8:pll['offset'] + 12], (15000).to_bytes(2, 'little') + (13000).to_bytes(2, 'little'))

    def test_timings(self) -> None:
        output = edit(self.data, {'memory.timings.tcl': 2, 'memory.timings.trp': 1})
        # MEM_CNTL, EXT_MEM_CNTL and MEM_SDRAM_MODE_REG in the register list.
        self.assertEqual([output[at + 2:at + 6].hex() for at in (0x4ce, 0x4d8, 0x500)], ['004200c0', '59d50000', '21002100'])
        for key, value in (('tcl', 4), ('trrd', 0), ('trefi', 13)):
            with self.subTest(key), self.assertRaises(BiosError):
                edit(self.data, {'memory.timings.' + key: value})

    def test_clock_limits(self) -> None:
        for value in (1562, 25601):
            with self.subTest(value), self.assertRaisesRegex(BiosError, 'boot.mclk must be'):
                edit(self.data, {'boot.mclk': value})

    def test_clocks_need_the_code_that_sets_them(self) -> None:
        data = bytearray((BIOS / 'video__ati_rage128__Rage128progl_zerostate.VBI').read_bytes())
        found = rage128.CLOCKS.search(data)
        data[0xbf00:0xbf00 + len(found[0])] = found[0]  # A copy in the padding, whose calls lead nowhere.
        data[found.end() - 1] ^= 1
        data[-1] = (data[-1] - sum(data)) & 255
        self.assertFalse(fields(bytes(data))['boot.mclk']['editable'])

    def test_erased_mode_table_is_rejected(self) -> None:
        self.assertIsNone(crt_modes._check(b'\xff' * 0x100, dict(offset=0x80, count=1, stride=30)))

    def test_crt_modes(self) -> None:
        found = fields(self.data)
        prefix = next(path.rpartition('.')[0] for path, field in found.items()
                      if path.endswith('.pixclk') and field['value'] == 7875
                      and found[path.replace('pixclk', 'refresh_rate')]['value'] == 75)
        self.assertEqual([found[f'{prefix}.{key}']['value'] for key in ('h_total', 'h_sync_start', 'h_sync_width', 'v_total')],
                         [1312, 1040, 96, 800])
        values = {prefix + '.h_sync_width': 256, prefix + '.vsync_polarity': 1, prefix + '.pixclk': 8000}
        self.assertEqual({path: fields(edit(self.data, values))[path]['value'] for path in values}, values)
        for key, value in (('h_total', 2056), ('pixclk', 25001)):
            with self.subTest(key), self.assertRaisesRegex(BiosError, prefix):
                edit(self.data, {f'{prefix}.{key}': value})

    def test_subsystem_id_has_a_copy(self) -> None:
        output = edit(self.data, {'pci.subsystem_id': 0x1234})
        self.assertEqual((output[0x72:0x74], output[0x13a:0x13c]), (b'\x34\x12', b'\x34\x12'))


if __name__ == '__main__':
    unittest.main()
