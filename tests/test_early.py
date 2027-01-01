"""ATI cards from before the Rage: mach64 GX, Mach32, Mach8, VGA Wonder and EGA Wonder."""
import contextlib
import io
import itertools
import tempfile
import unittest
from pathlib import Path

from radeation_cli.precombios import early, vga_modes
from radeation_cli import engine
from radeation_cli.__main__ import main
from radeation_cli.binary import BiosError

BIOS = Path(__file__).resolve().parents[1] / 'bios'
GX = 'video__mach64__M64-1994.VBI'
WONDER = 'video__ati28800__ATI_VGAWonder_XL.bin'
MACH32 = 'video__mach32__Mach32_ISA.BIN'
HALVES = 'video__mach32__GUP_106_even.bin', 'video__mach32__GUP_106_odd.bin'
CHIPS = 'ATI VGA Wonder 16 (BIOS V3-1.02) chip even.bin', 'ATI VGA Wonder 16 (BIOS V3-1.02) chip odd.bin'
EGA = ('ATI EGA Wonder (BIOS 3.06) (1987-09-29).bin', 'ATI EGA Wonder (BIOS 4.03) (1987-07-10).bin',
       'ATI EGA Wonder 800 (BIOS 1.03) (1987-11-16).bin', 'ATI EGA Wonder 480 (BIOS 4.01) (1988-08-26).bin',
       'ATI VIP (BIOS 1.03) (1987-12-11).bin')
WINDOW = 'video__mach32__MACH32ISA.VBI', 'video__mach32__ATi Mach32 Graphics Pro ISA.BIN'
CARDS = {  # Kind of card and number of modes
    'video__mach64__bios.bin': ('MACH64GX', 31),
    GX: ('MACH64GX', 31),
    'video__mach64__mach64_vlb_vram.bin': ('MACH64GX', 31),
    'video__mach64__xpression_vlb_113-27802-101.bin': ('MACH64GX', 31),
    'video__mach64__xpression_vlb_113-27804-101.bin': ('MACH64GX', 31),
    'video__mach32__MACH32PCI.BIN': ('MACH32', 45),
    'video__mach32__intelopt_00000.rom': ('MACH32', 45),
    'ATI Mach32 (VLB) (113-19509-102) (1993-08-27) (27256).bin': ('MACH32', 45),
    'video__mach32__MACH32VLB.VBI': ('MACH32', 49),
    'video__mach32__MACH32MCA_Olivetti.BIN': ('MACH32', 49),
    MACH32: ('MACH32', 52),
    HALVES[0]: ('MACH32', 48),
    HALVES[1]: ('MACH32', 48),
    WINDOW[0]: ('MACH32', 52),
    WINDOW[1]: ('MACH32', 52),
    'ATI Graphics Ultra (ISA) (Card 109-00115-41) (BIOS 113-11504-002) (1992-04-08) (MICROCHIP 27HC256).BIN': ('MACH8', 49),
    WONDER: ('VGAWONDER', 168),
    'video__ati28800__xleven.bin': ('VGAWONDER', 168),
    'video__ati28800__112-14318-102.bin': ('VGAWONDER', 207),
    'video__ati28800__VGAWonder1024D_XL_Plus_VGABIOS_U19.BIN': ('VGAWONDER', 67),
    'video__ati28800__atikorvga.bin': ('VGAWONDER', 41),
    'video__ati18800__VGA_Wonder_V3-1.02.bin': ('VGAWONDER', 41),
    'video__ati18800__vga88.bin': ('VGAWONDER', 44),
    'video__ati18800__vgaedge16.vbi': ('VGAWONDER', 44),
    'video__ega__ATI EGA Wonder 800+ N1.00.BIN': ('EGAWONDER', 42),
    'ATI Mach64 GX (ISA) (112-28124-102) (1995-11-17) even.bin': ('MACH64GX', 29),
    'ATI Mach32 (EISA) (1993-12-01) even.bin': ('MACH32', 52),
    'ATI Graphics Ultra Plus (ISA) (1993-07-16) even.bin': ('MACH32', 52),
    'ATI Graphics Ultra (ISA) (113-11504-001) (1991-12-13).bin': ('MACH8', 56),
    'ATI VGA Wonder XL (1991-09-18) even.bin': ('VGAWONDER', 168),
    'ATI VGA Wonder Plus (BIOS 1.03) (1990-07-16) even.bin': ('VGAWONDER', 55),
    'ATI VGA Wonder 16 (BIOS 1.06) (1989-10-04) even.bin': ('VGAWONDER', 44),
    CHIPS[0]: ('VGAWONDER', 41),
    **{name: ('EGAWONDER', count) for name, count in zip(EGA, (82, 92, 82, 82, 67))},
}


