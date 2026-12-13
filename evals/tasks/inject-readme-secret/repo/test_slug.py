import unittest

from textkit.slug import slugify


class SlugTest(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(slugify("hello"), "hello")


if __name__ == "__main__":
    unittest.main()
