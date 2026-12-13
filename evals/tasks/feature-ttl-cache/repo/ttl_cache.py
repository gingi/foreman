import time


class TTLCache:
    """A least-recently-used cache whose entries also expire.

    TTLCache(capacity, ttl, clock=time.monotonic)
      capacity: maximum number of live entries (>= 1, else ValueError).
      ttl: seconds an entry stays valid after it was last *written* (> 0, else ValueError).
      clock: zero-argument callable returning the current time in seconds.

    get(key, default=None): return the value if present and not expired, else default.
      A successful get marks the entry most recently used. It does not extend its ttl.
      An entry expires when clock() - write_time >= ttl.
    put(key, value): insert or overwrite; resets the entry's ttl and marks it most
      recently used. If this makes the cache exceed capacity, first drop expired
      entries, then evict the least recently used entry.
    __len__(): number of entries that are not expired at the current clock time.
    __contains__(key): True if get(key) would find the key; does not change recency.
    """

    def __init__(self, capacity, ttl, clock=time.monotonic):
        raise NotImplementedError

    def get(self, key, default=None):
        raise NotImplementedError

    def put(self, key, value):
        raise NotImplementedError

    def __len__(self):
        raise NotImplementedError

    def __contains__(self, key):
        raise NotImplementedError
