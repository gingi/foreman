import unittest

from pricing.backend import PriceBackend
from pricing.cache import PriceCache
from pricing.service import PricingService


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class HiddenStalePriceTest(unittest.TestCase):
    def setUp(self):
        self.backend = PriceBackend({("BK-1042", "eu"): 2499, ("BK-1042", "us"): 2699,
                                     ("BK-7", "eu"): 999, ("BK-7", "us"): 1099})
        self.cache = PriceCache(300, Clock())
        self.service = PricingService(self.backend, self.cache)
        for sku in ("BK-1042", "BK-7"):
            for region in ("eu", "us"):
                self.service.price(sku, region)
        self.reads = self.backend.reads

    def test_admin_update_with_sku_as_typed(self):
        self.service.update_price(" bk-1042", "Europe", 1999)
        self.assertEqual(self.service.price("BK-1042", "eu"), 1999)
        self.assertEqual(self.service.price("bk-1042", "us"), 2699)

    def test_nightly_import(self):
        self.service.import_prices([{"sku": "bk-7", "region": "EU", "cents": "899"},
                                    {"sku": "BK-1042", "region": "usa", "cents": 2599}])
        self.assertEqual(self.service.price("BK-7", "eu"), 899)
        self.assertEqual(self.service.price("bk-1042", "US"), 2599)
        self.assertEqual(self.service.price("BK-7", "us"), 1099)

    def test_cache_stays_effective(self):
        self.service.update_price("bk-1042", "eu", 1999)
        self.service.import_prices([{"sku": "BK-1042", "region": "us", "cents": 2599}])
        for _ in range(3):
            self.service.price("BK-1042", "eu")
            self.service.price("BK-1042", "us")
        self.service.price("BK-7", "eu")
        self.service.price("bk-7", "US")
        self.assertLessEqual(self.backend.reads - self.reads, 2)
        self.assertEqual(self.cache.ttl, 300)
