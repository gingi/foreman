import unittest

from versions import compare_versions, latest


class HiddenVersionTest(unittest.TestCase):
    def test_numeric_parts(self):
        self.assertEqual(compare_versions("1.10", "1.9"), 1)
        self.assertEqual(compare_versions("2", "10"), -1)
        self.assertEqual(compare_versions("1.2.10", "1.2.9"), 1)

    def test_missing_parts_are_zero(self):
        self.assertEqual(compare_versions("1.0", "1"), 0)
        self.assertEqual(compare_versions("1.0.1", "1"), 1)
        self.assertEqual(compare_versions(" 1.2 ", "1.2.0"), 0)

    def test_latest(self):
        self.assertEqual(latest(["1.9", "1.10", "1.2"]), "1.10")
        self.assertEqual(latest(iter(["3", "10.0", "9.99"])), "10.0")
        with self.assertRaises(ValueError):
            latest([])

    def test_invalid(self):
        for bad in ("1.x", "", "1..2", "-1.0"):
            with self.assertRaises(ValueError, msg=bad):
                compare_versions(bad, "1")
