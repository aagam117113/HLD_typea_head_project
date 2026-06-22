"""Performance report — runs against the live server (start it first).

Measures what the rubric asks for:
  - /suggest latency: p50 / p95 / p99 (real end-to-end HTTP)
  - cache hit rate over the benchmark run (from /stats deltas)
  - write reduction from batching (searches submitted vs DB write transactions)

Usage:
    python3 -m app.server &            # in another terminal
    python3 scripts/bench.py
    python3 scripts/bench.py --n 5000 --base http://localhost:8000
"""
import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request

# Repeated prefixes => realistic traffic where popular prefixes get cache hits.
PREFIXES = ["a", "ap", "app", "appl", "apple", "apple ", "sam", "sams", "samsung",
            "best", "best s", "best samsung", "python", "java", "javascript", "lap",
            "laptop", "ph", "cha", "gam", "new", "sony", "dell", "wir", "blu", "boat",
            "nik", "head", "ear", "doc", "lin", "react", "node", "ssd", "ram"]


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return json.loads(r.read())


def _post(base, query):
    req = urllib.request.Request(base + "/search", data=json.dumps({"query": query}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        r.read()


def pct(xs, p):
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, int(round((p / 100) * (len(xs) - 1)))))
    return xs[k]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--n", type=int, default=3000, help="suggest requests")
    ap.add_argument("--writes", type=int, default=2000, help="search posts for write-reduction test")
    args = ap.parse_args()

    try:
        _get(args.base, "/healthz")
    except urllib.error.URLError:
        print(f"Cannot reach {args.base} — start the server:  python3 -m app.server")
        return

    s0 = _get(args.base, "/stats")

    # --- suggest latency (mix of recency + basic) ---
    lat = []
    for i in range(args.n):
        prefix = PREFIXES[i % len(PREFIXES)]
        mode = "recency" if i % 2 else "basic"
        t = time.perf_counter()
        _get(args.base, f"/suggest?q={urllib.parse.quote(prefix)}&mode={mode}")
        lat.append((time.perf_counter() - t) * 1000)

    # --- write-reduction: hammer /search, then read how many DB writes it took ---
    for i in range(args.writes):
        _post(args.base, PREFIXES[i % len(PREFIXES)])
    time.sleep(1.5)  # let the batch flusher drain
    s1 = _get(args.base, "/stats")

    hits = s1["cache"]["hits"] - s0["cache"]["hits"]
    misses = s1["cache"]["misses"] - s0["cache"]["misses"]
    hit_rate = hits / (hits + misses) if (hits + misses) else 0
    db_reads = s1["store"]["reads"] - s0["store"]["reads"]
    subs = s1["batch"]["submitted"] - s0["batch"]["submitted"]
    batches = s1["store"]["write_batches"] - s0["store"]["write_batches"]

    print("=" * 56)
    print("PERFORMANCE REPORT")
    print("=" * 56)
    print(f"dataset rows           : {s1['rows']:,}")
    print(f"cache nodes            : {s1['cache']['nodes']} (consistent hashing)")
    print("-" * 56)
    print(f"/suggest requests      : {args.n}")
    print(f"  latency p50          : {pct(lat,50):.2f} ms")
    print(f"  latency p95          : {pct(lat,95):.2f} ms")
    print(f"  latency p99          : {pct(lat,99):.2f} ms")
    print(f"  mean                 : {sum(lat)/len(lat):.2f} ms")
    print(f"  throughput           : {args.n/ (sum(lat)/1000):.0f} req/s (sequential)")
    print("-" * 56)
    print(f"cache hit rate         : {hit_rate*100:.1f}%  ({hits} hits / {hits+misses})")
    print(f"DB reads during run    : {db_reads}  (only on cache misses)")
    print("-" * 56)
    print(f"searches submitted     : {subs}")
    print(f"DB write transactions  : {batches}")
    if batches:
        print(f"WRITE REDUCTION        : {subs/batches:.1f}x  ({subs} searches -> {batches} writes)")
    print("=" * 56)


if __name__ == "__main__":
    main()
