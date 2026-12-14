import unittest

from ttl_cache import TTLCache


class OverwriteTest(unittest.TestCase):
    def test_overwrite_updates_eviction_order(self):
        cache = TTLCache(2, 10, clock=lambda: 0)
        cache.put("first", 1)
        cache.put("second", 2)
        cache.put("first", 3)
        cache.put("third", 4)
        self.assertEqual(cache.get("first"), 3)
        self.assertNotIn("second", cache)
