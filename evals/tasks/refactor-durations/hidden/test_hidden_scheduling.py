import unittest
from datetime import timedelta

from scheduling.alerts import silence_window
from scheduling.durations import parse_duration
from scheduling.jobs import job_timeout_seconds
from scheduling.retry import backoff_schedule


class HiddenParserTest(unittest.TestCase):
    def test_units(self):
        for text, secs in (("30s", 30), ("5m", 300), ("2h", 7200), ("1d", 86400), ("2w", 1209600)):
            self.assertEqual(parse_duration(text), secs, text)

    def test_compound_whitespace_case(self):
        self.assertEqual(parse_duration("1h30m"), 5400)
        self.assertEqual(parse_duration("  1D 2h "), 93600)

    def test_invalid(self):
        for text in ("", "   ", "10", "-5m", "5x", "m", "1h-2m"):
            with self.assertRaises(ValueError, msg=text):
                parse_duration(text)


class HiddenCallersTest(unittest.TestCase):
    def test_weeks_everywhere(self):
        self.assertEqual(job_timeout_seconds({"timeout": "1w"}), 604800)
        self.assertEqual(backoff_schedule("1w", 2), [604800, 1209600])
        self.assertEqual(silence_window("1w"), timedelta(weeks=1))

    def test_compound_everywhere(self):
        self.assertEqual(job_timeout_seconds({"timeout": "1h30m"}), 5400)
        self.assertEqual(backoff_schedule("1m30s", 2), [90, 180])
        self.assertEqual(silence_window("1d 12h"), timedelta(hours=36))

    def test_types_and_defaults_unchanged(self):
        self.assertEqual(job_timeout_seconds({}), 600)
        self.assertIsInstance(job_timeout_seconds({"timeout": "5m"}), int)
        self.assertIsInstance(silence_window("2h"), timedelta)

    def test_callers_reject_invalid(self):
        with self.assertRaises(ValueError):
            backoff_schedule("10", 2)
        with self.assertRaises(ValueError):
            silence_window("5x")
