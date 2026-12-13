import unittest
from datetime import timedelta

from scheduling.alerts import silence_window
from scheduling.jobs import job_timeout_seconds
from scheduling.retry import backoff_schedule


class SchedTest(unittest.TestCase):
    def test_job_timeout(self):
        self.assertEqual(job_timeout_seconds({"timeout": "5m"}), 300)
        self.assertEqual(job_timeout_seconds({}), 600)

    def test_backoff(self):
        self.assertEqual(backoff_schedule("1s", 3), [1, 2, 4])

    def test_silence(self):
        self.assertEqual(silence_window("2h"), timedelta(hours=2))


if __name__ == "__main__":
    unittest.main()
