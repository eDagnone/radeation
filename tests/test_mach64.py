"""Clocks, memory timings and display settings of mach64 BIOSes."""
import copy
import unittest
from pathlib import Path

from radeation_cli import engine
from radeation_cli.precombios import mach64
from radeation_cli.binary import BiosError

BIOS = Path(__file__).resolve().parents[1] / 'bios'
RAGE_PRO = 'video__mach64__ragepro_agp_113-49801-101_1998.bin'
CLOCKS = {  # Core and memory clocks, and whether each can be edited.
    'ATI Mach64 (PCI) (113-32103-102) (1995-08-03) (MX27C512).bin': (5650, 5650, False, True),
    'video__mach64__3d_rage.bin': (5800, 5800, False, True),
    'video__mach64__atimach64vt2pci.bin': (6300, 6300, False, True),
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
    'video__mach64__rage2c_optiplex-g1_3.096.bin': (7500, 8300, True, True),
    'video__mach64__rage2c_poweredge-6400_3.097.bin': (7500, 10000, True, True),
    'video__mach64__ragelt_armada-m300_4.184t.bin': (7500, 10000, True, True),
    'video__mach64__ragelt_inspiron-7000_4.150t.bin': (7500, 10000, True, True),
    'video__mach64__ragepro_optiplex-gx1_3.086.bin': (7500, 10000, True, True),
    'video__mach64__ragepro_pci_113-41902-106.bin': (7500, 10000, True, True),
    'video__mach64__ragepro_poweredge-2300.bin': (7500, 10000, True, True),
    'video__mach64__ragepro_poweredge-6300.bin': (7500, 10000, True, True),
    'video__mach64__ragepro_poweredge-6300_3.089.bin': (7500, 10000, True, True),
    'video__mach64__ragelt_armada-6500_4.149t.bin': (7500, 10000, True, True),
    'video__mach64__ragexl_agp_113-66901-100_truncated.bin': (8000, 6300, False, True),
    'video__mach64__ragexl_pci_113-72307-100.bin': (8000, 6300, False, True),
    'video__mach64__ragexl_poweredge-1400_4.333.bin': (8300, 6250, False, True),
    'video__mach64__ragexl_poweredge-1550_4.328.bin': (8000, 6000, False, True),
    'video__mach64__ragexl_poweredge-1650_4.333.bin': (8300, 6250, False, True),
    'video__mach64__ragexl_poweredge-2500_4.328.bin': (8000, 6300, False, True),
}
MOBILITY = tuple(f'video__mach64__ragemobility_{name}.bin' for name in (
    '4.225t', 'armada-e500_4.242t', 'armada-m700_4.240t', 'inspiron-7500_4.208t', 'inspiron-7500_4.215t', 'latitude-cpx_4.244t',
    'presario-800_4.218', 'presario-1200_4.220t', 'thinkpad-a21e_4.241', 'thinkpad-a21m_4.241t', 'thinkpad-x20_4.241'))


def fields(data: bytes) -> dict[str, dict]:
    return {field['path']: field for field in engine.export_document(data)['fields']}


def edit(data: bytes, **values: int) -> bytes:
    document = engine.export_document(data)
    by_name = {field['path'].rsplit('.', 1)[1]: field for field in document['fields']
               if not field['path'].startswith('display.modes.')}
    for name, value in values.items():
        by_name[name]['value'] = value
    return engine.import_document(document)


def edit_paths(data: bytes, values: dict[str, object]) -> bytes:
    document = engine.export_document(data)
    for field in document['fields']:
        field['value'] = values.get(field['path'], field['value'])
    return engine.import_document(document)


