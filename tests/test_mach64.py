"""Rage Pro family clocks and memory timings."""
import copy
import unittest
from pathlib import Path

from radeation_cli import engine, mach64
from radeation_cli.binary import BiosError

BIOS = Path(__file__).resolve().parents[1] / 'bios'
RAGE_PRO = 'video__mach64__ragepro_agp_113-49801-101_1998.bin'
CLOCKS = {  # Core and memory clocks, and whether each can be edited.
    'ATI 3D Rage II (PCI) (109-37900-00) (1996-11-06) (ST M27C512).BIN': (6700, 6700, False, True),
    'ATI 3D Rage II+DVD (PCI) (113-40109-100) (1997-10-03) (MX27C512).bin': (6700, 6700, False, True),
    'video__mach64__3d_rage_ii.bin': (6700, 6700, False, True),
    'video__mach64__rage2c_agp_113-48301-100.bin': (6600, 6600, False, True),
    'video__mach64__rage2c_pci_113-61801-101.bin': (7500, 8300, True, True),
    'video__mach64__ragelt_agp_113-55702-100.bin': (7500, 10000, True, True),
    'video__mach64__ragepro_agp_113-40212-103.bin': (7500, 10000, True, True),
    'video__mach64__ragepro_agp_113-49801-101_2000.bin': (7500, 10000, True, True),
    'video__mach64__ragepro_agp_turbo_3.091.bin': (7500, 10000, True, True),
    'video__mach64__ragepro_pci_113-41901-104.bin': (7500, 10000, True, True),
    RAGE_PRO: (7500, 10000, True, True),
}


def fields(data: bytes) -> dict[str, dict]:
    return {field['path']: field for field in engine.export_document(data)['fields']}


def edit(data: bytes, **values: int) -> bytes:
    document = engine.export_document(data)
    by_name = {field['path'].rsplit('.', 1)[1]: field for field in document['fields']}
    for name, value in values.items():
        by_name[name]['value'] = value
    return engine.import_document(document)


def differences(before: bytes, after: bytes) -> dict[int, int]:
    """Return the changed bytes except for the checksum in the last byte."""
    assert len(before) == len(after)
    return {i: new for i, (old, new) in enumerate(zip(before[:-1], after)) if old != new}


