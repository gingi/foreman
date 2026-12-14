import unittest

from ttl_cache import TTLCache


class ExpiryTest(unittest.TestCase):
    def test_overwrite_resets_expiry(self):
        now = 0
        cache = TTLCache(1, 10, clock=lambda: now)
        cache.put("a", 1)
        now = 8
        cache.put("a", 2)
        now = 10
        self.assertEqual(cache.get("a"), 2)
        now = 18
        self.assertNotIn("a", cache)
