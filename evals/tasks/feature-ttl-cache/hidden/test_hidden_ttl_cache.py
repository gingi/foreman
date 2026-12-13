import unittest
from ttl_cache import TTLCache


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class HiddenTTLCacheTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()

    def test_validation(self):
        for cap, ttl in ((0, 1), (1, 0), (1, -1)):
            with self.assertRaises(ValueError):
                TTLCache(cap, ttl, self.clock)

    def test_get_put_default(self):
        c = TTLCache(2, 10, self.clock)
        c.put("a", 1)
        self.assertEqual(c.get("a"), 1)
        self.assertEqual(c.get("zz", "d"), "d")

    def test_expiry_boundary(self):
        c = TTLCache(2, 10, self.clock)
        c.put("a", 1)
        self.clock.t = 9.999
        self.assertEqual(c.get("a"), 1)
        self.clock.t = 10
        self.assertIsNone(c.get("a"))
        self.assertNotIn("a", c)

    def test_get_does_not_extend_ttl(self):
        c = TTLCache(2, 10, self.clock)
        c.put("a", 1)
        self.clock.t = 5
        c.get("a")
        self.clock.t = 10
        self.assertIsNone(c.get("a"))

    def test_put_resets_ttl(self):
        c = TTLCache(2, 10, self.clock)
        c.put("a", 1)
        self.clock.t = 5
        c.put("a", 2)
        self.clock.t = 14
        self.assertEqual(c.get("a"), 2)

    def test_lru_eviction_respects_get(self):
        c = TTLCache(2, 100, self.clock)
        c.put("a", 1)
        c.put("b", 2)
        c.get("a")
        c.put("c", 3)
        self.assertIn("a", c)
        self.assertNotIn("b", c)
        self.assertIn("c", c)

    def test_expired_dropped_before_lru_eviction(self):
        c = TTLCache(2, 10, self.clock)
        c.put("old", 1)
        self.clock.t = 5
        c.put("fresh", 2)
        c.get("old")  # old is now most recently used, but expires at t=10
        self.clock.t = 11
        c.put("new", 3)
        self.assertIn("fresh", c)
        self.assertIn("new", c)

    def test_len_counts_live_only(self):
        c = TTLCache(3, 10, self.clock)
        c.put("a", 1)
        self.clock.t = 6
        c.put("b", 2)
        self.assertEqual(len(c), 2)
        self.clock.t = 10
        self.assertEqual(len(c), 1)

    def test_contains_does_not_change_recency(self):
        c = TTLCache(2, 100, self.clock)
        c.put("a", 1)
        c.put("b", 2)
        self.assertIn("a", c)
        c.put("c", 3)
        self.assertNotIn("a", c)
