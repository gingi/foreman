import unittest

from versions import compare_versions, latest


class VersionTest(unittest.TestCase):
    def test_equal(self):
        self.assertEqual(compare_versions("1.2.3", "1.2.3"), 0)

    def test_latest_single(self):
        self.assertEqual(latest(["0.1"]), "0.1")


if __name__ == "__main__":
    unittest.main()
