class PriceBackend:
    """Stand-in for the slow pricing database. Keys are canonical (SKU, region)."""

    def __init__(self, prices=None):
        self._prices = dict(prices or {})
        self.reads = 0

    def get(self, sku, region):
        self.reads += 1
        try:
            return self._prices[(sku, region)]
        except KeyError:
            raise KeyError(f"no price for {sku} in {region}") from None

    def set(self, sku, region, cents):
        if cents < 0:
            raise ValueError("price must be non-negative")
        self._prices[(sku, region)] = cents
