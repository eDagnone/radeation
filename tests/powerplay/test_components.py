import json
from pathlib import Path
import unittest
from radeation_cli.powerplay.legacy.binary import read, span
from radeation_cli.powerplay.legacy.components import NonClock, Fan
from radeation_cli.powerplay.legacy.thermal import Thermal, TYPES, layouts

REF = Path(__file__).parent / 'reference'


class ComponentTests(unittest.TestCase):
    def test_default_component_bytes(self) -> None:
        expected = json.loads((REF / 'layouts.json').read_text())
        for asic in ('R600', 'RV630', 'RS780', 'Kong', 'Evergreen', 'Sumo', 'NI', 'Cayman', 'SI'):
            nonclock = NonClock(asic)
            self.assertEqual(nonclock.encode(asic).hex(), expected[f'{asic}/NonClockInfo']['defaults'])
        for kind in TYPES:
            thermal = Thermal('Cayman', kind)
            key = 'ThermalController' if kind in ('None', 'Sislands') else kind + 'ThermalController'
            self.assertEqual(thermal.encode('Cayman').hex(), layouts()[key]['defaults'])
        for revision in (1, 2):
            fan = Fan('Cayman', revision)
            self.assertEqual(len(fan.encode('Cayman')), 14 if revision == 1 else 16)

    def test_reference_components(self) -> None:
        for path in REF.glob('*.input.bin'):
            data = path.read_bytes()
            doc = json.loads(path.with_name(path.name.removesuffix('.input.bin') + '.json').read_text())
            asic = doc['asic']
            if asic not in ('R600', 'RV630', 'RS780', 'Kong', 'Evergreen', 'Sumo', 'NI', 'Cayman', 'SI'):
                continue
            with self.subTest(source=path.name):
                thermal = Thermal(asic, data=span(data, 25, 8))
                for key, p in thermal.parameters.items():
                    self.assertEqual(p.describe(asic), doc['parameters'][f'thermalController.{key}'])
                if data[2] >= 6:
                    continue
                state_offset, clock_offset, nc_offset = (read(data, o, 2) for o in (9, 11, 13))
                for index, offset in enumerate(range(state_offset, clock_offset, data[6])):
                    nc_index = data[offset]
                    nonclock = NonClock(asic, span(data, nc_offset + nc_index * data[8], data[8]))
                    for key, p in nonclock.parameters.items():
                        self.assertEqual(p.describe(asic), doc['parameters'][f'stateTable[{index}].nonClockParameters.{key}'])
                if read(data, 19, 2) > 40:
                    offset = read(data, 42, 2)
                    if offset:
                        revision = data[offset]
                        fan = Fan(asic, revision, span(data, offset, 16 if revision == 2 else 14))
                        for key, p in fan.parameters.items():
                            self.assertEqual(p.describe(asic), doc['parameters'][f'fanTableConfig.{key}'])

    def test_fan_absence_normalizes_rpm(self) -> None:
        thermal = Thermal('Cayman', data=bytes([12, 0, 0, 0x83, 10, 60, 255, 255]))
        self.assertEqual(thermal.parameters['fanMaxRPM'].value, 6000)
        self.assertEqual(thermal.encode('Cayman'), bytes([12, 0, 0, 0x80, 0, 0, 0, 0]))
