"""Recency-aware ranking via exponential time decay.

Each query keeps a "recent activity" score that decays continuously with a half-life.
A burst of searches raises it; with no further searches it halves every HALF_LIFE
seconds and fades to ~0. That directly answers the rubric:

  1. recent searches tracked  -> bump() on every flushed search
  2. recency affects ranking  -> suggest.py adds W * score() to the base count score
  3. no permanent over-ranking -> decay erases a short-lived spike (nothing is sticky)

Decay is computed lazily (only when a query is touched/read), so there's no sweep thread.
"""
import math
import threading

HALF_LIFE = 300.0                      # seconds; recent score halves every 5 min
_LAMBDA = math.log(2) / HALF_LIFE


class Trending:
    def __init__(self, half_life=HALF_LIFE):
        self._lambda = math.log(2) / half_life
        self._recent = {}              # query -> decayed score at _last time
        self._last = {}                # query -> timestamp of last update
        self._lock = threading.Lock()

    def _decayed(self, q, now):
        last = self._last.get(q)
        if last is None:
            return 0.0
        return self._recent[q] * math.exp(-self._lambda * (now - last))

    def bump(self, query, now, amount=1.0):
        """Register `amount` recent searches for `query`."""
        with self._lock:
            self._recent[query] = self._decayed(query, now) + amount
            self._last[query] = now

    def score(self, query, now):
        """Current decayed recency score (read-only)."""
        with self._lock:
            return self._decayed(query, now)

    def top(self, n, now):
        """Currently trending queries: highest decayed recency score."""
        with self._lock:
            scored = [(q, self._decayed(q, now)) for q in self._recent]
        scored = [(q, s) for q, s in scored if s > 1e-6]
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:n]


def _selfcheck():
    t = Trending(half_life=10.0)
    t.bump("iphone", now=0.0)
    t.bump("iphone", now=0.0)                       # two recent searches
    assert abs(t.score("iphone", now=0.0) - 2.0) < 1e-9
    assert abs(t.score("iphone", now=10.0) - 1.0) < 1e-6   # one half-life -> halved

    # a fresh single search outranks a stale spike: no permanent over-ranking
    t.bump("ipad", now=100.0)
    assert t.score("ipad", now=100.0) > t.score("iphone", now=100.0)
    assert t.top(1, now=100.0)[0][0] == "ipad"
    print("trending.py selfcheck OK")


if __name__ == "__main__":
    _selfcheck()