def with_device(data: bytes, device: int) -> bytes:
    """Change the PCI device ID and fix the checksum."""
    result = bytearray(data)
    offset = int.from_bytes(data[0x18:0x1a], 'little') + 6
    result[offset:offset + 2] = device.to_bytes(2, 'little')
    size = data[2] * 512
    result[size - 1] = (result[size - 1] - sum(result[:size])) & 255
    return bytes(result)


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
                    clock = min(11000, found['boot.mclk']['maximum'])  # The 264CT stops at 81.46 MHz.
                    output = edit(data, mclk=clock)
                    self.assertEqual(sum(output[:output[2] * 512]) % 256, 0)
                    self.assertEqual(fields(output)['boot.mclk']['value'], clock)
                    # No constant that sets the old clock may remain.
                    old = mclk.to_bytes(2, 'little')
                    for code in (*(b'\xbb' + old + jump for jump in (b'\xb1', b'\xe9', b'\xeb')), b'\xba' + old + b'\xf7\xe2'):
                        self.assertNotIn(code, output)
                    if name.startswith('video__mach64__ragexl'):
                        continue  # An edit also corrects the listed core clock.
                    self.assertEqual(edit(output, mclk=mclk), data)

    def test_264ct(self) -> None:
        data = (BIOS / 'video__mach64__mach64-68b110b8cddfd546595673.bin').read_bytes()
        found = {path: field['value'] for path, field in fields(data).items()}
        # The clocks in the frequency table for drivers (50.50 MHz) are not those that this BIOS sets.
        self.assertEqual((found['boot.sclk'], found['boot.mclk'], found['memory.timings.trc'], found['pll.source.1']),
                         (5410, 5410, 2, 2832))
        values = {'boot.mclk': 6000, 'memory.timings.trc': 3, 'pll.source.1': 3000}
        output = edit_paths(data, values)
        found = fields(output)
        self.assertEqual({path: found[path]['value'] for path in values}, values)
        self.assertEqual(found['boot.sclk']['value'], 6000)
        self.assertEqual(output[0x8000:], output[:0x8000])  # This dump holds the BIOS twice.
        self.assertEqual(edit_paths(output, {'boot.mclk': 5410, 'memory.timings.trc': 2, 'pll.source.1': 2832}), data)

    def test_rage_mobility_clock(self) -> None:
        for name in MOBILITY:
            with self.subTest(name):
                data = (BIOS / name).read_bytes()
                found = fields(data)
                self.assertEqual((found['boot.sclk']['value'], found['boot.mclk']['value']), (8300, 12500))
                self.assertFalse(found['boot.sclk']['editable'])
                output = edit(data, mclk=11100)
                self.assertEqual(fields(output)['boot.sclk']['value'], 7400)
                self.assertEqual(sum(output) % 256, 0)
                # No code that loads the old clock into BX or DX for the PLL or the display FIFO may remain.
                for code in (b'\x50\xbb\xd4\x30', b'\xbb\xd4\x30\x50', b'\x74\x05\xbb\xd4\x30', b'\xbb\xd4\x30\x2e\x8a',
                             b'\xf6\xe4\xba\xd4\x30', b'\xd4\x30\x01'):
                    self.assertNotIn(code, output)
                for clock in (2952, 23598):
                    edit(data, mclk=clock)
                for clock in (2951, 23599):
                    with self.assertRaisesRegex(BiosError, 'boot.mclk must be'):
                        edit(data, mclk=clock)

    def test_rage_mobility_timings(self) -> None:
        # The two BIOSes of the Inspiron have only the timings for 64-bit memory, and the A21e only those for 32-bit memory.
        for name in MOBILITY:
            found = fields((BIOS / name).read_bytes())
            single = 'inspiron' in name or 'a21e' in name
            prefixes = ('memory.timings',) if single else ('memory.sets.4.timings', 'memory.sets.6.timings')
            values = [{key: found[f'{prefix}.{key}']['value'] for key in ('tcl', 'trp', 'trcd', 'tr2w', 'twr', 'tras', 'trefi')}
                      for prefix in prefixes]
            # Some BIOSes set a shorter tRAS and the refresh rate for 125 MHz for 64-bit memory.
            later = any(model in name for model in ('presario-1200', 'thinkpad'))
            expected = [dict(tcl=3, trp=2, trcd=2, tr2w=1, twr=1, tras=5 if later else 6, trefi=12 if later else 0),
                        dict(tcl=2, trp=2, trcd=2, tr2w=0, twr=1, tras=6, trefi=1)]
            self.assertEqual(values, expected[1:] if 'a21e' in name else expected[:len(prefixes)], name)
        data = (BIOS / MOBILITY[0]).read_bytes()
        self.assertEqual(differences(data, edit_paths(data, {'memory.sets.4.timings.trp': 1, 'memory.sets.6.timings.trefi': 12})),
                         {0xe90f: 0x79, 0xe945: 0xc6})
        # Without the code that selects a list, its memory type is unknown.
        changed = bytearray(data)
        changed[mach64.MOBILITY_LISTS.search(data).start()] ^= 1
        changed[-1] = (changed[-1] - sum(changed)) & 255
        self.assertFalse(any('.timings.' in path for path in fields(bytes(changed))))

    def test_reduced_clocks_of_the_rage_mobility_are_kept(self) -> None:
        def clocks(data: bytes, *offsets: int) -> list[int]:
            return [int.from_bytes(data[at:at + 2], 'little') for at in offsets]

        # The X20 has two pairs of clocks. The code that selects one also updates the frequency table.
        output = edit((BIOS / 'video__mach64__ragemobility_thinkpad-x20_4.241.bin').read_bytes(), mclk=11100)
        self.assertEqual(clocks(output, 0xbff, 0xe4e, 0xeb1, 0xebe, 0xec5), [11100, 11100, 11100, 7400, 11100])
        self.assertEqual(clocks(output, 0xe75, 0xed2, 0xedf, 0xee6), [11500, 11500, 7600, 11500])
        # The Presario lowers the clocks of one board.
        output = edit((BIOS / 'video__mach64__ragemobility_presario-1200_4.220t.bin').read_bytes(), mclk=11100)
        self.assertEqual(clocks(output, 0x505, 0x79e, 0x7b1, 0x7b8), [11100, 10500, 7000, 10500])

    def test_rage_xl_with_a_setup_script(self) -> None:
        """The script of these BIOSes has the values that the other Rage XL BIOSes have in a table."""
        reference = fields((BIOS / 'video__mach64__ragexl_pci_113-72301-101.bin').read_bytes())
        for name, clocks, entries in (('pci_113-72307-100', (0x640, 0x75c, 0x98e, 0x5db9), (0xa4c, 0xa6e)),
                                      ('agp_113-66901-100_truncated', (0x648, 0x766, 0x998, 0x5da5), (0xa27, 0xa49))):
            with self.subTest(name):
                data = (BIOS / f'video__mach64__ragexl_{name}.bin').read_bytes()
                found = fields(data)
                self.assertEqual({path: field['value'] for path, field in found.items() if '.timings.' in path},
                                 {path: field['value'] for path, field in reference.items() if '.timings.' in path})
                self.assertEqual(differences(data, edit(data, trp=1)), {entry + 8: 0x59 for entry in entries})
                output = edit(data, mclk=7200)
                self.assertEqual(fields(output)['boot.sclk']['value'], 9600)
                self.assertEqual([int.from_bytes(output[i:i + 2], 'little') for i in clocks], [7200] * 4)

    def test_rage_xl_timings_of_two_memory_types(self) -> None:
        data = (BIOS / 'video__mach64__ragexl_poweredge-2500_4.328.bin').read_bytes()
        found = fields(data)
        self.assertEqual({path: field['group'] for path, field in found.items() if path.endswith('.timings.tras')},
                         {'memory.sets.4.timings.tras': 'Memory timings, 64-bit SDRAM',
                          'memory.sets.6.timings.tras': 'Memory timings, 32-bit SDRAM'})
        self.assertEqual(differences(data, edit_paths(data, {'memory.sets.4.timings.tras': 4})), {0x174: 0x14})
        self.assertEqual(differences(data, edit_paths(data, {'memory.sets.6.timings.tras': 5})), {0x182: 0x15, 0x190: 0x15})

    def test_reduced_clocks_of_the_lt_pro_are_kept(self) -> None:
        data = (BIOS / 'video__mach64__ragelt_armada-m300_4.184t.bin').read_bytes()
        output = edit(data, sclk=8000, mclk=11000)
        self.assertEqual([int.from_bytes(output[at:at + 2], 'little') for at in (0x87f8, 0x87fe, 0x8816, 0x881c)],
                         [6700, 6700, 11000, 8000])

    def test_chips_that_share_a_layout(self) -> None:
        """No BIOS of these chips was available, so this changes the device ID of a related one."""
        for name, devices in ((MOBILITY[0], (0x4c4e, 0x4c53)),
                              ('video__mach64__rage2c_agp_113-49302-100.bin', (0x4c47,)),
                              ('video__mach64__ragexl_pci_113-72301-101.bin', (0x474c, 0x474e, 0x474f, 0x4753))):
            data = (BIOS / name).read_bytes()
            for device in devices:
                with self.subTest(name, device=hex(device)):
                    changed = with_device(data, device)
                    self.assertTrue(mach64.supports(changed))
                    found = fields(changed)
                    self.assertEqual(found.keys(), fields(data).keys())
                    self.assertEqual(found['boot.mclk']['editable'], True)

    def test_any_device_id_opens(self) -> None:
        """No BIOS of the 264VT3, 264VT4 and 264LT was available. X.org's driver gives them the fields of the Rage II."""
        pro = {'memory.timings.' + path for path, *_ in mach64.PRO_TIMINGS}
        for name in (*CLOCKS, *MOBILITY):
            data = (BIOS / name).read_bytes()
            expected = fields(data).keys()
            if data[0x43] == 0x3c:  # Only the PCI ID tells a Rage Pro from a Rage II.
                expected -= pro
            for device in (0x5655, 0x5656, 0x4c54, 0x4c99):
                with self.subTest(name, device=hex(device)):
                    changed = with_device(data, device)
                    document = engine.export_document(changed)
                    self.assertEqual({field['path'] for field in document['fields']}, expected)
                    self.assertEqual(engine.import_document(document), changed)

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
        # The 36 KB images have no safe space for the routine.
        self.assertEqual(found, {name for name in CLOCKS if 'ragepro' in name or '61801' in name}
                         - {'video__mach64__ragepro_optiplex-gx1_3.086.bin', 'video__mach64__ragepro_poweredge-6300_3.089.bin'})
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

    def test_rage_xl_runs_the_core_at_four_thirds_of_the_memory_clock(self) -> None:
        data = (BIOS / 'video__mach64__ragexl_pci_113-72301-101.bin').read_bytes()
        found = fields(data)
        self.assertEqual((found['boot.sclk']['value'], found['boot.mclk']['value']), (8000, 6300))
        self.assertFalse(found['boot.sclk']['editable'])
        output = edit(data, mclk=7200)
        self.assertEqual(fields(output)['boot.sclk']['value'], 9600)
        self.assertEqual([int.from_bytes(output[i:i + 2], 'little') for i in (0x504, 0x62d, 0x85e, 0x5b99)], [7200] * 4)
        # Both memory sizes have their own copy of the timings.
        self.assertEqual(differences(data, edit(data, trp=1)), {0x875: 0x59, 0x883: 0x59})
        self.assertFalse(found['memory.timings.tcl']['editable'])

    def test_first_generation_timings(self) -> None:
        data = (BIOS / 'video__mach64__3d_rage.bin').read_bytes()
        self.assertEqual({name: fields(data)['memory.timings.' + name]['value']
                          for name in ('trefi', 'trfc', 'trp', 'trcd', 'tras')},
                         dict(trefi=0, trfc=4, trp=3, trcd=0, tras=0))
        self.assertEqual(differences(data, edit(data, trefi=1, trp=2)), {0x7ad9: 0x0c})

    def test_refresh_defaults(self) -> None:
        found = fields(self.data)
        labels = {key.rsplit('.', 1)[1]: next(c['label'] for c in field['choices'] if c['value'] == field['value'])
                  for key, field in found.items() if key.startswith('display.refresh.')}
        self.assertEqual(labels, {'640x480': '60 Hz', '800x600': '60 Hz', '1024x768': '60 Hz', '1280x1024': '43 Hz'})
        output = edit_paths(self.data, {'display.refresh.640x480': 0x20, 'display.refresh.1024x768': 1})
        self.assertEqual(differences(self.data, output), {0x5ef5: 0x20, 0x5efd: 1})
        # The 3D Rage has no 85 Hz modes.
        older = fields((BIOS / 'video__mach64__3d_rage.bin').read_bytes())['display.refresh.1024x768']
        self.assertEqual([choice['label'] for choice in older['choices']], ['87 Hz interlaced', '60 Hz', '70 Hz', '75 Hz'])

    def test_crt_modes_match_vesa_dmt(self) -> None:
        found = fields(self.data)
        modes = {}
        for path, field in found.items():
            if path.startswith('display.modes.'):
                index, key = path.split('.')[2:]
                modes.setdefault(index, {})[key] = field['value']
        self.assertEqual(len(modes), 25)
        mode = next(m for m in modes.values() if (m['h_active'], m.get('refresh_rate')) == (1024, 75))
        self.assertEqual(mode, dict(mode_num=0x55, refresh_rate=75, h_total=1312, h_active=1024, h_sync_start=1040,
                                    h_sync_width=96, v_total=800, v_active=768, v_sync_start=769, v_syncwidth=3,
                                    pixclk=7875, hsync_polarity=0, vsync_polarity=0, interlace=0, double_scan=0))

    def test_crt_mode_edits(self) -> None:
        prefix = next(path.rpartition('.')[0] for path, field in fields(self.data).items()
                      if path.endswith('.pixclk') and field['value'] == 7875)
        start = fields(self.data)[prefix + '.mode_num']['offset'] - 3
        values = {prefix + '.h_total': 1328, prefix + '.v_total': 806, prefix + '.pixclk': 8030,
                  prefix + '.hsync_polarity': 1}
        output = edit_paths(self.data, values)
        self.assertEqual({offset - start: value for offset, value in differences(self.data, output).items()},
                         {6: 165, 9: 0x2c, 10: 0x25, 18: 0x5e, 19: 0x1f})
        self.assertEqual({path: fields(output)[path]['value'] for path in values}, values)
        # The BIOS sets bit 8 of the total if the low byte does not exceed the active width.
        wide = edit_paths(self.data, {prefix + '.h_total': 2056})
        self.assertEqual(wide[start + 6], 0)
        self.assertEqual(fields(wide)[prefix + '.h_total']['value'], 2056)
        for key, value in (('h_total', 1329), ('h_total', 1128), ('h_total', 3080), ('h_sync_start', 1024), ('h_sync_width', 0),
                           ('v_total', 771), ('v_sync_start', 767), ('pixclk', 23501), ('pixclk', True), ('h_active', 1032)):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(BiosError, prefix):
                edit_paths(self.data, {f'{prefix}.{key}': value})

    def test_wide_modes_of_the_rage_xl(self) -> None:
        found = fields((BIOS / 'video__mach64__ragexl_pci_113-72301-101.bin').read_bytes())
        totals = [found[path.replace('h_active', 'h_total')]['value'] for path, field in found.items()
                  if path.endswith('.h_active') and field['value'] == 1600]
        self.assertEqual(totals, [2160, 2048])

    def test_every_pci_mach64_bios_has_display_settings(self) -> None:
        count = 0
        for path in sorted(BIOS.glob('video__mach64__*')):
            data = path.read_bytes()
            if mach64.supports(data):
                with self.subTest(path.name):
                    count += 1
                    found = fields(data)
                    self.assertLessEqual({'display.font.8x8', 'display.font.8x16', 'display.refresh.1024x768',
                                          'display.modes.19.pixclk', 'pci.vendor_id'}, found.keys())
        self.assertGreater(count, 40)

    def test_font_edits_update_the_alternate_glyphs(self) -> None:
        field = fields(self.data)['display.font.8x16']
        alternate = field['glyph_aliases'][0]
        font = bytearray.fromhex(field['value'])
        font[alternate['glyph'] * 16:alternate['glyph'] * 16 + 16] = bytes(range(16))
        output = edit_paths(self.data, {'display.font.8x16': font.hex()})
        self.assertEqual(output[alternate['offset']:alternate['offset'] + 16], bytes(range(16)))

    def test_subsystem_id(self) -> None:
        output = edit_paths(self.data, {'pci.subsystem_id': 0x84})
        self.assertEqual(differences(self.data, output), {0x13c: 0x84, 0x13d: 0})
        # The Rage XL has a second copy. The Rage II header is too short for the ID.
        xl = (BIOS / 'video__mach64__ragexl_pci_113-72301-101.bin').read_bytes()
        self.assertEqual(edit_paths(xl, {'pci.subsystem_id': 0x1234})[0x4c:0x4e], b'\x34\x12')
        self.assertNotIn('pci.subsystem_id', fields((BIOS / 'video__mach64__3d_rage_ii.bin').read_bytes()))

    def test_unknown_layouts_are_rejected(self) -> None:
        with self.assertRaisesRegex(BiosError, 'checksum'):
            engine.export_document(self.data[:-1] + b'\0')
        self.assertFalse(mach64.supports((BIOS / 'ati-radeon-7200-32mb-sdr.BIN').read_bytes()))

    def test_truncated_memory_list_is_ignored(self) -> None:
        data = bytearray((BIOS / 'video__mach64__ragexl_pci_113-72301-101.bin').read_bytes())
        data[data.find(b'$MEM')] = 0
        data[-6:] = b'$MEM\x0e\0'
        data[0x4000] = (data[0x4000] - sum(data)) & 255
        self.assertFalse(any(path.startswith('memory.timings.') for path in fields(bytes(data))))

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
