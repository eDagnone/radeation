"""Clock and monitor limits for the CRT page."""
from dataclasses import dataclass

from radeation_cli import rabit
from radeation_cli.precombios import rage128

from .document import EditorDocument

# VESA DMT (drm_edid.c): clock in kHz, horizontal and vertical totals.
# Keys are the native refresh bytes, not indices into the drop-down.
DMT = {
    '640x480': {0: (25175, 800, 525), 1: (31500, 832, 520),
                2: (31500, 840, 500), 16: (36000, 832, 509)},
    '800x600': {8: (36000, 1024, 625), 4: (40000, 1056, 628),
                2: (50000, 1040, 666), 1: (49500, 1056, 625), 16: (56250, 1048, 631)},
    '1024x768': {8: (44900, 1264, 817), 4: (65000, 1344, 806),
                 2: (75000, 1328, 806), 1: (78750, 1312, 800), 16: (94500, 1376, 808)},
    '1280x1024': {4: (108000, 1688, 1066), 1: (135000, 1688, 1066),
                  32: (157500, 1728, 1072)},
}


def legacy_limit(document: EditorDocument) -> float | None:
    bios = document.data.get('bios', {})
    if bios.get('kind') == 'RAGE128':
        return rage128.RAMDAC_LIMIT / 100
    if bios.get('kind') == 'COMBIOS':
        for table in bios['tables']:
            if table['name'] == 'PLL_Info' and table['size'] >= 26:
                start = table['offset'] + 0x16
                data = rabit.source_bytes(document.data)
                return int.from_bytes(data[start:start + 4], 'little') / 100 or None


@dataclass(frozen=True)
class MonitorRange:
    min_v: int
    max_v: int
    min_h: int
    max_h: int
    max_clock: float | None

    def check(self, clock: float, horizontal: float, vertical: float | None) -> str:
        failures = []
        if self.max_clock and clock > self.max_clock:
            failures.append('Clock')
        if not self.min_h <= round(horizontal) <= self.max_h:
            failures.append('H')
        if vertical and not self.min_v <= round(vertical) <= self.max_v:
            failures.append('V')
        if failures:
            return ' + '.join(failures) + ' out'
        return 'In range' if self.max_clock and vertical else 'Partial'


def monitor_range(data: bytes | bytearray) -> MonitorRange:
    if (len(data) < 128 or data[:8] != bytes.fromhex('00ffffffffffff00')
            or len(data) != 128 * (1 + data[126])
            or any(sum(data[i:i + 128]) % 256 for i in range(0, len(data), 128))):
        raise ValueError('Invalid EDID header, length or checksum.')
    if data[18] != 1 or data[19] > 4:
        raise ValueError('Expected an EDID 1.x monitor file.')
    for start in range(54, 126, 18):
        d = data[start:start + 18]
        if d[:4] != b'\0\0\0\xfd':
            continue
        flags = d[4] if data[19] == 4 else 0
        low_v, high_v, low_h, high_h = (
            value + (255 if flags & (1 << i) else 0) for i, value in enumerate(d[5:9]))
        if not (0 < low_v <= high_v and 0 < low_h <= high_h):
            raise ValueError('Invalid EDID scan ranges.')
        clock = d[9] * 10 or None
        if clock and data[19] == 4 and d[10] == 4:  # CVT precision adjustment
            clock -= (d[12] >> 2) * 0.25
        return MonitorRange(low_v, high_v, low_h, high_h, clock)
    raise ValueError('This EDID has no base-block monitor range descriptor.')
