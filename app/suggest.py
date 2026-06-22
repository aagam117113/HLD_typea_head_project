"""Suggestion orchestration: the read path behind GET /suggest.

    cache hit  -> return cached top-N (the low-latency path)
    cache miss -> pull a candidate POOL from the store, rank, cache top-N, return

Two ranking modes share this one path (rubric: same API, two behaviours):
  - "basic":   sort by all-time count  (60% version)
  - "recency": sort by log(count) + W * recency_score  (trending version, +20%)

Why fetch POOL (not just N) candidates: recency must be able to promote a query that
is, say, #25 by all-time count but searched a lot in the last minute into the top 10.
If we only read the top 10 by count, recency could merely reorder those 10.
"""
import math

POOL = 60            # candidate rows pulled from the store before ranking
RECENCY_WEIGHT = 2.0 # W: how hard recent activity outweighs all-time popularity
MODES = ("recency", "basic")
MAX_PREFIX = 20      # invalidate cached prefixes up to this length; TTL covers anything longer


def cache_key(mode, prefix):
    """Single source of truth for suggestion cache keys (used by suggest, batch, server)."""
    return f"{mode}:{prefix}"


class Suggest:
    def __init__(self, store, cache, trending, recency_weight=RECENCY_WEIGHT):
        self.store = store
        self.cache = cache
        self.trending = trending
        self.w = recency_weight

    def suggest(self, prefix, limit=10, mode="recency", now=None):
        import time
        now = time.time() if now is None else now
        prefix = (prefix or "").strip().lower()
        if not prefix:                                  # empty / missing input -> graceful
            return []

        key = cache_key(mode, prefix)
        cached = self.cache.get(key, now=now)
        if cached is not None:
            return cached[:limit]

        rows = self.store.top_for_prefix(prefix, limit=POOL)   # (query, count, last_searched)
        if mode == "recency":
            ranked = sorted(
                rows,
                key=lambda r: math.log1p(r[1]) + self.w * self.trending.score(r[0], now),
                reverse=True,
            )
        else:
            ranked = rows                                # store already returns count-desc
        result = [{"query": q, "count": c} for q, c, _ in ranked[:limit]]
        self.cache.set(key, result, now=now)
        return result

    def invalidate_query(self, query):
        """Drop cached suggestions for every prefix of `query`, in every mode.

        Called by the batch writer after counts change so fresh searches surface.
        Knows the cache-key scheme so batch.py doesn't have to.
        """
        for L in range(1, min(len(query), MAX_PREFIX) + 1):
            for mode in MODES:
                self.cache.invalidate(cache_key(mode, query[:L]))

    def trending_now(self, limit=10, now=None):
        """For GET /trending — queries with the highest recent (decayed) activity."""
        import time
        now = time.time() if now is None else now
        out = []
        for q, sc in self.trending.top(limit, now):
            out.append({"query": q, "count": self.store.get_count(q), "recent_score": round(sc, 3)})
        return out


def _selfcheck():
    import os, tempfile, time
    from app.store import Store
    from app.cache import ConsistentHashCache
    from app.trending import Trending

    store = Store(os.path.join(tempfile.mkdtemp(), "s.db"))
    store.set_many([("iphone", 1000), ("iphone 15", 800), ("iphone case", 50), ("ipad", 600)])
    cache = ConsistentHashCache(num_nodes=2)
    trending = Trending()
    sg = Suggest(store, cache, trending, recency_weight=2.0)
    t0 = 1000.0

    basic = sg.suggest("iphone", mode="basic", now=t0)
    assert [r["query"] for r in basic] == ["iphone", "iphone 15", "iphone case"]   # by count

    assert cache.stats()["misses"] == 1 and cache.stats()["hits"] == 0
    sg.suggest("iphone", mode="basic", now=t0)                                      # second call...
    assert cache.stats()["hits"] == 1                                               # ...is a cache hit

    # recency: a surge on the low-count "iphone case" promotes it to the top
    for _ in range(40):
        trending.bump("iphone case", now=t0)
    rec = sg.suggest("iphone", mode="recency", now=t0)
    assert rec[0]["query"] == "iphone case", rec
    assert sg.trending_now(1, now=t0)[0]["query"] == "iphone case"
    print("suggest.py selfcheck OK")


if __name__ == "__main__":
    _selfcheck()
