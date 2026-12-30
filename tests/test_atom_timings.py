"""Timing sets recovered from Radeon X700 to X1950 command tables, and early COMBIOS timings."""
from pathlib import Path
import unittest

from radeation_cli import rabit
from radeation_cli.atombios.timings import timing_sets
from radeation_cli.binary import Image

ROOT = Path(__file__).resolve().parents[1]
X1800 = 'X1800XT.PowerColor.256.051123.rom'


def rom(name: str) -> bytes:
    path = ROOT / 'bios' / name
    return (path if path.exists() else next((ROOT / 'bios').glob(name + '*'))).read_bytes()


def fields(document: dict) -> dict[str, dict]:
    return {field['path']: field for field in document['fields']}


class AtomTimingTests(unittest.TestCase):

    def sets(self, name: str) -> list:
        image = Image(rom(name), strict=False)
        return timing_sets(image, rabit._device_class(image.u16(image.pcir + 6)))

    def test_labels_come_from_the_selecting_conditions(self) -> None:
        cases = {
            X1800: ['Samsung/Micron, ≤ 495 MHz', 'Samsung/Micron, ≤ 621 MHz', 'Samsung/Micron, ≤ 711 MHz',
                    'Samsung/Micron, > 711 MHz', 'Qimonda, ≤ 495 MHz'],
            'ATI Radeon X1950 Pro': ['GDDR3, Samsung/Micron, ≤ 500 MHz', 'GDDR3, Samsung/Micron, ≤ 625 MHz'],
            'ATI Radeon X1300 LE': ['Initial', 'GDDR3, strap xxx0, Samsung'],
            'ATI Radeon X700__x700': ['strap 0', 'strap 1', 'strap 2', 'strap 3'],
            'ATI Radeon X800 GT_': ['Samsung', 'Hynix', 'Qimonda', 'Other vendor', 'DynamicMemorySettings'],
        }
        for name, labels in cases.items():
            with self.subTest(name):
                self.assertEqual([item.label for item in self.sets(name)][:len(labels)], labels)

    def test_values_moved_through_scratch_registers_match_direct_writes(self) -> None:
        # The X1950 Pro stores the X1800 constants in scratch registers before it writes them.
        def values(name: str, prefix: str) -> dict:
            return {path.rsplit('.', 1)[1]: field['value']
                    for path, field in fields(rabit.export_document(rom(name))).items() if path.startswith(prefix)}
        self.assertEqual(values('ATI Radeon X1950 Pro', 'memory.sets.63_149.'), values(X1800, 'memory.profiles.0.'))

    def test_edit_changes_only_its_immediate_and_checksums(self) -> None:
        for name in ('6288.rom', 'ATI Radeon X700__x700', 'ATI Radeon X800 GTO', 'ATI Radeon X1300 LE',
                     'ATI Radeon X1300 PRO__X1300PRO_DELL', 'ATI Radeon X1600', 'ATI Radeon X1800 GTO',
                     'ATI Radeon X1950 GT', 'ATI Radeon X1950 Pro', 'ATI Radeon X1950 XT', X1800,
                     'ati-radeon-7200', 'ATI.8500.', 'ATI Radeon 9000', 'ATI Radeon 9800', 'ATI Radeon X550__ATI'):
            with self.subTest(name):
                data = rom(name)
                document = rabit.export_document(data)
                self.assertEqual(rabit.import_document(document), data)
                field = [field for path, field in fields(document).items()
                         if path.startswith('memory.') and path.endswith('.trp')][-1]
                field['value'] ^= 1
                output = rabit.import_document(document)
                reopened = rabit.export_document(output)
                before, after = fields(rabit.export_document(data)), fields(reopened)
                changed = {path for path in after if after[path]['value'] != before[path]['value']}
                self.assertEqual({path for path in changed if path.startswith('memory.')}, {field['path']})
                integrity = reopened['bios']['integrity']
                allowed = {*range(field['offset'], field['offset'] + field['size']),
                           *range(integrity, integrity + 64)}
                stray = [i for i, (a, b) in enumerate(zip(output, data)) if a != b and i not in allowed]
                self.assertLessEqual(len(stray), 1)  # The option ROM checksum
                self.assertEqual(sum(output) % 256, sum(data) % 256 if sum(data) % 256 else 0)

    def test_damaged_command_table_adds_no_sets(self) -> None:
        data = bytearray(rom('ATI Radeon X1950 XT'))
        table = Image(bytes(data), strict=False).table('command', 63)
        data[table['offset'] + 6] = 0xff
        image = Image(bytes(data), strict=False)
        self.assertEqual(timing_sets(image, 11), [])


if __name__ == '__main__':
    unittest.main()
