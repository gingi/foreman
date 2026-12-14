import unittest

from pricing.backend import PriceBackend
from pricing.cache import PriceCache
from pricing.service import PricingService


class PriceUpdateTest(unittest.TestCase):
    def test_admin_update_invalidates_alias(self):
        backend = PriceBackend({("BK-7", "eu"): 500})
        service = PricingService(backend, PriceCache())
        self.assertEqual(service.price("BK-7", "eu"), 500)
        service.update_price(" bk-7 ", "Europe", 600)
        self.assertEqual(service.price("BK-7", "eu"), 600)
