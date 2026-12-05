"""
Check config/nifty50.csv against the official NIFTY 50 constituent list.

    python scripts/run/verify_universe.py                       # fetch the NSE Indices CSV
    python scripts/run/verify_universe.py --file ind_nifty50list.csv   # use a saved copy

The official list is published at
https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv
(columns: Company Name, Industry, Symbol, Series, ISIN Code).  The site
sometimes refuses scripted requests; if so, download the CSV in a browser
and pass it with --file.  Exit code 1 when the lists differ.
"""
import argparse
import csv
import io
import sys
from pathlib import Path

import _bootstrap

_bootstrap.setup()

from src import config

NSE_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv"


def _official(path=None):
    if path:
        text = Path(path).read_text(encoding="utf-8-sig")
    else:
        import requests
        r = requests.get(NSE_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/csv"})
        r.raise_for_status()
        text = r.content.decode("utf-8-sig")
    return {row["Symbol"].strip(): row for row in csv.DictReader(io.StringIO(text))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", help="local copy of ind_nifty50list.csv")
    args = ap.parse_args(argv)
    try:
        official = _official(args.file)
    except Exception as exc:  # noqa: BLE001
        print(f"Could not load the official list ({exc}). Download {NSE_URL} in a browser and pass --file.")
        return 2
    ours = config.load_universe(include_extra=False)      # companies_extra.csv is not the index
    missing = sorted(set(official) - set(ours))
    extra = sorted(set(ours) - set(official))
    isin_diff = [(s, ours[s].isin, official[s].get("ISIN Code", "").strip())
                 for s in sorted(set(ours) & set(official))
                 if ours[s].isin and ours[s].isin != official[s].get("ISIN Code", "").strip()]
    print(f"Official: {len(official)}  Configured: {len(ours)}")
    for s in missing:
        print(f"  + in index, not configured: {s} ({official[s].get('Company Name', '')})")
    for s in extra:
        print(f"  - configured, not in index: {s}")
    for s, a, b in isin_diff:
        print(f"  ! ISIN differs for {s}: config {a} vs NSE {b}")
    if not (missing or extra or isin_diff):
        print("config/nifty50.csv matches the official constituent list.")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
