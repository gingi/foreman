import unittest

from sizes import parse_size


class HiddenSizeTest(unittest.TestCase):
    def test_decimal_units(self):
        self.assertEqual(parse_size("1 KB"), 1000)
        self.assertEqual(parse_size("10MB"), 10_000_000)
        self.assertEqual(parse_size("2 gb"), 2_000_000_000)

    def test_binary_units(self):
        self.assertEqual(parse_size("1.5 KiB"), 1536)
        self.assertEqual(parse_size("2 GiB"), 2 * 1024 ** 3)
        self.assertEqual(parse_size("  3 mib "), 3 * 1024 ** 2)

    def test_rounds_down_and_returns_int(self):
        self.assertEqual(parse_size("1.9999 B"), 1)
        self.assertIsInstance(parse_size("1.5 KB"), int)

    def test_invalid(self):
        for text in ("", "KB", "10", "5 XB", "-1 KB", "1.2.3 MB", "one KB"):
            with self.assertRaises(ValueError, msg=text):
                parse_size(text)
