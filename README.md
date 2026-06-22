# Search Typeahead System

A search-suggestion backend + UI: type a prefix, get the top-10 popular queries instantly,
served from a **consistent-hash distributed cache** in front of a SQLite store. Search
submissions are **batched** before hitting the DB, and ranking can be **recency-aware** (trending).

**Stdlib only — no `pip install`, no Redis, no Node.** Python 3.8+ and a browser.

```bash
python3 scripts/load_data.py     # 1. build the dataset (~108k queries) -> data/typeahead.db
python3 -m app.server            # 2. serve on http://localhost:8000  (open it)
python3 scripts/bench.py         # 3. (optional, server must be running) performance report
```

---

## What it does (mapped to the rubric)

| Requirement | Where |
|---|---|
| Suggestions: ≤10, prefix-match, count-desc, handles empty/missing/mixed-case/no-match | `app/suggest.py`, `app/store.py` |
| UI: box, dropdown, debounce, keyboard nav, submit, loading/error | `static/index.html` |
| Dummy search API returning `{"message":"Searched"}` + query-count update | `app/server.py`, `app/batch.py` |
| Distributed cache via **consistent hashing**, with TTL/invalidation | `app/cache.py` |
| **Trending** (recency-aware ranking) | `app/trending.py`, `app/suggest.py` |
| **Batch writes** (buffer → periodic/size flush, aggregation) | `app/batch.py` |
| Perf: p95 latency, cache hit rate, write reduction | `scripts/bench.py` |

---

## Architecture

```
                      Browser  (static/index.html)
                         │  GET /suggest?q=ip&mode=recency   (debounced 140ms, cancels stale)
                         ▼
            ┌────────────────────────────┐
            │  ThreadingHTTPServer        │   one thread per request (stdlib http.server)
            │  app/server.py             │
            └───────┬─────────────┬───────┘
            /suggest│             │/search (POST)
                    ▼             ▼
        ┌───────────────────┐   ┌──────────────────────────┐
        │ app/suggest.py    │   │ app/batch.py             │
        │ cache → store     │   │ in-memory Counter buffer │
        └───┬───────────┬───┘   │ flush every N s OR M qs  │
            │ hit       │ miss  └───────────┬──────────────┘
            │           ▼                   │ ONE bulk txn per flush
            │   ┌───────────────┐           │ + bump trending
            │   │ app/store.py  │◄──────────┘ + invalidate touched prefixes
            │   │ SQLite (PK    │
            │   │ index → prefix│
            │   │ range scan)   │
            │   └───────────────┘
            ▼
    ┌──────────────────────────────────────────┐
    │ app/cache.py  — consistent-hash ring      │
    │  key = "mode:prefix"                       │
    │  hash(key) → vnode → node-k (TTL dict)     │
    │  nodes: node-0 node-1 node-2 node-3        │
    └──────────────────────────────────────────┘
```

**Read path** (`/suggest`): hash `mode:prefix` onto the ring → owning cache node →
hit returns cached top-10; miss reads a candidate pool from SQLite, ranks it, fills the cache.

**Write path** (`/search`): append to an in-memory aggregating buffer and return immediately.
A background thread flushes the buffer to SQLite in **one transaction**, bumps trending, and
invalidates the cached suggestion lists for the affected prefixes.

| File | Responsibility |
|---|---|
| `app/store.py` | SQLite primary store: prefix range scan, bulk increment, metrics |
| `app/cache.py` | Consistent-hash ring + per-node TTL cache + hit/miss stats + `/cache/debug` |
| `app/trending.py` | Recency scoring via exponential time decay |
| `app/batch.py` | Write buffer + background flush + invalidation + trending bump |
| `app/suggest.py` | Orchestrates cache → store+trending; owns the cache-key scheme |
| `app/server.py` | Routes + static serving |
| `static/index.html` | Single-file UI (vanilla JS, no build step) |
| `scripts/load_data.py` | Build/ingest the dataset into SQLite |
| `scripts/bench.py` | Performance report against the live server |
| `tests/run_all.py` | Runs every module's self-check |

---

## Dataset

**Default: synthetic, deterministic, 108,370 unique queries** with Zipf-distributed counts —
no network needed, reproducible every run. Queries look real (`best samsung phone`,
`python interview questions`) so the demo reads naturally. Counts follow `count = 2_000_000 / rank^1.05`,
where rank comes from a popularity heuristic (head words + shorter queries rank higher).

**Use a real open dataset instead** — any file of `query<TAB>count`:

```bash
python3 scripts/load_data.py --input your_dataset.tsv
```

A raw query log (one query per line, no counts) also works — duplicates are aggregated into counts,
satisfying *"if the dataset does not include counts, derive them by aggregation."*

---

## API

### `GET /suggest?q=<prefix>&limit=10&mode=recency`
Up to `limit` (≤50) suggestions starting with `q`, ranked by `mode` (`recency` default, or `basic`).
Empty/missing `q` → empty list. Case-insensitive.
```json
{ "prefix": "best samsung", "mode": "recency",
  "suggestions": [ {"query": "best samsung phone", "count": 553}, ... ] }
```

### `POST /search`  body `{"query": "..."}`
Dummy response; records the search into the batch buffer (insert if new, increment if existing).
```json
{ "message": "Searched" }
```

### `GET /cache/debug?prefix=<prefix>&mode=recency`
Which cache node owns the key and whether it's currently a hit or miss.
```json
{ "prefix": "recency:best samsung", "node": "node-2", "result": "hit", "node_keys": 1 }
```

### `GET /trending?limit=10`
Queries with the highest recent (decayed) activity.
```json
{ "trending": [ {"query": "apple watch", "count": 3713, "recent_score": 24.9}, ... ] }
```

