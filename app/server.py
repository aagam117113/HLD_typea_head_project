"""HTTP server — stdlib ThreadingHTTPServer, one thread per request.

Routes:
  GET  /                      -> the UI (static/index.html)
  GET  /suggest?q=&limit=&mode=  -> up to `limit` suggestions (mode: recency|basic)
  POST /search   {"query":..} -> {"message":"Searched"} and buffers the search
  GET  /cache/debug?prefix=&mode=  -> which cache node owns the key + hit/miss
  GET  /trending?limit=       -> recency-ranked trending queries
  GET  /stats                 -> cache hit-rate, DB read/write counts, batch write-reduction
  GET  /healthz               -> {"ok":true}

Run:  python3 -m app.server   (load_data.py must have built the DB first)
Env:  PORT, DB, CACHE_NODES, BATCH_SIZE, FLUSH_INTERVAL, RECENCY_WEIGHT
"""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from app.batch import BatchWriter
from app.cache import ConsistentHashCache
from app.store import Store
from app.suggest import Suggest, cache_key
from app.trending import Trending

_STATIC = os.path.join(os.path.dirname(__file__), os.pardir, "static", "index.html")


def _env_int(name, default):
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


# --- singletons (built in main) ---
STORE = CACHE = TRENDING = SUGGEST = BATCH = INDEX_HTML = None


def build():
    global STORE, CACHE, TRENDING, SUGGEST, BATCH, INDEX_HTML
    STORE = Store(os.environ.get("DB", Store().path))
    CACHE = ConsistentHashCache(num_nodes=_env_int("CACHE_NODES", 4))
    TRENDING = Trending()
    SUGGEST = Suggest(STORE, CACHE, TRENDING,
                      recency_weight=float(os.environ.get("RECENCY_WEIGHT", 2.0)))
    BATCH = BatchWriter(STORE, SUGGEST, TRENDING,
                        batch_size=_env_int("BATCH_SIZE", 500),
                        interval=float(os.environ.get("FLUSH_INTERVAL", 1.0)))
    with open(_STATIC, "rb") as f:
        INDEX_HTML = f.read()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):           # quiet: don't spam stderr per request
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _q(self, parsed):
        return parse_qs(parsed.query)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path in ("/", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(INDEX_HTML)))
                self.end_headers()
                self.wfile.write(INDEX_HTML)
            elif path == "/suggest":
                q = self._q(parsed)
                prefix = (q.get("q", [""])[0])
                limit = min(int(q.get("limit", ["10"])[0]), 50)
                mode = q.get("mode", ["recency"])[0]
                mode = mode if mode in ("recency", "basic") else "recency"
                self._json({"prefix": prefix, "mode": mode,
                            "suggestions": SUGGEST.suggest(prefix, limit=limit, mode=mode)})
            elif path == "/cache/debug":
                q = self._q(parsed)
                prefix = q.get("prefix", [""])[0].strip().lower()
                mode = q.get("mode", ["recency"])[0]
                self._json(CACHE.debug(cache_key(mode, prefix)))
            elif path == "/trending":
                limit = min(int(self._q(parsed).get("limit", ["10"])[0]), 50)
                self._json({"trending": SUGGEST.trending_now(limit=limit)})
            elif path == "/stats":
                self._json({
                    "rows": STORE.row_count(),
                    "store": STORE.metrics(),
                    "cache": CACHE.stats(),
                    "batch": BATCH.metrics(),
                })
            elif path == "/healthz":
                self._json({"ok": True})
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/search":
            return self._json({"error": "not found"}, 404)
        try:
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length else b""
            query = ""
            if raw:
                try:
                    query = (json.loads(raw) or {}).get("query", "")
                except json.JSONDecodeError:
                    query = ""
            if not query:                                  # fall back to ?q= for convenience
                query = self._q(parsed).get("q", [""])[0]
            if query and query.strip():
                BATCH.submit(query)                        # buffered, not written synchronously
            self._json({"message": "Searched"})            # dummy response per spec
        except Exception as e:
            self._json({"error": str(e)}, 500)


def main():
    build()
    port = _env_int("PORT", 8000)
    if STORE.row_count() == 0:
        print("WARNING: store is empty — run:  python3 scripts/load_data.py")
    BATCH.start()
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"typeahead serving on http://localhost:{port}  ({STORE.row_count():,} queries, "
          f"{CACHE.stats()['nodes']} cache nodes)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down...")
    finally:
        BATCH.stop()
        srv.server_close()


if __name__ == "__main__":
    main()
