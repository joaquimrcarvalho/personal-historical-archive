#!/usr/bin/env python3
"""Time the archive's search, with and without the vector cache.

Measures the thing the cache exists for: a semantic/hybrid query used to read
every vector out of the row store and score it in Python (129 s warm / 201 s
under load on a 530k-chunk archive); with the memory-mapped cache it is one
BLAS matmul. This script prints both, per query, and the ranking they produce,
so a speed-up that changed the answers is visible rather than assumed.

    python3 scripts/bench_search.py --queries "Clavius" "estrangeiros Coimbra" \
        --repeat 3 --mode hybrid

    --build        (re)build the caches first and time the build
    --no-cache     use the database path (the old behaviour) for comparison
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from personal_historical_archive import db, vectorcache  # noqa: E402
from personal_historical_archive.config import Config  # noqa: E402
from personal_historical_archive.model_client import ModelClient  # noqa: E402
from personal_historical_archive.search import search  # noqa: E402

DEFAULT_QUERIES = [
    "Clavius",
    "estrangeiros Coimbra",
    "não provavam bem na Província portuguesa os estrangeiros",
]


def _fmt(seconds: float) -> str:
    return f"{seconds:6.2f}s" if seconds >= 1 else f"{seconds * 1000:6.0f}ms"


def _top(result, n=5):
    out = []
    for hit in result.get("results", [])[:n]:
        if hit.get("kind") == "note":
            out.append("note:" + str(hit.get("note")))
        elif hit.get("kind") == "record":
            out.append(f"rec{hit.get('record_id')}")
        else:
            out.append(f"c{hit.get('chunk_id')}")
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, default=None,
                        help="archive root (default: $PHA_ARCHIVE_DIR or the project)")
    parser.add_argument("--queries", nargs="*", default=DEFAULT_QUERIES)
    parser.add_argument("--mode", default="hybrid",
                        choices=["hybrid", "keyword", "semantic"])
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--build", action="store_true",
                        help="rebuild the caches first, timed")
    parser.add_argument("--no-cache", action="store_true",
                        help="score straight from the database (the old path)")
    args = parser.parse_args(argv)

    cfg = Config.load(args.archive) if args.archive else Config.load()
    print(f"archive: {cfg.archive_dir}")
    print(f"db     : {cfg.db_path}")
    conn = db.connect(cfg.db_path, readonly=True)

    if args.build:
        for kind in ("pages", "records", "notes"):
            started = time.time()
            try:
                index = vectorcache.build(conn, kind, cfg.embed_model)
                print(f"build {kind:8s} {_fmt(time.time() - started)}"
                      f"  n={len(index.ids)}  dim={index.dim}")
            except vectorcache.CacheUnavailable as err:
                print(f"build {kind:8s} skipped: {err}")

    if args.no_cache:
        vectorcache.invalidate(conn)
        print("cache  : invalidated (database path)")

    client = ModelClient(cfg.embed_base_url, timeout_s=cfg.embed_timeout_s)
    timings: dict[str, list[float]] = {}
    try:
        for query in args.queries:
            print(f"\nquery: {query!r}  mode={args.mode}  limit={args.limit}")
            first = None
            for run in range(args.repeat):
                started = time.time()
                result = search(conn, client, cfg, query, mode=args.mode,
                                limit=args.limit, allow_embed=True)
                elapsed = time.time() - started
                timings.setdefault(query, []).append(elapsed)
                if run == 0:
                    first = result
                    print(f"  run {run + 1}: {_fmt(elapsed)}  top: {_top(result)}")
                    if result.get("note"):
                        print(f"  note: {result['note']}")
                else:
                    same = _top(result) == _top(first)
                    print(f"  run {run + 1}: {_fmt(elapsed)}"
                          f"  same ranking: {same}")
    finally:
        client.close()
        conn.close()

    print("\nsummary (median of the runs, first run included):")
    for query, values in timings.items():
        print(f"  {statistics.median(values):8.2f}s  {query!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