### `GET /stats`
Rows, cache hit-rate + per-node key counts, DB read/write counts, batch write-reduction ratio.

### `GET /healthz` → `{"ok": true}`

---

## Design choices & trade-offs

**Storage — SQLite.** A real, durable DB so "batching reduces DB writes" is a measurable claim.
The `query` column is the PRIMARY KEY, so a prefix lookup is an **index range scan**
`WHERE query >= :p AND query < :p+'￿'` — no full table scan, no separate trie to keep in sync.
WAL mode + one connection per thread gives concurrent reads. *Trade-off:* a trie/Redis sorted-set
would shave the cold-miss path, but the cache already makes misses rare (see perf), so it isn't worth the complexity.

**Cache — N in-process nodes on a consistent-hash ring.** Each node is a TTL dict; the ring (150
virtual nodes/node, MD5 hashing) maps each `mode:prefix` key to exactly one node. "Distributed" is
logical, but the routing is identical to a real cluster — replace `CacheNode` with a network client
and nothing else changes. **Why consistent hashing, not `hash % N`:** adding/removing a node remaps
only ~K/N keys instead of nearly all of them (measured: adding a 5th node moved 811/4000 ≈ 20% of keys).
TTL (default 30s) is the staleness backstop; explicit invalidation on write is the fast path.

**Trending — exponential time decay** (below).

**Batch writes — in-memory aggregating buffer** (below).

---

## Trending (recency-aware ranking)

`basic` mode sorts by all-time count. `recency` mode sorts by
`log1p(count) + W · recency_score(query)` (`W = 2.0`). The five required points:

1. **How recent searches are tracked.** Each flushed search calls `trending.bump(query)`, which keeps
   a per-query score that **decays exponentially** with a 5-minute half-life. Decay is computed lazily
   on read (`score = stored · e^(-λ·Δt)`), so there's no background sweep.
2. **How recency affects ranking.** On a cache miss we pull a **candidate pool of 60** prefix matches
   (not just 10) so a query that's #25 by all-time count but spiking right now can be promoted into the
   top 10. The recency score is added to the log-count score.
3. **No permanent over-ranking.** Because the score decays, a short-lived spike fades to ~0 within a few
   half-lives. Nothing is sticky — a query stays elevated only while it keeps being searched.
4. **Cache update when rankings change.** Each flush invalidates the cached suggestion lists for every
   prefix of every touched query (both modes), so the next `/suggest` recomputes with fresh scores.
   TTL covers anything missed.
5. **Trade-offs (freshness vs latency vs complexity).** Recency lags by at most one flush interval (~1s) —
   we trade a little freshness for far fewer DB writes and cache churn. The candidate pool of 60 costs a
   slightly larger miss-path read in exchange for letting recency actually re-order results. `W` and the
   half-life are the two knobs; both are constants you can tune.

**See the difference** (with the server running):
```bash
for i in $(seq 30); do curl -s -XPOST localhost:8000/search -d '{"query":"apple watch"}' >/dev/null; done; sleep 1.5
curl -s "localhost:8000/suggest?q=apple&mode=basic"     # apple watch sits where its count puts it
curl -s "localhost:8000/suggest?q=apple&mode=recency"   # apple watch jumps to the top
```

---

## Batch writes

`/search` never writes to SQLite synchronously. It appends to an in-memory `Counter` (O(1)) and returns.
A background thread flushes when **either** the interval elapses (`FLUSH_INTERVAL`, default 1s) **or** the
buffer reaches `BATCH_SIZE` distinct queries (default 500) — whichever comes first. Repeated queries are
**aggregated** (5 searches for `x` → one `+5`), and the whole buffer goes out in **one transaction**.

**Failure trade-off.** The buffer is in memory, so a crash before a flush loses up to one interval's
un-flushed increments — counts only, never user data, and bounded (≤1s or ≤500 queries). For an analytics
counter that's acceptable. **Upgrade path:** write an append-only WAL line *before* buffering and replay it
on boot for at-least-once durability; we skip it here because the data is non-critical and it would add a
disk write back into the hot path we're trying to remove.

---

## Performance (measured)

`python3 scripts/bench.py --n 3000 --writes 2000` against the live server, 108k-row dataset, 4 cache nodes:

```
/suggest  p50 0.61 ms   p95 0.72 ms   p99 1.10 ms   (real end-to-end HTTP)
cache hit rate   97.7%   (2932/3000)           DB reads during run: 68 (misses only)
write reduction  1000x   (2000 searches -> 2 DB write transactions)
```

Numbers vary by machine; rerun the benchmark for yours. (The benchmark posts test searches, so rerun
`scripts/load_data.py` afterward to reset the dataset.)

**Consistent-hashing evidence** is printed by the cache self-check:
```bash
python3 -m app.cache
# spread={'node-0':933,'node-3':1005,'node-1':1055,'node-2':1007}, moved_on_add=811/4000
```
Even key spread across nodes, and adding a node remaps only ~20% of keys.

---

## Configuration (env vars)

`PORT` (8000) · `DB` (data/typeahead.db) · `CACHE_NODES` (4) · `BATCH_SIZE` (500) ·
`FLUSH_INTERVAL` seconds (1.0) · `RECENCY_WEIGHT` (2.0).

```bash
CACHE_NODES=8 FLUSH_INTERVAL=0.5 python3 -m app.server
```

## Tests

```bash
python3 tests/run_all.py     # every module ships one assert-based self-check
```

## Layout
```
app/      store.py cache.py trending.py batch.py suggest.py server.py
scripts/  load_data.py bench.py
static/   index.html
tests/    run_all.py
data/     typeahead.db  (generated; git-ignored)
```
