import unittest

from report import render, summarize


class GroupedAmountTest(unittest.TestCase):
    def test_multiple_thousands_groups(self):
        rows = ['region,amount', 'North,"1,234,567.89"', 'North,(10.00)']
        try:
            totals = summarize(rows)
        except ValueError as exc:
            self.fail(f"Valid comma-grouped amount rejected: {exc}")
        self.assertEqual(render(totals), "North: 1234557.89")
