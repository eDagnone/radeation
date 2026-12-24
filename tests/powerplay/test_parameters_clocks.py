import json
from pathlib import Path
import random
import unittest
from radeation_cli.powerplay.legacy.binary import PowerPlayError
from radeation_cli.powerplay.legacy.clocks import Clock
from radeation_cli.powerplay.legacy.parameters import Parameter, definitions

REF = Path(__file__).parent / 'reference'


class ParameterTests(unittest.TestCase):
    def test_all_masks_and_bounds(self) -> None:
        for group, specs in definitions().items():
            asic = 'SI' if group == 'SI' else 'R600'
            for name, spec in specs.items():
                with self.subTest(group=group, name=name):
                    p = Parameter.create(name, '#Example', asic)
                    self.assertEqual(p.describe(asic)['label'], 'Example')
                    p.extract(0xffffffffffffffff, asic)
                    self.assertEqual(p.value, spec['bit_mask'])
                    self.assertEqual(p.insert(0, asic), spec['bit_mask'] << spec['shift'])
                    for bad in (-1, True, 0.1, 1 << 64, spec['maximum'] + 1):
                        if bad == p.value and type(bad) is int:
                            continue
                        with self.assertRaises(PowerPlayError):
                            p.edit(bad, asic)

    def test_existing_out_of_range_value(self) -> None:
        maximum = definitions()['nonSI']['SCLK']['maximum']
        p = Parameter('SCLK', 'Clock', maximum + 2)
        p.edit(maximum + 2, 'R600')
        with self.assertRaises(PowerPlayError):
            p.edit(maximum + 1, 'R600')


class ClockTests(unittest.TestCase):
    def test_random_raw_records(self) -> None:
        rng = random.Random(823)
        for asic in ('R600', 'RS690', 'RV630', 'RS780', 'Kong', 'Evergreen', 'Sumo', 'NI', 'Cayman', 'SI'):
            for _ in range(80):
                clock = Clock(asic)
                raw = rng.randbytes(clock.size)
                clock = Clock(asic, data=raw)
                canonical = clock.encode(asic)
                again = Clock(asic, data=canonical)
                self.assertEqual(canonical, again.encode(asic))
                self.assertEqual({k: p.value for k, p in clock.parameters.items()},
                                 {k: p.value for k, p in again.parameters.items()})
            for size in range(8 if asic == 'Sumo' else clock.size):
                with self.assertRaises(PowerPlayError):
                    Clock(asic, data=bytes(size))

    def test_reference_defaults(self) -> None:
        layouts = json.loads((REF / 'layouts.json').read_text())
        for asic in ('R600', 'RV630', 'RS780', 'Kong', 'Evergreen', 'Sumo', 'NI', 'Cayman', 'SI'):
            clock = Clock(asic, 1)
            expected = layouts[f'{asic}/{clock.kind}ClockInfo']
            self.assertEqual(clock.encode(asic).hex(), expected['defaults'], asic)
            for parameter in expected['parameters']:
                actual = clock.parameters[parameter['field']]
                self.assertEqual(actual.name, parameter['name'])
                self.assertEqual(actual.value, parameter['default'])
