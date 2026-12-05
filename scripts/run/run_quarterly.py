"""
Quarterly run: add the latest quarter to the history and write new reports.

One command covers share prices and sentiment for every company.  Run it once
a quarter, after results season (results are due 45 days after a quarter ends,
60 days after Q4).  It works out the latest fiscal quarter that has ended and,
for the 8 quarters ending there:

- scores the documents filed under data/reports/<SYMBOL>/ (by run_download.py
  or the drop folder) for any quarter whose analysis is missing or older than
  its files;
- reads revenue, profit and the other key figures from the NSE XBRL files in
  data/quarterly/xbrl/<SYMBOL>/ (run_download.py --xbrl), with Gemini's reading
  of the filing kept as a cross-check;
- keeps every share-price quarter already on file and builds only the missing
  ones (share price vs NIFTY 50 and sector peers, with an evidence-based
  explanation), plus any quarter just analysed, since its tone and results are
  part of the evidence;
- loads everything into the knowledge base and writes one PDF per company into
  data/output/reports/<FY yyyy Q n>/ (copy in .../latest/), and a sentiment PDF
  for each company-quarter it analysed.

A run is incremental: running it twice adds nothing the second time.

    python scripts/run/run_quarterly.py                         # latest ended quarter
    python scripts/run/run_quarterly.py --quarter FY2027Q2      # a specific quarter
    python scripts/run/run_quarterly.py --company TCS --company ITC
    python scripts/run/run_quarterly.py --refresh-latest        # rebuild the latest quarter
                                                                # (e.g. once its results are out)
    python scripts/run/run_quarterly.py --status                # price / documents / sentiment per quarter
    python scripts/run/run_quarterly.py --no-reports            # update data only
    python scripts/run/run_quarterly.py --no-sentiment          # share prices only
    python scripts/run/run_quarterly.py --fast                  # word-list tone instead of FinBERT
    python scripts/run/run_quarterly.py --refresh-sentiment     # re-score every quarter with documents

For one company's documents outside this cycle, run_company_sentiment.py and its
drop folder still work.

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
from src.quarterly.sentiment_step import document_index, state

_SENT_MARK = {"current": "S", "new": "s", "changed": "~", "retry": "!", "none": "·"}


def _status(companies, target) -> None:
    periods = window(target)
    index = document_index(companies, periods)
    print(f"\nOn file for the window ending {target.label} ({target.key}):\n")
    print(f"  {'':<11} " + " ".join(f"{p.key[2:]:<7}" for p in periods))
    for c in companies:
        have = set(store.periods_on_file(c))
        cells = []
        for p in periods:
            docs = index.get((c, p), {})
            n = sum(len(v) for v in docs.values())
            st = state((store.load_record(c, p) or {}).get("quarterly"), docs)
            cells.append(("P" if p.key in have else "·") + (str(n) if n else "·") + _SENT_MARK[st])
        print(f"  {c:<11} " + " ".join(f"{x:<7}" for x in cells))
    print("\n  1st  P  share price on file")
    print("  2nd  n  documents filed")
    print("  3rd  S  sentiment up to date   s  documents not yet analysed   ~  documents changed since analysis")
    print("       !  a Gemini call failed last time (retried on the next run)")
    print("       ·  missing (a run builds what it can)")


def _sentiment_reports(analysed) -> None:
    sys.path.insert(0, str(config.ROOT_DIR / "reports"))
    from generate_sentiment_pdf import build_sentiment_pdf  # noqa: E402
    print("\nSentiment reports:")
    for sym, keys in analysed.items():
        for k in keys:
            try:
                out = build_sentiment_pdf(sym, parse_period_key(k))
                print(f"  {sym:<11} {k} -> {out}")
            except Exception as exc:  # noqa: BLE001
                print(f"  {sym:<11} {k} ERROR: {exc}")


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
    ap.add_argument("--status", action="store_true", help="show price / documents / sentiment per quarter and exit")
    ap.add_argument("--no-sentiment", action="store_true", help="skip the sentiment step (share prices only)")
    ap.add_argument("--refresh-sentiment", action="store_true",
                    help="re-score every quarter with documents, even if its analysis is up to date")
    ap.add_argument("--fast", action="store_true", help="word-list tone instead of FinBERT (quicker, less accurate)")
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
                        refresh_latest=args.refresh_latest, fetch=not args.no_fetch, use_llm=not args.no_llm,
                        sentiment=not args.no_sentiment, refresh_sentiment=args.refresh_sentiment,
                        use_finbert=not args.fast)
    print(f"\nShare price: {res.n_added} company-quarter(s) added or rebuilt; "
          f"{sum(len(v) for v in res.kept.values())} already on file and kept.")
    if res.sentiment:
        s = res.sentiment
        print(f"Sentiment: {s.n_analysed} company-quarter(s) analysed; "
              f"{sum(len(v) for v in s.current.values())} already up to date; "
              f"{sum(len(v) for v in s.no_documents.values())} with no documents filed.")
        n_fig = sum(len(v) for v in s.figures_updated.values())
        print(f"Key figures: XBRL for {sum(len(v) for v in s.xbrl.values())} company-quarter(s)"
              + (f"; figures updated for {n_fig} already analysed" if n_fig else "") + ".")
        n_sig = sum(len(v) for v in res.flags_updated.values())
        print(f"Signals: flags or peer rank changed for {n_sig} company-quarter(s).")
    if not args.no_reports:
        if res.sentiment:
            # A sentiment PDF for every quarter whose analysis, figures or signals changed
            changed = (res.sentiment.analysed, res.sentiment.figures_updated, res.flags_updated)
            todo = {c: sorted(set().union(*(set(d.get(c, [])) for d in changed)))
                    for c in set().union(*changed)}
            if todo:
                _sentiment_reports(todo)
        out = _reports(companies, target)
        print(f"\nReports in {out} (and {config.REPORTS_OUT_DIR / 'latest'})")


if __name__ == "__main__":
    main()
