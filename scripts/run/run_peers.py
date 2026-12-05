"""
Discover industry peers & direct competition and fetch their online financial, price & news data.

    python scripts/run/run_peers.py --company HDFCBANK
    python scripts/run/run_peers.py --company HDFCBANK --refresh
    python scripts/run/run_peers.py --company HDFCBANK --no-llm --max-peers 4
"""
import argparse
import sqlite3

import _bootstrap

_bootstrap.setup()

from src import config
from src.market import peers


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--company", action="append", required=True, help="NSE symbol or company name (repeatable)")
    ap.add_argument("--max-peers", type=int, default=5, help="Max peers & competitors per company (default 5)")
    ap.add_argument("--latest-fy", type=int, default=2026, help="Latest fiscal end year (default 2026)")
    ap.add_argument("--refresh", action="store_true", help="Re-fetch even if data/peers cache already exists")
    ap.add_argument("--offline", action="store_true", help="Use local config/price caches only (no online search)")
    ap.add_argument("--no-llm", action="store_true", help="Skip Gemini Google Search (Yahoo Finance + RSS only)")
    args = ap.parse_args(argv)

    for q in args.company:
        c = config.resolve_company(q)
        if not c:
            ap.error(f"Unknown company {q!r}")
        peers.sync_peer_data(
            c.symbol,
            max_peers=args.max_peers,
            latest_fy=args.latest_fy,
            refresh=args.refresh,
            use_online=not args.offline,
            use_llm=not args.no_llm,
            verbose=True,
        )

    if config.DB_PATH.exists():
        with sqlite3.connect(config.DB_PATH) as conn:
            n = peers.load_into_db(conn)
        print(f"Loaded {n} peer & competitor row(s) into {config.DB_PATH}")


if __name__ == "__main__":
    main()