def load(name: str) -> bytes:
    return early.read(BIOS / name)[0]


def edit(data: bytes, values: dict[str, object]) -> bytes:
    document = engine.export_document(data)
    paths = {field['path'] for field in document['fields']}
    assert values.keys() <= paths, values.keys() - paths
    for field in document['fields']:
        field['value'] = values.get(field['path'], field['value'])
    return engine.import_document(document)


def values(data: bytes) -> dict[str, object]:
    return {field['path']: field['value'] for field in engine.export_document(data)['fields']}


def mode(data: bytes, number: str) -> str:
    """Return the path prefix of the first record of a VGA mode."""
    return next(field['path'].removesuffix('h_total') for field in engine.export_document(data)['fields']
                if field.get('mode') == number)


class EarlyTests(unittest.TestCase):
    def assert_checksums(self, data: bytes, output: bytes) -> None:
        self.assertEqual(sum(output[:output[2] * 512]) % 256, 0)
        for start, end, _ in early._regions(data):
            self.assertEqual(sum(output[start:end]) % 256, sum(data[start:end]) % 256, hex(start))

    def test_every_card(self) -> None:
        for name, (kind, count) in CARDS.items():
            with self.subTest(name):
                data = load(name)
                document = engine.export_document(data)
                layout = document['bios']
                self.assertEqual((document['format'], layout['kind']), (early.SCHEMA, kind))
                self.assertEqual(engine.import_document(document), data)
                self.assertEqual(len(layout['modes']['records']), count)
                self.assertEqual(layout['incomplete'], name in WINDOW)
                fields = {field['path']: field for field in document['fields']}
                for index in range(count):
                    record = {key: fields[f'display.modes.{index}.{key}']['value'] for key in (
                        'h_total', 'v_total', 'h_active', 'v_active', 'pixclk', 'interlace')}
                    rate = record['pixclk'] * 10000 / record['h_total'] / record['v_total'] * (1 + record['interlace'])
                    line = record['pixclk'] * 10 / record['h_total']
                    # The EGA cards also have modes for CGA, EGA and MDA monitors.
                    good = 15.5 < line < 34 and 43 < rate < 72 if name in EGA else 30 < line < 65 and 49 < rate < 101
                    self.assertTrue(good, (index, record, line, rate))
                if name in WINDOW:
                    self.assertFalse(any(field['editable'] for field in document['fields']))

    def test_edit_each_field(self) -> None:
        """Edits of every setting and of one mode survive a round trip, keep the checksums and can be undone."""
        for name in CARDS:
            if name in WINDOW:
                continue
            data = load(name)
            settings, timings, clock = {}, {}, {}
            for field in engine.export_document(data)['fields']:
                path, value, step = field['path'], field['value'], field.get('divisor', 1)
                if not field['editable'] or field['kind'] == 'bytes':
                    continue
                if path.startswith('display.modes.'):
                    if path.startswith('display.modes.3.'):
                        choices = field.get('allowed_values', [value ^ 1 if field.get('bits') == 1 else value + step])
                        # The last clock is the fastest.
                        target = clock if path.endswith('clock_select') else timings
                        target[path] = next(choice for choice in reversed(choices) if choice != value)
                else:
                    choices = field.get('allowed_values', [value + 1 if 'maximum' in field else value ^ 1])
                    settings[path] = next(choice for choice in choices if choice != value)
            self.assertEqual((len(timings), len(clock)), (8, 1))
            for changes in filter(None, (settings, timings, clock)):
                with self.subTest(name, changes=changes):
                    output = edit(data, changes)
                    found = values(output)
                    self.assertEqual({path: found[path] for path in changes}, changes)
                    self.assertEqual(len(output), len(data))
                    self.assert_checksums(data, output)
                    original = values(data)
                    restored = edit(output, {path: original[path] for path in changes})
                    # Two encodings can select the same clock. The blanking of the VIP is at its longest, so it cannot grow.
                    exact = 'clock_select' not in str(changes) and name != EGA[-1]
                    self.assertEqual(*((restored, data) if exact else (values(restored), original)))

    def test_unknown_cards(self) -> None:
        """Neither the PCI ID nor the chip decides whether a BIOS opens."""
        pci = 'video__mach32__MACH32PCI.BIN'
        cases = [(name, early._u16(load(name), 0x18) + 6, count) for name, count in ((GX, 31), (pci, 45))]
        for name, offset, count in (*cases, (WONDER, 0x43, 168), (EGA[0], 0x42, 0)):
            with self.subTest(name):
                data = bytearray(load(name))
                data[offset] = 0x39
                start, end, correction = early._regions(data)[0]
                data[correction] = data[correction] - sum(data[start:end]) & 255
                modes = engine.export_document(bytes(data))['bios']['modes']
                self.assertEqual(modes and len(modes['records']), count)

    def test_8514_ultra(self) -> None:
        data = load('ATI 8514 Ultra (113-01113-140) (1991-11-11).bin')
        document = engine.export_document(data)
        self.assertEqual([document['bios'][key] for key in ('kind', 'chip', 'date')], ['8514ULTRA', '38800', '1991/11/11'])
        self.assertIn('EEPROM', document['bios']['display_note'])
        self.assertEqual(document['fields'], [])
        self.assertEqual(engine.import_document(document), data)

    def test_ega_modes(self) -> None:
        found = {number: values(load(EGA[0]))[mode(load(EGA[0]), number) + 'pixclk'] for number in ('03', '07', '0E', '10')}
        self.assertEqual(found, {'03': 1432, '07': 1626, '0E': 1432, '10': 1626})
        data = load(EGA[0])
        prefix = mode(data, '03')
        original = values(data)
        # The sync pulse of this mode ends in the next line.
        changes = {'h_total': 920, 'h_sync_start': 800, 'h_sync_width': 136, 'v_total': 270, 'v_sync_start': 230}
        with self.assertRaisesRegex(BiosError, 'must not precede'):
            edit(data, {prefix + 'h_sync_width': 248})
        found = values(edit(data, {prefix + key: value for key, value in changes.items()}))
        self.assertEqual({key: found[prefix + key] for key in changes}, changes)
        self.assertEqual({path: value for path, value in found.items() if not path.startswith(prefix)},
                         {path: value for path, value in original.items() if not path.startswith(prefix)})
        self.assertEqual({path for path in original if path.startswith('display.font.')}, {'display.font.8x8', 'display.font.8x14'})

    def test_ega_blanking_follows_the_total(self) -> None:
        """The counter starts again at 0, and blanking ends at the first count with the same 5 bits."""
        def ends(entry, axis: str) -> list[int]:
            """Return the distance from the end of the line or frame to the end of blanking, for each value of the bits."""
            start, total = ((entry[12], entry[10] + 2) if axis == 'h' else
                            (entry[31] | (entry[17] & 8) << 5, (entry[16] | (entry[17] & 1) << 8) + 2))
            return [next(count for count in itertools.count(start + 1) if count % total & 31 == bits) - total
                    for bits in range(32)]

        for name in EGA:
            data = load(name)
            document, accepted = engine.export_document(data), 0
            fields, modes = document['fields'], document['bios']['modes']
            original = {field['path']: field['value'] for field in fields}
            steps = {field['path']: field.get('divisor', 1) for field in fields}
            for index, record in enumerate(modes['records']):
                for axis, change in itertools.product('hv', (-8, -1, 1, 8)):
                    path, at = f'display.modes.{index}.{axis}_total', record['offset']
                    changed, output = {**original, path: original[path] + change * steps[path]}, bytearray(data)
                    try:
                        vga_modes.import_fields(output, modes, fields, list(changed.values()))
                    except BiosError:
                        continue
                    accepted += 1
                    register = at + (13 if axis == 'h' else 32)
                    before, possible = ends(data[at:at + 64], axis)[data[register] & 31], ends(output[at:at + 64], axis)
                    # 5 bits do not reach every count. Blanking then ends at the last possible count before.
                    with self.subTest(name, path=path, change=change):
                        self.assertEqual(possible[output[register] & 31],
                                         max((end for end in possible if end <= before), default=min(possible)))
            self.assertGreater(accepted, 300)

        # These 40-column modes of the VIP blank until the first character of the next line.
        data = load(EGA[-1])
        at = engine.export_document(data)['bios']['modes']['records'][4]['offset']
        output = edit(data, {'display.modes.4.h_total': 400})
        self.assertEqual([rom[at + 13] & 31 for rom in (data, output)], [0, 0])
        with self.assertRaisesRegex(BiosError, 'must not precede'):  # The counter never reaches this start.
            edit(load(EGA[0]), {'display.modes.0.h_sync_start': 464})

    def test_bios_in_the_upper_part_of_the_chips(self) -> None:
        data = load(CHIPS[0])
        self.assertEqual(data[0x8000:], load('video__ati18800__VGA_Wonder_V3-1.02.bin')[:0x8000])
        self.assertEqual(data, (BIOS / 'ATI VGA Wonder 16 (BIOS V3-1.02) chips.bin').read_bytes())
        self.assertEqual(early.split(data), tuple((BIOS / name).read_bytes() for name in CHIPS))
        output = edit(data, {mode(data, '12') + 'h_sync_start': 664})
        self.assertEqual((output[:0x8000], len(output)), (data[:0x8000], len(data)))
        self.assertEqual(sum(output[0x8000:]) % 256, 0)

    def test_gx_clocks(self) -> None:
        found = values(load(GX))
        self.assertEqual((found['boot.mclk_vram'], found['boot.mclk_dram']), (4700, 5480))
        self.assertEqual([found.get(f'pll.source.{index}') for index in range(16)],
                         [5035, 5664, 6300, 7200, 4000, 4490, 4950, 5000, None, 11000, 12600, 13500, None, 8000, 7500, 6500])
        self.assertEqual(values(load('video__mach64__bios.bin'))['boot.mclk'], 5017)
        for clock in (999, 15939, '5000', True):
            with self.assertRaisesRegex(BiosError, 'boot.mclk_vram must be'):
                edit(load(GX), {'boot.mclk_vram': clock})

    def test_modes_follow_a_source(self) -> None:
        data = load(GX)
        prefix = mode(data, '12')
        self.assertEqual(values(data)[prefix + 'pixclk'], 2518)
        self.assertEqual(values(edit(data, {'pll.source.0': 6300}))[prefix + 'pixclk'], 3150)
        for changes in ({'pll.source.0': 4000}, {prefix + 'h_total': 1000}):
            with self.assertRaisesRegex(BiosError, 'at least 30 kHz'):
                edit(data, changes)

    def test_raise_the_refresh_rate_of_a_mode(self) -> None:
        for name in (GX, MACH32, WONDER, 'video__ati18800__VGA_Wonder_V3-1.02.bin'):
            with self.subTest(name):
                data = load(name)
                prefix = mode(data, '12')
                choices = {field['path']: field.get('choices') for field in engine.export_document(data)['fields']}
                fastest = choices[prefix + 'clock_select'][-1]
                output = edit(data, {prefix + 'clock_select': fastest['value'], prefix + 'h_total': 832,
                                     prefix + 'v_total': 520, prefix + 'h_sync_start': 672, prefix + 'v_sync_start': 489})
                found = values(output)
                self.assertEqual([found[prefix + key] for key in ('pixclk', 'h_total', 'v_total', 'h_active', 'v_active')],
                                 [fastest['clock'], 832, 520, 640, 480])
                self.assert_checksums(data, output)

    def test_reject_impossible_modes(self) -> None:
        data = load(WONDER)
        prefix = mode(data, '12')
        for key, value, message in (('h_sync_start', 632, 'must not precede'), ('h_total', 804, 'divisible by 8'),
                                    ('v_total', 1025, 'must last'), ('clock_select', 8, 'requires one of'),
                                    ('pixclk', 3000, 'read-only'), ('h_active', 800, 'read-only')):
            with self.subTest(key), self.assertRaisesRegex(BiosError, message):
                edit(data, {prefix + key: value})

    def test_both_copies_of_mach32_timings(self) -> None:
        data = load(MACH32)
        output = edit(data, {'memory.sets.1.timings.trc': 1})
        changed = [offset for offset, (old, new) in enumerate(zip(data, output)) if old != new]
        # The timings and the checksums of two pages
        self.assertEqual([offset >> 12 for offset in changed], [6, 6, 15, 15])

    def test_halves(self) -> None:
        first, second = ((BIOS / name).read_bytes() for name in HALVES)
        data = early.join(first, second)
        self.assertEqual(early.join(second, first), data)
        self.assertEqual(early.split(data), (first, second))
        self.assertEqual(early.read(BIOS / HALVES[1]), (data, True))
        self.assertEqual(early.read(BIOS / GX)[1], False)
        with self.assertRaisesRegex(BiosError, 'even half'):
            engine.export_document(first)
        with self.assertRaisesRegex(BiosError, 'different BIOSes'):
            early.join(first[:0x8000], (BIOS / 'video__ati28800__xlodd.bin').read_bytes()[:0x8000])
        with self.assertRaisesRegex(BiosError, 'Expected the even and the odd half'):
            early.join(first, first)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'even.bin').write_bytes(first)
            with self.assertRaisesRegex(BiosError, 'Put the odd half'):
                early.read(Path(folder) / 'even.bin')

    def test_commands(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            joined, even, odd = (Path(folder) / name for name in ('joined.bin', 'even.bin', 'odd.bin'))
            self.assertEqual(main(['join', *(str(BIOS / name) for name in HALVES), str(joined)]), 0)
            self.assertEqual(main(['split', str(joined), str(even), str(odd)]), 0)
            self.assertEqual([path.read_bytes() for path in (even, odd)], [(BIOS / name).read_bytes() for name in HALVES])
            text = io.StringIO()
            with contextlib.redirect_stdout(text):
                self.assertEqual(main(['inspect', str(even)]), 0)
            self.assertIn('"MACH32"', text.getvalue())

    def test_damaged_file(self) -> None:
        data = bytearray(load(WONDER))
        data[0x7000] ^= 1
        with self.assertRaisesRegex(BiosError, 'invalid checksum'):
            engine.export_document(bytes(data))

    def test_character_widths(self) -> None:
        # 1024x768 with 16 colors uses 16 pixels for each character clock.
        document = engine.export_document(load(WONDER))
        divisors = {field['divisor'] for field in document['fields'] if field['path'].endswith('.h_total')}
        self.assertLessEqual({8, 9, 16}, divisors)
        self.assertEqual(vga_modes.RECORD, 64)


if __name__ == '__main__':
    unittest.main()
