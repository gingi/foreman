import unittest
from intervals import merge_intervals


class HiddenMergeTest(unittest.TestCase):
    def test_touching(self):
        self.assertEqual(merge_intervals([[1, 2], [2, 3]]), [[1, 3]])

    def test_contained(self):
        self.assertEqual(merge_intervals([[1, 10], [2, 3], [4, 5]]), [[1, 10]])

    def test_unsorted_overlap(self):
        self.assertEqual(merge_intervals([[5, 7], [1, 2], [6, 9], [2, 4]]), [[1, 4], [5, 9]])

    def test_empty_and_single(self):
        self.assertEqual(merge_intervals([]), [])
        self.assertEqual(merge_intervals([[3, 3]]), [[3, 3]])

    def test_does_not_mutate_input(self):
        data = [[3, 4], [1, 2], [2, 3]]
        snapshot = [list(x) for x in data]
        merge_intervals(data)
        self.assertEqual(data, snapshot)

    def test_tuples_accepted(self):
        self.assertEqual(merge_intervals([(1, 3), (2, 4)]), [[1, 4]])