class Mach64Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = (BIOS / RAGE_PRO).read_bytes()

    def test_clocks_of_each_layout(self) -> None:
        for name, (sclk, mclk, sclk_editable, mclk_editable) in CLOCKS.items():
            with self.subTest(name):
                data = (BIOS / name).read_bytes()
                found = fields(data)
                self.assertEqual((found['boot.sclk']['value'], found['boot.mclk']['value']), (sclk, mclk))
                self.assertEqual((found['boot.sclk']['editable'], found['boot.mclk']['editable']),
                                 (sclk_editable, mclk_editable))
                self.assertEqual(engine.import_document(engine.export_document(data)), data)
                if mclk_editable:
                    output = edit(data, mclk=11000)
                    self.assertEqual(sum(output[:output[2] * 512]) % 256, 0)
                    self.assertEqual(fields(output)['boot.mclk']['value'], 11000)
                    # No constant that sets the old clock may remain.
                    old = mclk.to_bytes(2, 'little')
                    for code in (*(b'\xbb' + old + jump for jump in (b'\xb1', b'\xe9', b'\xeb')), b'\xba' + old + b'\xf7\xe2'):
                        self.assertNotIn(code, output)
                    self.assertEqual(edit(output, mclk=mclk), data)

    def test_core_and_memory_dividers_of_one_pll(self) -> None:
        data = (BIOS / 'video__mach64__ARS2D.bin').read_bytes()
        found = fields(data)
        self.assertEqual((found['boot.sclk']['value'], found['boot.mclk']['value']), (6225, 8300))
        self.assertFalse(found['boot.sclk']['editable'])
        output = edit(data, mclk=9000)
        self.assertEqual(fields(output)['boot.sclk']['value'], 6750)
        # The PLL code takes the core clock. The original passes the memory clock in the two later calls.
        self.assertEqual([int.from_bytes(output[i:i + 2], 'little') for i in (0x44b, 0x501, 0x507, 0x591b)],
                         [6750, 6750, 6750, 9000])
        self.assertEqual(sum(output) % 256, 0)
        self.assertEqual(fields(edit(output, mclk=8300))['boot.sclk']['value'], 6225)
        edit(data, mclk=14811)
        for value in (14812, 3703):
            with self.subTest(value), self.assertRaisesRegex(BiosError, 'boot.mclk must be'):
                edit(data, mclk=value)

    def test_timings_match_the_published_cl2_bios(self) -> None:
        """RagePro_CL2_PLCC32_100MHz.BIN from https://www.vogons.org/download/file.php?id=251407"""
        found = fields(self.data)
        self.assertEqual({name: found['memory.timings.' + name]['value']
                          for name in ('tcl', 'trp', 'trcd', 'twr', 'tras', 'trefi', 'tr2w')},
                         dict(tcl=3, trp=2, trcd=2, twr=1, tras=5, trefi=7, tr2w=1))
        output = edit(self.data, tcl=2, trcd=1, tras=4, trefi=6)
        self.assertEqual(differences(self.data, output), {0x7ca8: 0x63, 0x7ca9: 0x36, 0x7cac: 0x64, 0x7cb1: 0x08})

    def test_extended_range_matches_the_published_118mhz_fix(self) -> None:
        """RagePro_118MHzFix_StockTimings.BIN from the same archive"""
        output = edit(self.data, mclk_divider=0)
        routine = bytes.fromhex('8bc3ba1f00f7e205980583d200bb300bf7f38ad88af9c3')
        self.assertEqual(differences(self.data, output),
                         {0x414: 0, 0x46f: 0xef, 0x470: 0x78, **dict(enumerate(routine, 0x7d60))})
        faster = edit(output, mclk=13300)
        self.assertEqual(faster, edit(self.data, mclk_divider=0, mclk=13300))
        with self.assertRaisesRegex(BiosError, 'boot.mclk must be'):
            edit(faster, mclk_divider=1)
        self.assertEqual(edit(faster, mclk_divider=1, mclk=10000), self.data)

    def test_extended_range_needs_space_that_stays_in_memory(self) -> None:
        # The 64 KB LT Pro BIOS clears its unused upper part, and the IIC core follows the memory PLL.
        for name in ('video__mach64__ragelt_agp_113-55702-100.bin', 'video__mach64__rage2c_agp_113-48301-100.bin'):
            self.assertNotIn('boot.mclk_divider', fields((BIOS / name).read_bytes()))
        full = bytearray(self.data)
        full[-0x100:-1] = bytes(0xff)
        full[-1] = -sum(full[:-1]) & 255
        self.assertNotIn('boot.mclk_divider', fields(bytes(full)))

    def test_clock_limits(self) -> None:
        edit(self.data, sclk=11825, mclk=11825)
        for values in (dict(mclk=11826), dict(sclk=11826), dict(sclk=1475), dict(mclk_divider=2),
                       dict(mclk_divider=0, mclk=23501), dict(tcl=4), dict(tcl=True), dict(reference=1431)):
            with self.subTest(values), self.assertRaises(BiosError):
                edit(self.data, **values)

    def test_memory_pll_only_where_the_divider_can_change(self) -> None:
        found = {name for name in CLOCKS if mach64.memory_pll(engine.export_document((BIOS / name).read_bytes()))}
        self.assertEqual(found, {name for name in CLOCKS if 'ragepro' in name or '61801' in name})
        self.assertIsNone(mach64.memory_pll(engine.export_document((BIOS / 'ati-radeon-7200-32mb-sdr.BIN').read_bytes())))

    def test_memory_pll_settings(self) -> None:
        for data in (self.data, edit(self.data, mclk_divider=0, mclk=13300)):
            pll = mach64.memory_pll(engine.export_document(data))
            self.assertEqual((pll.reference, pll.reference_divider, pll.maximums), (1432, 31, {2: 11825, 1: 23500}))
        self.assertEqual([pll.output_divider(clock) for clock in (10000, 11825, 11826, 23500)], [2, 2, 1, 1])
        self.assertEqual((pll.feedback(10000, 2), pll.feedback(10000, 1), pll.feedback(12500, 1)), (0xd8, 0x6c, 0x87))
        for divider, maximum in pll.maximums.items():
            for feedback in range(0x80, pll.feedback(maximum, divider) + 1):
                self.assertEqual(pll.feedback(round(pll.clock(feedback, divider)), divider), feedback)

    def test_cas_latency_needs_the_mode_register(self) -> None:
        self.assertFalse(fields((BIOS / 'video__mach64__rage2c_agp_113-48301-100.bin').read_bytes())
                         ['memory.timings.tcl']['editable'])

    def test_unknown_layouts_are_rejected(self) -> None:
        with self.assertRaisesRegex(BiosError, 'memory register list'):
            engine.export_document((BIOS / 'video__mach64__3d_rage.bin').read_bytes())
        with self.assertRaisesRegex(BiosError, 'checksum'):
            engine.export_document(self.data[:-1] + b'\0')
        self.assertFalse(mach64.supports((BIOS / 'ati-radeon-7200-32mb-sdr.BIN').read_bytes()))

    def test_metadata_is_checked(self) -> None:
        document = copy.deepcopy(engine.export_document(self.data))
        document['fields'][0]['offset'] += 1
        with self.assertRaisesRegex(BiosError, 'metadata changed'):
            engine.import_document(document)

    def test_trailing_data_is_preserved(self) -> None:
        padded = self.data + b'\xff' * 0x8000
        output = edit(padded, mclk=11000)
        self.assertEqual(output, edit(self.data, mclk=11000) + b'\xff' * 0x8000)


if __name__ == '__main__':
    unittest.main()
