# HANDOFF — Search Typeahead System

Living doc. Updated as work progresses. Plan first, then a running log at the bottom.

## Stack decision (why)

- **Python 3.14 stdlib only** — no FastAPI/Redis. `http.server.ThreadingHTTPServer` for the API,
  `sqlite3` for the primary store. Zero `pip install` = trivially "easy to run locally", which the
  rubric rewards. Everything the assignment needs (consistent hashing, distributed cache, batch
  writer, trending) is in-process Python — a framework would not help.
- **SQLite = primary data store.** Real DB, so "batch writes reduce DB writes" is a real, measurable claim.
- **Distributed cache = N in-process logical nodes** on a consistent-hash ring. "Distributed" here is
  logical (the rubric says *logical* cache nodes); the ring code is identical to a multi-machine one.
- **Dataset = synthetic, 100k+ rows, Zipf counts**, deterministic (seeded). No network needed for the
  demo. `load_data.py` also ingests a real `query\tcount` TSV if you have one.

## Architecture (data flow)

```
Browser (index.html)
  │  GET /suggest?q=ip   (debounced)
  ▼
ThreadingHTTPServer (server.py)
  │
  ├─ /suggest ─► suggest.py ─► cache.py (consistent-hash ring → node → TTL lookup)
  │                              │ hit ─► return cached top-10
  │                              │ miss ─► store.py (SQLite prefix scan) + trending.py (recency score)
  │                              └────────► set cache, return
  │
  └─ /search ─► batch.py buffer (Counter aggregation, in-memory)
                  │ background thread, every N s OR M events
                  ▼
                store.py bulk_increment (one transaction)  + cache invalidation for touched prefixes
```

## Components

| File | Responsibility |
|------|----------------|
| `app/store.py` | SQLite primary store: prefix scan, bulk increment, counts |
| `app/cache.py` | Consistent-hash ring + per-node TTL cache, hit/miss stats, debug |
| `app/trending.py` | Recency-aware scoring (exponential time decay) |
| `app/batch.py` | Write buffer + background flush thread, cache invalidation |
| `app/suggest.py` | Orchestrates cache → store+trending → cache fill |
| `app/server.py` | Routes + static serving |
| `static/index.html` | UI: box, dropdown, keyboard nav, debounce, search submit |
| `scripts/load_data.py` | Generate/ingest dataset → SQLite |
| `scripts/bench.py` | Latency (p50/p95), cache hit rate, write-reduction report |
| `tests/` | One assert-based self-check per non-trivial module |

## Step-by-step plan (milestones)

1. [x] Project skeleton, plan, git init
2. [x] `store.py` — SQLite store + prefix scan
3. [x] `load_data.py` — generate 100k+ dataset, load to SQLite (108,370 rows)
4. [x] `cache.py` — consistent-hash ring + TTL nodes
5. [x] `trending.py` — recency decay scoring
6. [x] `batch.py` — buffer + background flush + invalidation
7. [x] `suggest.py` — orchestration
8. [x] `server.py` — /suggest, /search, /cache/debug, /trending, /stats, static
9. [x] `index.html` — full UI
10. [x] `bench.py` — perf report
11. [x] tests (self-checks)
12. [x] README — architecture, API docs, performance report, trade-offs

**Status: all milestones complete. Project runs end-to-end.**
Measured: /suggest p95 0.72ms, cache hit-rate 97.7%, write reduction 1000x.

## How to run (target)

```bash
python3 scripts/load_data.py        # build data/typeahead.db (~100k rows)
python3 -m app.server               # serve on http://localhost:8000
python3 scripts/bench.py            # latency + cache hit rate report
```

## Open trade-offs to write up in README

- Batch buffer is in-memory → crash before flush loses un-flushed increments. (Acceptable for demo;
  upgrade path: append-only WAL before buffering.)
- Trending uses exponential decay so short-lived spikes fade — no permanent over-ranking.
- Cache invalidation is per-touched-prefix on flush; TTL is the backstop for anything missed.

---

## Log

- Init: chose stdlib-only stack, synthetic dataset. Wrote plan. Starting build.
- store.py: SQLite store, prefix range scan via PK index, bulk_increment. Self-check OK.
- load_data.py: deterministic Zipf generator → 108,370 queries loaded in 0.46s. TSV/raw-log ingest too.
- cache.py: consistent-hash ring (MD5, 150 vnodes/node), per-node TTL, hit/miss stats. Self-check: even spread, 811/4000 moved on node add.
- trending.py: exponential time-decay recency score (5-min half-life). Self-check OK.
- batch.py: Counter buffer + background flush (interval OR size), trending bump, invalidation. Self-check OK.
- suggest.py: cache→store+trending orchestration, basic vs recency modes, candidate pool of 60. Self-check OK.
- server.py + index.html: full API + UI. Smoke-tested all endpoints.
- Bug found & fixed: batch invalidated raw prefixes but cache keys are "mode:prefix" → recency went stale. Centralized key scheme in suggest.cache_key; batch now invalidates via suggest.invalidate_query. Re-tested: recency promotes surged query, basic unchanged.
- bench.py: p50 0.61 / p95 0.72 / p99 1.10 ms, hit-rate 97.7%, write reduction 1000x.
- tests/run_all.py: all 5 self-checks pass.
- README: full docs incl. the 5 trending explanations + batch failure trade-off.
- DONE — working project, all rubric items covered (60 basic + 20 trending + 20 batch).
