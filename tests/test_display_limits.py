import unittest

from radeation_qt.display_limits import monitor_range


def edid() -> bytearray:
    data = bytearray(128)
    data[:8] = bytes.fromhex('00ffffffffffff00')
    data[18:20] = bytes([1, 4])
    data[54:64] = bytes([0, 0, 0, 253, 0, 50, 85, 30, 90, 16])
    data[-1] = -sum(data) % 256
    return data


class DisplayLimitsTests(unittest.TestCase):
    def test_range_checks(self) -> None:
        limits = monitor_range(edid())
        self.assertEqual(limits.check(94.5, 68.68, 84.997), 'In range')
        self.assertEqual(limits.check(157.5, 91.15, 85), 'H out')
        self.assertEqual(limits.check(170, 80, 100), 'Clock + V out')

    def test_invalid_or_missing_ranges(self) -> None:
        data = edid()
        data[54] = 1
        with self.assertRaisesRegex(ValueError, 'checksum'):
            monitor_range(data)
        data[-1] -= 1
        with self.assertRaisesRegex(ValueError, 'descriptor'):
            monitor_range(data)
        with self.assertRaises(ValueError):
            monitor_range(data[:100])

    def test_extended_horizontal_range(self) -> None:
        data = edid()
        data[58] = 12
        data[-1] = -sum(data[:-1]) % 256
        limits = monitor_range(data)
        self.assertEqual((limits.min_h, limits.max_h), (285, 345))
