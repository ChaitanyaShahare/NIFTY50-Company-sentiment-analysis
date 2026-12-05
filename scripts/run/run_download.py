"""
Download filings listed in config/filings_manifest.csv.

Only URLs already in the manifest are fetched (no crawling of exchange sites).
Files land in data/reports/<SYMBOL>/ as FY<yyyy>_<doc_type>.pdf (annual) or
FY<yyyy>Q<n>_<doc_type>.pdf (quarterly, Q1 = Apr–Jun); files that already
exist are skipped.  You can also place PDFs there by hand instead.

    python scripts/run/run_download.py --list                  # show what would be downloaded
    python scripts/run/run_download.py --list --sizes          # ... with sizes (HTTP HEAD)
    python scripts/run/run_download.py --pilot                 # the 10 pilot companies
    python scripts/run/run_download.py --company TCS --fy 2025 # one filing
    python scripts/run/run_download.py --list --quarterly      # quarterly documents only
    python scripts/run/run_download.py --list --coverage       # also rows recorded as not held
    python scripts/run/run_download.py --xbrl --pilot          # NSE XBRL results files only
                                                               # (saved to data/quarterly/xbrl/<SYMBOL>/)
"""
import argparse

import _bootstrap

_bootstrap.setup()

from src import config
from src.ingestion.discovery import DATA_DOC_TYPES, DOC_TYPES, QUARTERLY_DOC_TYPES
from src.ingestion.fetcher import USER_AGENT, download_all, read_manifest

PILOT = ["RELIANCE", "TCS", "HDFCBANK", "BAJFINANCE", "SBILIFE",
         "ITC", "LT", "SUNPHARMA", "BHARTIARTL", "TATASTEEL"]


def _size(url: str) -> str:
    import requests
    try:
        r = requests.head(url, headers={"User-Agent": USER_AGENT}, allow_redirects=True, timeout=30)
        if r.status_code >= 400:
            return f"size unknown (HEAD returned HTTP {r.status_code}; the download itself may still work)"
        ctype = r.headers.get("Content-Type", "").lower()
        if not any(t in ctype for t in ("pdf", "xml", "octet-stream")):
            return f"unexpected type? ({r.headers.get('Content-Type', 'no content type')})"
        n = int(r.headers.get("Content-Length", 0))
        return (f"{n / 1e6:.1f} MB" if n >= 100_000 else f"{n / 1e3:.0f} KB") if n else "size unknown"
    except Exception as exc:  # noqa: BLE001
        return f"HEAD failed: {exc.__class__.__name__}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--company", action="append", help="NSE symbol or name (repeatable)")
    ap.add_argument("--pilot", action="store_true", help="the 10 pilot companies")
    ap.add_argument("--fy", type=int, action="append", help="fiscal END year, e.g. 2025 (repeatable)")
    ap.add_argument("--doc-type", action="append", choices=list(DOC_TYPES))
    ap.add_argument("--quarter", type=int, action="append", choices=[1, 2, 3, 4],
                    help="fiscal quarter, Q1 = Apr–Jun (repeatable)")
    ap.add_argument("--quarterly", action="store_true", help="quarterly documents only")
    ap.add_argument("--xbrl", action="store_true", help="NSE XBRL results files only")
    ap.add_argument("--annual", action="store_true", help="annual documents only")
    ap.add_argument("--coverage", action="store_true", help="with --list: include rows marked not_held/not_found")
    ap.add_argument("--list", action="store_true", help="list matching rows and exit")
    ap.add_argument("--sizes", action="store_true", help="with --list: query file sizes")
    ap.add_argument("--force", action="store_true", help="re-download existing files")
    args = ap.parse_args(argv)

    symbols = set(PILOT) if args.pilot else set()
    for c in args.company or []:
        co = config.resolve_company(c)
        if not co:
            ap.error(f"unknown company {c!r}")
        symbols.add(co.symbol)
    rows = [r for r in read_manifest(include_missing=args.list and args.coverage)
            if (not symbols or r.symbol in symbols)
            and (not args.fy or r.fy_end in args.fy)
            and (not args.quarter or r.quarter in args.quarter)
            and (not args.doc_type or r.doc_type in args.doc_type)
            and (not args.quarterly or r.doc_type in QUARTERLY_DOC_TYPES)
            and (not args.xbrl or r.doc_type in DATA_DOC_TYPES)
            and (not args.annual or r.doc_type not in QUARTERLY_DOC_TYPES + DATA_DOC_TYPES)]

    if args.list:
        for r in rows:
            if not r.url:
                print(f"  [{r.status:^8}] {r.symbol:<11} {r.period.key:<9} {r.doc_type:<22} {r.notes}")
                continue
            have = "have" if r.target(config.REPORTS_DIR).exists() else "    "
            size = f"  {_size(r.url)}" if args.sizes else ""
            label = r.doc_type + (f" ({r.basis})" if r.is_xbrl else "")
            print(f"  [{have}] {r.symbol:<11} {r.period.key:<9} {label:<22} {r.url}{size}")
        print(f"\n{len(rows)} manifest row(s)")
        return

    if not rows:
        print("No manifest rows match. Add URLs to config/filings_manifest.csv or drop PDFs into "
              f"{config.REPORTS_DIR}/<SYMBOL>/FY<yyyy>_annual_report.pdf "
              "or FY<yyyy>Q<n>_<doc_type>.pdf")
        return
    res = download_all(rows, force=args.force)
    dest = config.QUARTERLY_XBRL_DIR if args.xbrl else config.REPORTS_DIR
    print(f"\n{len(res['ok'])} ok, {len(res['failed'])} failed -> {dest}")


if __name__ == "__main__":
    main()
