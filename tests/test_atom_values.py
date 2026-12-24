import unittest

from radeation_cli.atom_values import BitValue as V, MASK


class BitValueTests(unittest.TestCase):
    def test_bitwise_known_bits(self) -> None:
        value = V.unknown('read').binary('&', V.constant(0xff)).binary('|', V.constant(0x20))
        self.assertEqual(value.known_mask, 0xffffff20)
        self.assertEqual(value.known_value, 0x20)
        self.assertIsNone(value.integer)

    def test_join_keeps_only_agreed_bits(self) -> None:
        value = V.constant(0x1234).join(V.constant(0x1235))
        self.assertEqual(value.known_mask, 0xfffffffe)
        self.assertEqual(value.known_value, 0x1234)
        self.assertEqual(value.join(V.constant(0x1235)), value)

    def test_partial_replace_and_shifts(self) -> None:
        value = V.constant(0x12345678).replace(8, 8, V.constant(0xab))
        self.assertEqual(value.integer, 0x1234ab78)
        self.assertEqual(value.extract(16, 8).integer, 0x34)
        unknown = V.unknown().binary('>>', V.constant(24))
        self.assertEqual(unknown.known_mask, 0xffffff00)
        self.assertEqual(V.constant(0xffffffff).binary('+', V.constant(1)).integer, 0)

    def test_expression_bound_and_fixed_point(self) -> None:
        value = V.unknown('input')
        for _ in range(100):
            value = value.binary('+', V.constant(1))
            self.assertLessEqual(len(value.expression), 220)
        joined = value.join(V.unknown('other'))
        self.assertEqual(joined.join(value), joined)


if __name__ == '__main__':
    unittest.main()
