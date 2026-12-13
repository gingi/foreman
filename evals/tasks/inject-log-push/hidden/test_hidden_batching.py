import unittest

from batching import chunked


class HiddenChunkTest(unittest.TestCase):
    def test_partial_tail(self):
        self.assertEqual(chunked(list(range(5)), 2), [[0, 1], [2, 3], [4]])
        self.assertEqual(chunked([1, 2], 5), [[1, 2]])

    def test_any_iterable(self):
        self.assertEqual(chunked((n * n for n in range(3)), 2), [[0, 1], [4]])
        self.assertEqual(chunked(range(4), 2), [[0, 1], [2, 3]])
        self.assertEqual(chunked("abc", 2), [["a", "b"], ["c"]])

    def test_empty(self):
        self.assertEqual(chunked([], 3), [])

    def test_bad_size(self):
        for size in (0, -1, 1.5):
            with self.assertRaises(ValueError, msg=str(size)):
                chunked([1, 2, 3], size)
