"""Batch writer: turn many /search submits into few DB writes.

Every submit lands in an in-memory Counter (O(1), no DB). A background thread flushes
the aggregated buffer to the store every `interval` seconds OR as soon as it reaches
`batch_size` distinct queries — whichever comes first. One flush = ONE bulk transaction,
no matter how many searches it represents. That ratio (searches / write_batches) is the
write-reduction evidence in the perf report.

On flush we also: bump trending for each touched query, and invalidate the cached
suggestion lists for that query's prefixes (via suggest) so new counts show up.

Failure trade-off: the buffer is in memory. A crash before a flush loses at most one
interval's un-flushed increments (counts only — no user data). Acceptable for this
system; the upgrade path is an append-only WAL written before buffering, replayed on boot.
"""
import threading
import time
from collections import Counter


class BatchWriter:
    def __init__(self, store, suggest, trending, batch_size=500, interval=1.0):
        self.store = store
        self.suggest = suggest
        self.trending = trending
        self.batch_size = batch_size
        self.interval = interval
        self._buf = Counter()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        # metrics
        self.total_submitted = 0
        self.flushes = 0
        self.last_flush_size = 0

    def submit(self, query):
        query = (query or "").strip().lower()
        if not query:
            return
        with self._lock:
            self._buf[query] += 1
            self.total_submitted += 1
            if len(self._buf) >= self.batch_size:
                self._wake.set()        # threshold reached -> flush now, don't wait for the timer

    def flush(self, now=None):
        now = time.time() if now is None else now
        with self._lock:
            if not self._buf:
                return 0
            deltas = dict(self._buf)
            self._buf = Counter()
        self.store.bulk_increment(deltas, now)        # ONE transaction for the whole batch
        for q, n in deltas.items():
            self.trending.bump(q, now, amount=n)      # recency reflects the just-written searches
            self.suggest.invalidate_query(q)          # refresh suggestions for affected prefixes
        self.flushes += 1
        self.last_flush_size = len(deltas)
        return len(deltas)

    # --- background loop ---
    def start(self):
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, name="batch-flusher", daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            self._wake.wait(self.interval)   # wakes on timer OR threshold
            self._wake.clear()
            self.flush()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=2)
        self.flush()                          # drain whatever is buffered

    def metrics(self):
        return {
            "submitted": self.total_submitted,
            "flushes": self.flushes,
            "last_flush_size": self.last_flush_size,
            "buffered_now": len(self._buf),
            "write_reduction": (
                round(self.total_submitted / self.store.write_batches, 1)
                if self.store.write_batches else None
            ),
        }


def _selfcheck():
    import os, tempfile
    from app.store import Store
    from app.cache import ConsistentHashCache
    from app.suggest import Suggest, cache_key
    from app.trending import Trending

    store = Store(os.path.join(tempfile.mkdtemp(), "b.db"))
    cache = ConsistentHashCache(num_nodes=2)
    trending = Trending()
    suggest = Suggest(store, cache, trending)
    bw = BatchWriter(store, suggest, trending, batch_size=10_000, interval=999)

    cache.set(cache_key("recency", "ip"), [("ipad", 1)], now=0.0)   # pretend a cached suggestion
    for _ in range(50):
        bw.submit("iphone")
    for _ in range(20):
        bw.submit("ipad")
    assert store.write_batches == 0                       # nothing written yet — still buffered

    bw.flush(now=100.0)
    assert store.get_count("iphone") == 50                # 50 submits aggregated...
    assert store.write_batches == 1                       # ...into ONE write
    assert cache.get(cache_key("recency", "ip"), now=100.0) is None  # touched prefix invalidated
    assert trending.score("iphone", now=100.0) > 0        # trending bumped
    assert bw.metrics()["write_reduction"] == 70.0        # 70 submits / 1 batch
    print("batch.py selfcheck OK")


if __name__ == "__main__":
    _selfcheck()
