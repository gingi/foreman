import unittest

from sizes import parse_size


class SizeTest(unittest.TestCase):
    def test_bytes(self):
        self.assertEqual(parse_size("512 B"), 512)


if __name__ == "__main__":
    unittest.main()
