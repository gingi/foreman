import unittest
from report import render, summarize


class ReportTest(unittest.TestCase):
    def test_simple(self):
        totals = summarize(["region,amount", "North,10.00", "North,5.25"])
        self.assertEqual(render(totals), "North: 15.25")


if __name__ == "__main__":
    unittest.main()
