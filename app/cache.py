"""Distributed suggestion cache = N logical nodes on a consistent-hash ring.

Each prefix key is owned by exactly one node, chosen by hashing the key onto a ring
of virtual nodes. "Distributed" is logical here (in-process dicts), but the routing
math is identical to a multi-machine Redis cluster — swap CacheNode for a network
client and nothing else changes.

Consistent hashing (vs. plain `hash(key) % N`) means adding/removing a node only
remaps ~K/N keys instead of nearly all of them — see _selfcheck.
"""
import bisect
import hashlib
import time

VNODES = 150          # virtual nodes per physical node -> even key spread
DEFAULT_TTL = 30.0    # seconds; backstop so stale suggestions can't live forever


def _hash(s):
    return int(hashlib.md5(s.encode()).hexdigest(), 16)


class CacheNode:
    """One logical cache: prefix -> (value, expiry)."""
    def __init__(self, name):
        self.name = name
        self._d = {}

    def get(self, key, now):
        item = self._d.get(key)
        if item is None:
            return None
        value, expiry = item
        if expiry < now:
            del self._d[key]          # lazy expiry
            return None
        return value

    def set(self, key, value, ttl, now):
        self._d[key] = (value, now + ttl)

    def invalidate(self, key):
        self._d.pop(key, None)

    def size(self):
        return len(self._d)


class ConsistentHashCache:
    def __init__(self, num_nodes=4, vnodes=VNODES, default_ttl=DEFAULT_TTL):
        self.default_ttl = default_ttl
        self.vnodes = vnodes
        self.nodes = {}               # name -> CacheNode
        self._ring = []               # sorted (point, node_name)
        self.hits = 0
        self.misses = 0
        for i in range(num_nodes):
            self.add_node(f"node-{i}")

    def add_node(self, name):
        self.nodes[name] = CacheNode(name)
        for v in range(self.vnodes):
            bisect.insort(self._ring, (_hash(f"{name}#{v}"), name))

    def remove_node(self, name):
        self.nodes.pop(name, None)
        self._ring = [(p, n) for p, n in self._ring if n != name]

    def node_for(self, key):
        """Walk clockwise from the key's hash to the first virtual node."""
        h = _hash(key)
        i = bisect.bisect_right(self._ring, (h,))
        if i == len(self._ring):
            i = 0                     # wrap around the ring
        return self.nodes[self._ring[i][1]]

    def get(self, key, now=None):
        now = time.time() if now is None else now
        val = self.node_for(key).get(key, now)
        if val is None:
            self.misses += 1
        else:
            self.hits += 1
        return val

    def set(self, key, value, ttl=None, now=None):
        now = time.time() if now is None else now
        self.node_for(key).set(key, value, self.default_ttl if ttl is None else ttl, now)

    def invalidate(self, key):
        self.node_for(key).invalidate(key)

    def debug(self, key, now=None):
        """For GET /cache/debug — which node owns the prefix, hit or miss right now."""
        now = time.time() if now is None else now
        node = self.node_for(key)
        present = node.get(key, now) is not None
        return {
            "prefix": key,
            "node": node.name,
            "result": "hit" if present else "miss",
            "node_keys": node.size(),
        }

    def stats(self):
        total = self.hits + self.misses
        return {
            "nodes": len(self.nodes),
            "vnodes_per_node": self.vnodes,
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total, 4) if total else 0.0,
            "keys_per_node": {n.name: n.size() for n in self.nodes.values()},
        }


def _selfcheck():
    c = ConsistentHashCache(num_nodes=4)
    # routing is deterministic & TTL works
    c.set("iphone", [("iphone", 100)], ttl=10, now=1000.0)
    assert c.get("iphone", now=1005.0) == [("iphone", 100)]      # hit before expiry
    assert c.get("iphone", now=1011.0) is None                  # expired -> miss
    assert c.debug("iphone", now=1011.0)["result"] == "miss"

    # even-ish spread across nodes
    keys = [f"key{i}" for i in range(4000)]
    owner = {k: c.node_for(k).name for k in keys}
    from collections import Counter
    spread = Counter(owner.values())
    assert min(spread.values()) > len(keys) / len(c.nodes) * 0.5, spread   # no node starved

    # consistent hashing: adding a node remaps a minority of keys
    c.add_node("node-4")
    moved = sum(1 for k in keys if c.node_for(k).name != owner[k])
    assert moved < len(keys) * 0.5, moved                       # far fewer than a rehash (~100%)
    print(f"cache.py selfcheck OK  (spread={dict(spread)}, moved_on_add={moved}/{len(keys)})")


if __name__ == "__main__":
    _selfcheck()
