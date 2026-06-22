"""Primary data store: SQLite table of (query, count, last_searched).

The store is the source of truth. Suggestions read from it only on a cache miss;
writes arrive only in batches from app.batch (never one-per-search). All counters
here (reads / write_batches / write_rows) are what the perf report uses to show
that batching cuts DB writes.
"""
import os
import sqlite3
import threading

DEFAULT_DB = os.path.join(os.path.dirname(__file__), os.pardir, "data", "typeahead.db")

# Upper bound for a prefix range scan. '￿' sorts after any ASCII continuation,
# so [prefix, prefix+'￿') captures every query starting with `prefix` while
# still using the PRIMARY KEY index (no full scan).
_HI = "￿"


class Store:
    def __init__(self, path=DEFAULT_DB):
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._local = threading.local()          # one connection per thread (WAL = concurrent reads)
        self._wlock = threading.Lock()
        # metrics
        self.reads = 0
        self.write_batches = 0
        self.write_rows = 0
        self._init_schema()

    def _conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=False)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = c
        return c

    def _init_schema(self):
        c = self._conn()
        c.execute(
            "CREATE TABLE IF NOT EXISTS queries ("
            "  query TEXT PRIMARY KEY,"      # PK index powers the prefix range scan
            "  count INTEGER NOT NULL,"
            "  last_searched REAL DEFAULT 0)"
        )
        c.commit()

    def top_for_prefix(self, prefix, limit=10):
        """Top `limit` queries starting with `prefix`, by count desc. Case-insensitive."""
        prefix = (prefix or "").strip().lower()
        if not prefix:
            return []
        self.reads += 1
        cur = self._conn().execute(
            "SELECT query, count, last_searched FROM queries "
            "WHERE query >= ? AND query < ? ORDER BY count DESC LIMIT ?",
            (prefix, prefix + _HI, limit),
        )
        return cur.fetchall()  # list of (query, count, last_searched)

    def bulk_increment(self, deltas, now):
        """Apply many (query -> +count) in ONE transaction. Insert if new, else add.

        Returns rows written. This is the only write path; app.batch calls it.
        """
        if not deltas:
            return 0
        rows = [(q, d, now) for q, d in deltas.items()]
        with self._wlock:
            conn = self._conn()
            conn.executemany(
                "INSERT INTO queries(query, count, last_searched) VALUES(?,?,?) "
                "ON CONFLICT(query) DO UPDATE SET "
                "  count = count + excluded.count, last_searched = excluded.last_searched",
                rows,
            )
            conn.commit()
        self.write_batches += 1
        self.write_rows += len(rows)
        return len(rows)

    def set_many(self, rows):
        """Initial bulk load: (query, count) pairs, replacing any existing. Used by load_data."""
        with self._wlock:
            conn = self._conn()
            conn.executemany(
                "INSERT OR REPLACE INTO queries(query, count, last_searched) VALUES(?,?,0)", rows
            )
            conn.commit()
        return len(rows)

    def get_count(self, query):
        row = self._conn().execute(
            "SELECT count FROM queries WHERE query = ?", (query.strip().lower(),)
        ).fetchone()
        return row[0] if row else 0

    def row_count(self):
        return self._conn().execute("SELECT COUNT(*) FROM queries").fetchone()[0]

    def metrics(self):
        return {"reads": self.reads, "write_batches": self.write_batches, "write_rows": self.write_rows}


def _selfcheck():
    import tempfile, time
    db = os.path.join(tempfile.mkdtemp(), "t.db")
    s = Store(db)
    s.bulk_increment({"iphone": 100, "iphone 15": 80, "ipad": 50, "java": 40}, time.time())
    top = s.top_for_prefix("ip", limit=10)
    assert [q for q, _, _ in top] == ["iphone", "iphone 15", "ipad"], top   # prefix + sorted desc
    assert s.top_for_prefix("IP")[0][0] == "iphone"                          # case-insensitive
    assert s.top_for_prefix("") == [] and s.top_for_prefix("zzz") == []      # empty / no-match
    s.bulk_increment({"iphone": 5}, time.time())                            # existing -> increment
    assert s.get_count("iphone") == 105
    assert s.write_batches == 2 and s.row_count() == 4
    print("store.py selfcheck OK")


if __name__ == "__main__":
    _selfcheck()
