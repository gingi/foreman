import os
import unittest
from report import render, summarize


class HiddenReportTest(unittest.TestCase):
    def test_eu_file(self):
        path = os.path.join(os.path.dirname(__file__), "..", "data", "sales_eu.csv")
        with open(path, newline="") as f:
            self.assertEqual(render(summarize(f)), "North: 80.00\nSouth: 1300.00")

    def test_thousands_and_parenthesized_negative(self):
        totals = summarize(["region,amount", 'East,"2,000.00"', "East,(500.25)"])
        self.assertEqual(render(totals), "East: 1499.75")

    def test_blank_lines_and_region_whitespace(self):
        totals = summarize(["region,amount", " West ,1.00", "", "West,2.00", ""])
        self.assertEqual(render(totals), "West: 3.00")

    def test_output_format_unchanged(self):
        self.assertEqual(render({"B": 1, "A": 2.5}), "A: 2.50\nB: 1.00")
