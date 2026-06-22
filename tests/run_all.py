"""Run every module self-check. No framework — each module ships one assert-based check.

    python3 tests/run_all.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import batch, cache, store, suggest, trending  # noqa: E402

CHECKS = [store, cache, trending, suggest, batch]

if __name__ == "__main__":
    for mod in CHECKS:
        mod._selfcheck()
    print(f"\nAll {len(CHECKS)} module self-checks passed.")
