import logging

from .keys import canonical_region, canonical_sku

log = logging.getLogger(__name__)


class PricingService:
    def __init__(self, backend, cache):
        self.backend = backend
        self.cache = cache

    def price(self, sku, region):
        key = (canonical_sku(sku), canonical_region(region))
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        cents = self.backend.get(*key)
        self.cache.put(key, cents)
        return cents

    def update_price(self, sku, region, cents):
        """Admin tool entry point."""
        self.backend.set(canonical_sku(sku), canonical_region(region), cents)
        self.cache.invalidate_sku(sku)
        log.info("price updated: %s %s -> %s", sku, region, cents)

    def import_prices(self, rows):
        """Nightly feed entry point. rows: iterable of dicts with sku, region, cents."""
        count = 0
        for row in rows:
            self.backend.set(canonical_sku(row["sku"]), canonical_region(row["region"]),
                             int(row["cents"]))
            count += 1
        log.info("imported %d prices", count)
        return count
