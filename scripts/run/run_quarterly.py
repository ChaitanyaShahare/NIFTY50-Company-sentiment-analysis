"""
Quarterly run: add the latest quarter to the history and write new reports.

Run it once a quarter, after results season (results are due 45 days after
a quarter ends, 60 days after Q4).  It works out the latest fiscal quarter
that has ended, keeps every company-quarter already on file, builds only the
missing ones (share price vs NIFTY 50 and sector peers, with an evidence-based
explanation), loads them into the knowledge base, and writes one PDF per
company into data/output/reports/<FY yyyy Q n>/, plus a copy in .../latest/.

    python scripts/run/run_quarterly.py                         # latest ended quarter
    python scripts/run/run_quarterly.py --quarter FY2027Q2      # a specific quarter
    python scripts/run/run_quarterly.py --company TCS --company ITC
    python scripts/run/run_quarterly.py --refresh-latest        # rebuild the latest quarter
                                                                # (e.g. once its results are out)
    python scripts/run/run_quarterly.py --status                # what is on file; no changes
    python scripts/run/run_quarterly.py --no-reports            # update data only

Prices: your own exports in data/prices/<SYMBOL>.csv win; otherwise Yahoo
Finance (needs `pip install yfinance`).  Explanations use Gemini when
GEMINI_API_KEY is set (FINSENT_USE_LLM=0 for rule-based text only).
"""
import argparse
import shutil
import sys
from pathlib import Path

import _bootstrap  # noqa: F401

from src import config
from src.common.fiscal import parse_period, parse_period_key
from src.quarterly import store
from src.quarterly.runner import default_companies, latest_ended_quarter, run_quarterly, window


def _status(companies, target) -> None:
    periods = window(target)
    print(f"\nOn file for the window ending {target.label} ({target.key}):\n")
    print(f"  {'':<11} " + " ".join(p.key[2:] for p in periods))
    for c in companies:
        have = set(store.periods_on_file(c))
        print(f"  {c:<11} " + " ".join(f"{'  ✓   ' if p.key in have else '  ·   '}" for p in periods))
    print("\n  ✓ on file   · missing (would be built by a run)")


def _reports(companies, target) -> Path:
    sys.path.insert(0, str(config.ROOT_DIR / "reports"))
    import generate_pdf_report as gpr  # noqa: E402
    import report_data as rd  # noqa: E402

    out_dir = config.REPORTS_OUT_DIR / target.key
    latest = config.REPORTS_OUT_DIR / "latest"
    latest.mkdir(parents=True, exist_ok=True)
    fin_all = rd.load_financials()
    triggers, nlp_all, trend_all, seg_all = rd.load_triggers(), rd.load_nlp(), rd.load_trend_flags(), rd.load_segments()
    print(f"\nReports for {target.label}:")
    for sym in companies:
        out = out_dir / f"{sym}_report_{target.key}.pdf"
        try:
            gpr.build_company_pdf(sym, fin_all, triggers, out, nlp_all=nlp_all, trend_all=trend_all,
                                  seg_all=seg_all, as_of=target)
            shutil.copy2(out, latest / f"{sym}_report.pdf")
            print(f"  {sym:<11} {out.stat().st_size // 1024} KB -> {out}")
        except Exception as exc:  # noqa: BLE001
            print(f"  {sym:<11} ERROR: {exc}")
    return out_dir


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--quarter", help="target quarter, e.g. FY2027Q2 or 'Q2 FY27' (default: latest ended)")
    ap.add_argument("--company", action="append", help="NSE symbol or name (repeatable); default: "
                                                       "companies with annual records")
    ap.add_argument("--all", action="store_true", help="all 50 NIFTY constituents")
    ap.add_argument("--refresh", action="store_true", help="rebuild every quarter in the window")
    ap.add_argument("--refresh-latest", action="store_true", help="rebuild the target quarter only")
    ap.add_argument("--no-fetch", action="store_true", help="use cached / exported prices only")
    ap.add_argument("--no-llm", action="store_true", help="rule-based explanations only")
    ap.add_argument("--no-reports", action="store_true", help="update the data, skip the PDFs")
    ap.add_argument("--status", action="store_true", help="show which quarters are on file and exit")
    args = ap.parse_args(argv)

    if args.quarter:
        try:
            target = parse_period_key(args.quarter.upper().replace(" ", ""))
        except ValueError:
            target = parse_period(args.quarter)
        if not target or not target.is_quarter:
            ap.error(f"not a quarter: {args.quarter!r} (use e.g. FY2027Q2 or 'Q2 FY27')")
    else:
        target = latest_ended_quarter()

    if args.all:
        companies = config.all_symbols()
    elif args.company:
        companies = []
        for q in args.company:
            c = config.resolve_company(q)
            if not c:
                ap.error(f"unknown company {q!r}")
            companies.append(c.symbol)
    else:
        companies = default_companies()

    if args.status:
        _status(companies, target)
        return

    res = run_quarterly(target=target, companies=companies, refresh=args.refresh,
                        refresh_latest=args.refresh_latest, fetch=not args.no_fetch, use_llm=not args.no_llm)
    print(f"\n{res.n_added} company-quarter(s) added; "
          f"{sum(len(v) for v in res.kept.values())} already on file and kept.")
    if not args.no_reports:
        out = _reports(companies, target)
        print(f"\nReports in {out} (and {config.REPORTS_OUT_DIR / 'latest'})")


if __name__ == "__main__":
    main()
