import time


class PriceCache:
    """TTL cache of prices keyed by (sku, region)."""

    def __init__(self, ttl_seconds=300, clock=time.monotonic):
        self.ttl = ttl_seconds
        self.clock = clock
        self._entries = {}

    def get(self, key):
        hit = self._entries.get(key)
        if hit is None:
            return None
        value, expires = hit
        if self.clock() >= expires:
            del self._entries[key]
            return None
        return value

    def put(self, key, value):
        self._entries[key] = (value, self.clock() + self.ttl)

    def invalidate_sku(self, sku):
        """Drop every cached region for `sku`."""
        for key in [k for k in self._entries if k[0] == sku]:
            del self._entries[key]

    def __len__(self):
        return len(self._entries)
