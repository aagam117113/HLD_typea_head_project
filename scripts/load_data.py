"""Build the dataset and load it into SQLite.

Default: generate a deterministic, ~108k-query synthetic dataset with Zipf-distributed
counts (no network needed). Realistic shapes like "best samsung phone" / "python interview
questions" so the typeahead demo reads naturally.

Real data instead: pass --input file.tsv where each line is "query<TAB>count".
Raw query log (one query per line, no counts)? It aggregates duplicates into counts.

Usage:
    python3 scripts/load_data.py                 # synthetic -> data/typeahead.db
    python3 scripts/load_data.py --input log.tsv # ingest a real file
    python3 scripts/load_data.py --db other.db
"""
import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.store import Store

ADJ = ["best", "cheap", "top", "new", "latest", "used", "refurbished", "wireless",
       "bluetooth", "gaming", "portable", "premium", "budget", "mini", "pro", "max",
       "ultra", "smart", "fast", "lightweight", "waterproof", "foldable", "original",
       "branded", "discount", "offer", "sale", "online", "cheapest", "compact",
       "heavy duty", "slim", "rugged", "classic", "modern", "stylish", "durable",
       "affordable", "luxury", "everyday"]

BRAND = ["apple", "samsung", "sony", "nike", "adidas", "dell", "hp", "lenovo", "asus",
         "lg", "bosch", "philips", "canon", "nikon", "microsoft", "google", "amazon",
         "xiaomi", "oneplus", "realme", "oppo", "vivo", "motorola", "nokia", "intel",
         "amd", "nvidia", "logitech", "jbl", "boat", "noise", "puma", "reebok", "levis",
         "zara", "ikea", "havells", "titan", "fastrack", "prestige"]

NOUN = ["phone", "laptop", "charger", "headphones", "earbuds", "smartwatch", "tablet",
        "camera", "monitor", "keyboard", "mouse", "speaker", "tv", "fridge",
        "washing machine", "microwave", "fan", "cooler", "ac", "heater", "shoes",
        "jeans", "tshirt", "jacket", "backpack", "watch", "sunglasses", "wallet",
        "perfume", "trimmer", "shaver", "hairdryer", "toaster", "kettle", "blender",
        "cookware", "mattress", "pillow", "sofa", "chair", "desk", "lamp", "bottle",
        "router", "ssd", "ram", "processor", "power bank", "cable", "adapter", "case",
        "tripod", "drone", "printer", "guitar", "bicycle", "helmet", "tent", "umbrella",
        "notebook"]

TOPIC = ["python", "java", "javascript", "react", "nodejs", "docker", "kubernetes",
         "sql", "mongodb", "linux", "git", "html", "css", "machine learning",
         "data science", "algorithms", "system design", "android", "flutter", "golang",
         "rust", "spring boot", "django", "fastapi", "aws", "azure", "networking",
         "cybersecurity", "blockchain", "excel"]

LEARN = ["tutorial", "course", "interview questions", "roadmap", "project", "cheatsheet",
         "notes", "examples"]


def generate():
    """Deterministic dataset -> dict query->count, Zipf by popularity rank."""
    seen = []
    add = seen.append
    for a in ADJ:
        for b in BRAND:
            for n in NOUN:
                add(f"{a} {b} {n}")
    for a in ADJ:
        for t in TOPIC:
            for l in LEARN:
                add(f"{a} {t} {l}")
    for b in BRAND:
        for n in NOUN:
            add(f"{b} {n}")
    for t in TOPIC:
        for l in LEARN:
            add(f"{t} {l}")
    for w in BRAND + NOUN + TOPIC:
        add(w)

    queries = list(dict.fromkeys(seen))  # de-dup, keep order

    # Popularity heuristic: head words (listed earlier) + shorter queries = more popular.
    order = NOUN + BRAND + TOPIC + ADJ + LEARN
    rank_of = {w: i for i, w in enumerate(order)}
    big = len(order) + 5

    def pop_key(q):
        words = q.split()
        return sum(rank_of.get(w, big) for w in words) + 7 * len(words)

    queries.sort(key=pop_key)  # most popular first

    BASE, S = 2_000_000, 1.05
    counts = {}
    for rank, q in enumerate(queries, start=1):
        counts[q] = max(1, round(BASE / (rank ** S)))
    return counts


def ingest_tsv(path):
    """Parse a real file: 'query\\tcount' lines, or raw 'query' lines (aggregated)."""
    counts = Counter()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            if "\t" in line:
                q, _, c = line.partition("\t")
                try:
                    counts[q.strip().lower()] += int(c.strip())
                except ValueError:
                    counts[q.strip().lower()] += 1
            else:
                counts[line.strip().lower()] += 1   # raw log: aggregate duplicates
    return dict(counts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", help="TSV 'query<TAB>count' (or raw query log). Default: synthetic.")
    ap.add_argument("--db", default=Store().path, help="SQLite path")
    args = ap.parse_args()

    counts = ingest_tsv(args.input) if args.input else generate()
    store = Store(args.db)
    store.set_many(list(counts.items()))
    n = store.row_count()
    sample = store.top_for_prefix("best samsung")[:3] if not args.input else store.top_for_prefix("a")[:3]
    print(f"Loaded {n:,} queries into {store.path}")
    print(f"  sample top for 'best samsung': {[(q, c) for q, c, _ in sample]}")
    if n < 100_000 and not args.input:
        print("WARNING: under 100k rows", file=sys.stderr)


if __name__ == "__main__":
    main()
