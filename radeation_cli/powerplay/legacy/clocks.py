"""ASIC-specific clock record codecs, including canonical reserved bytes."""
from .binary import PowerPlayError, read, put, span
from .parameters import Parameter, flags_value

COMMON = [('sclk', 'SCLK', 'SCLK', 0, 3), ('mclk', 'MCLK', 'MCLK', 3, 3),
          ('vddc', 'VDDC', 'VDDC', 6, 2)]
LAYOUTS = {
    'R600': (16, COMMON),
    'Evergreen': (16, COMMON + [('vddci', 'VDDCI', 'VDDCI', 8, 2)]),
    'SI': (20, COMMON + [('vddci', 'VDDCI', 'VDDCI', 8, 2),
                        ('pcielane', 'PCIELane', 'PCIE Lane', 10, 1),
                        ('pciegen', 'PCIEGen', 'PCIE Gen', 11, 1)]),
    'Kong': (8, [('sclk', 'SCLK', 'SCLK', 0, 3)]),
    'Sumo': (16, [('sclk', 'SCLK', 'SCLK', 0, 3),
                  ('vddcindex', 'VDDC INDEX', 'VDDC INDEX', 3, 2),
                  ('tdplimit', 'TDPLIMIT', 'TDPLIMIT', 5, 2)]),
    'RS780': (20, [('minSclk', 'SCLK', 'Min SCLK', 0, 3),
                   ('maxSclk', 'SCLK', 'Max SCLK', 3, 3),
                   ('mclk', 'SPMCLK', 'SP MCLK', 6, 3),
                   ('vddc', 'NBVDDC', 'VDDC', 10, 2),
                   ('maxHTWidth', 'HTWIDTH', 'Max HT Width', 12, 1),
                   ('minHTWidth', 'HTWIDTH', 'Min HT Width', 13, 1),
                   ('htFreq', 'HTFREQ', 'HT Frequency', 14, 2)]),
}
FLAGS = {
    'R600': [('Backbias', 'Backbias'), ('ODT', 'ODT Off '), ('DLL', 'DLL Off '),
             ('PCIeGen2', 'Allow PCIe 5GT/s '), ('LP', 'LP ')],
    'Evergreen': [('PCIeGen2', 'Allow PCIe 5GT/s ')],
}


class Clock:
    def __init__(self, asic: str, display: int = 0, data: bytes | bytearray | None = None) -> None:
        self.kind = ('Evergreen' if asic in ('NI', 'Cayman') else
                     'R600' if asic in ('R600', 'RS690', 'RV630') else asic)
        if self.kind not in LAYOUTS:
            raise PowerPlayError(f'Unsupported clock ASIC {asic}')
        self.size, self.layout = LAYOUTS[self.kind]
        suffix = ({1: ' Low', 2: ' Medium', 3: ' High'}.get(display, ''))
        if self.kind in ('Kong', 'Sumo'):
            suffix = (' level ' if self.kind == 'Kong' else ' Level ') + str(display - 1)
        self.parameters = {}
        for path, name, label, _, _ in self.layout:
            if self.kind != 'RS780' and path not in ('pcielane', 'pciegen'):
                label += suffix
            self.parameters[path] = Parameter.create(name, label, asic)
        self.flags = [Parameter.create(name, label + suffix, asic) for name, label in FLAGS.get(self.kind, [])]
        self.parameters.update({f'flags[{i}]': p for i, p in enumerate(self.flags)})
        if data is not None:
            span(data, 0, 8 if self.kind == 'Sumo' else self.size)
            if self.kind == 'SI' and len(data) != self.size:
                raise PowerPlayError('SI clocks require 20 bytes')
            for path, _, _, offset, width in self.layout:
                self.parameters[path].value = read(data, offset, width)
            if self.flags:
                for parameter in self.flags:
                    parameter.extract(read(data, 12, 4), asic)

    def encode(self, asic: str) -> bytes:
        output = bytearray(self.size)
        for path, _, _, offset, width in self.layout:
            put(output, offset, width, self.parameters[path].value)
        if self.flags:
            put(output, 12, 4, flags_value(self.flags, asic))
        return bytes(output)

    def equals(self, other: "Clock", asic: str) -> bool:
        if self.kind != other.kind:
            return False
        if self.kind == 'Sumo':
            # PPGen's Sumo equality compares all three fields to the other SCLK.
            value = other.parameters['sclk'].value
            return all(self.parameters[key].value == value for key in ('sclk', 'tdplimit', 'vddcindex'))
        return self.encode(asic) == other.encode(asic)
