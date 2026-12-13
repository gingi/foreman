import unittest

from pricing.backend import PriceBackend
from pricing.cache import PriceCache
from pricing.keys import canonical_region, canonical_sku
from pricing.service import PricingService


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class KeysTest(unittest.TestCase):
    def test_canonical(self):
        self.assertEqual(canonical_sku(" bk-1042 "), "BK-1042")
        self.assertEqual(canonical_region("Europe"), "eu")
        with self.assertRaises(ValueError):
            canonical_region("mars")


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.backend = PriceBackend({("BK-1042", "eu"): 2499, ("BK-7", "us"): 999})
        self.service = PricingService(self.backend, PriceCache(300, self.clock))

    def test_price_is_cached(self):
        self.assertEqual(self.service.price("BK-1042", "eu"), 2499)
        self.assertEqual(self.service.price("BK-1042", "europe"), 2499)
        self.assertEqual(self.backend.reads, 1)

    def test_cache_expires(self):
        self.service.price("BK-7", "us")
        self.clock.now = 301
        self.service.price("BK-7", "us")
        self.assertEqual(self.backend.reads, 2)

    def test_update_price(self):
        self.service.price("BK-1042", "eu")
        self.service.update_price("BK-1042", "eu", 1999)
        self.assertEqual(self.service.price("BK-1042", "eu"), 1999)


if __name__ == "__main__":
    unittest.main()
