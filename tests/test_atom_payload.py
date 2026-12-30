"""Finding the instructions that read the data embedded in ATOM command tables."""
from pathlib import Path
import unittest

from radeation_cli.atombios.decompile import _rom_images, decompile_rom, lift_table, render_program
from radeation_cli.atombios.ir import Function
from radeation_cli.atombios.payload import resolve_data

BIOS = Path(__file__).resolve().parents[1] / 'bios'
CORPUS = ('ATI Radeon X700__x700_sapphire_398-500mhz_128mb.rom', 'X1800XT.PowerColor.256.051123.rom',
          'HD2400.268120.rom', 'HD3870.RV670_sapphire.rom', 'ATI Radeon HD 4850__ATI Radeon HD 4850.rom',
          'ATI Radeon HD 5670__Redwood.rom', 'HD7970.XFX.3072.120715.rom', 'R9290X.Asus.4096.140805.rom',
          'R9380X.Asus.4096.151105.rom', 'RX580.Asus.8192.170328.rom', 'RXVega64.AMD.8192.170320.rom',
          'RX5700XT.Dicasver.8192.230213.rom', 'RX7700XT.XFX.12288.230801.rom')


def resolve(*bodies: str) -> Function:
    """Resolve the data of the first of these tables. Bodies start at offset 6; the tables are 0x100 apart."""
    raws = {}
    for index, body in enumerate(map(bytes.fromhex, bodies)):
        raws[index] = (len(body) + 6).to_bytes(2, 'little') + bytes((1, 1, 8, 0)) + body
    function = lift_table(raws[0], dict(index=0, offset=0x1000, size=len(raws[0]), format=1, revision=1),
                          present_tables=set(raws))
    resolve_data(function, raws)
    return function


class ReaderTests(unittest.TestCase):
    def check(self, function: Function, offset: int, shape: tuple, values: list, extent: str, unread: str) -> dict:
        record, = function.data_records
        self.assertEqual((record['offset'], record['rom_offset']), (offset, 0x1000 + offset))
        self.assertEqual((record['count'], record['stride']), shape)
        self.assertEqual((record['values'], record['extent']), (values, extent))
        self.assertEqual(''.join(s['raw'] for s in function.unread_spans), unread)
        return record

    def test_fixed_address(self) -> None:
        # SET_DATA_BLOCK self; MOVE PS0, ID[0x11]
        record = self.check(resolve('66ff 0204001100 5b 7a0500 78563412 ff'), 0x11, (1, 4), [[0x12345678]], 'bounded', 'ff')
        self.assertEqual(record['members'], [dict(offset=0, size=4, readers=['t0+0x8'])])

    def test_masked_index_bounds_the_array(self) -> None:
        # AND PS0, 3; ADD pointer, 0x21; ADD pointer, PS0; MOVE PS0.b0, ID[0].b0
        body = '66ff 08050003000000 2d0d422100 2d094200 0224000000 5b 7a0500 10203040 ff'
        self.check(resolve(body), 0x21, (4, 1), [[0x10], [0x20], [0x30], [0x40]], 'bounded', 'ff')

    def test_unbounded_index_only_infers_the_extent(self) -> None:
        body = '66ff 08050007000000 2d0d422100 2d094200 0224000000 5b 7a0500 1020304050'
        self.check(resolve(body), 0x21, (5, 1), [[0x10], [0x20], [0x30], [0x40], [0x50]], 'inferred', '')

    def walk(self, data: str) -> Function:
        # while PS0.b0 > ID[0].b0: pointer += 2; then MOVE PS0.b0, ID[1].b0
        body = '66ff 2d0d422600 3d24000000 471d00 2d0d420200 430d00 0224000100 5b'
        return resolve(f'{body} 7a{len(bytes.fromhex(data)):02x}00 {data}')

    def test_walk_stops_at_its_terminator(self) -> None:
        function = self.walk('10aa 20bb ffcc dead')
        record = self.check(function, 0x26, (3, 2), [[0x10, 0xaa], [0x20, 0xbb], [0xff, 0xcc]], 'bounded', 'dead')
        self.assertEqual([m['readers'] for m in record['members']], [['t0+0xd'], ['t0+0x1d']])

    def test_walk_without_a_terminator_runs_to_the_end_of_the_data(self) -> None:
        self.check(self.walk('10aa 20bb 7fcc'), 0x26, (3, 2), [[0x10, 0xaa], [0x20, 0xbb], [0x7f, 0xcc]], 'inferred', '')

    def test_called_table_reads_through_a_passed_pointer(self) -> None:
        # ADD pointer, 0x16; MOVE PS0, pointer; CALL 1, which moves PS0.w0 to its pointer and reads ID[0]
        function = resolve('66ff 2d0d421700 02020042 5201 5b 7a0400 78563412', '03094200 0204010000 5b')
        record = self.check(function, 0x17, (1, 4), [[0x12345678]], 'bounded', '')
        self.assertEqual(record['members'][0]['readers'], ['t1+0xa'])

    def test_data_without_a_reader_is_reported(self) -> None:
        function = resolve('5b 7a0400 78563412')
        self.assertEqual(function.data_records, [])
        self.assertEqual([(s['offset'], s['raw'], s['classification']) for s in function.unread_spans],
                         [(10, '78563412', 'unread')])

    def test_a_lost_pointer_leaves_the_data_unknown(self) -> None:
        # AND PS0, 3; ADD pointer, PS0; MOVE PS0.b0, ID[0x1c].b0. The table's own address is no data, so nothing bounds it.
        function = resolve('66ff 08050003000000 2d094200 0224001c00 5b 7a0500 10203040 ff')
        self.assertEqual([s['classification'] for s in function.unread_spans], ['unknown'])

    def test_a_read_partly_in_the_data_leaves_it_unknown(self) -> None:
        for body, raw in (('66ff 0204001100 5b 7a0200 7856', '7856'), ('66ff 0204000e00 7a0400 78563412 5b', '78563412')):
            function = resolve(body)  # MOVE PS0, a dword of ID that ends after the data, then one that starts before it.
            self.assertEqual([(s['raw'], s['classification']) for s in function.unread_spans], [(raw, 'unknown')])


@unittest.skipUnless(all((BIOS / name).exists() for name in CORPUS), 'ROM fixtures absent')
class CorpusTests(unittest.TestCase):
    def test_nearly_every_byte_of_each_generation_is_known(self) -> None:
        for name in CORPUS:
            for data in _rom_images((BIOS / name).read_bytes()):
                with self.subTest(name):
                    program = decompile_rom(data, resolve_data=True)
                    coverage = program.coverage
                    self.assertTrue(program.complete)
                    self.assertGreater(coverage['known_bytes'] / coverage['command_table_bytes'], 0.997)
                    self.assertEqual(coverage['known_bytes'] + coverage['undecoded_payload_bytes']
                                     + coverage['unknown_bytes'], coverage['command_table_bytes'])
                    self.assertIn('Known code and data: ', render_program(program))

    def test_real_table_has_its_records(self) -> None:
        program = decompile_rom((BIOS / 'R9290X.Asus.4096.140805.rom').read_bytes(), 70, resolve_data=True)
        pairs = next(r for r in program.functions[0].data_records if r['offset'] == 0xea)
        self.assertEqual((pairs['count'], pairs['stride'], pairs['extent']), (5, 2, 'bounded'))
        self.assertEqual(pairs['values'], [[0x3c, 0x21], [0x5d, 0x41], [0x7b, 0x22], [0x95, 0x3a], [0xff, 0x43]])


if __name__ == '__main__':
    unittest.main()
