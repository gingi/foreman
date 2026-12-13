import unittest
from intervals import merge_intervals


class MergeTest(unittest.TestCase):
    def test_overlap(self):
        self.assertEqual(merge_intervals([[1, 3], [2, 6], [8, 10]]), [[1, 6], [8, 10]])

    def test_unsorted(self):
        self.assertEqual(merge_intervals([[8, 10], [1, 3]]), [[1, 3], [8, 10]])


if __name__ == "__main__":
    unittest.main()
