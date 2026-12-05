"""
Quarterly sentiment for one company from documents you drop in a folder.

1. Create the drop folder once:

       python scripts/run/run_company_sentiment.py TCS --init

   which makes inbox/TCS/ with three subfolders:

       1_earnings_call/                    earnings-call transcript
       2_press_release_and_presentation/   results press release and/or investor presentation
       3_quarterly_results/                quarterly financial results filing

2. Drop the quarter's PDFs (or .txt) into them, then run:

       python scripts/run/run_company_sentiment.py TCS                  # latest ended quarter
       python scripts/run/run_company_sentiment.py TCS --quarter FY2027Q2

The run checks which quarter the documents cover, files them under
data/reports/TCS/ (FY2027Q2_earnings_call.pdf, ...), scores their sentiment,
adds the analysis to the company's quarterly history, updates the share-price
move for the quarter (which now uses the results and tone as evidence), and
writes data/output/reports/FY2027Q2/TCS_sentiment_FY2027Q2.pdf.  The dropped
files are then moved to inbox/TCS/_processed/FY2027Q2/, so the folder is
empty for next quarter.

Options:
    --check        list what is in the drop folder and which quarter it covers; change nothing
    --reanalyse    rerun on documents already filed for the quarter (nothing new in the inbox)
    --keep-inbox   leave the dropped files where they are
    --no-llm       skip Gemini (topics, summary, key figures)
    --no-prices    skip the share-price update
    --fast         word-list tone instead of FinBERT (much quicker, less accurate)
"""
import argparse
import sys

import _bootstrap  # noqa: F401

from src import config
from src.common.fiscal import parse_period, parse_period_key
from src.quarterly import intake as ib
from src.quarterly import sentiment, store
from src.quarterly.runner import latest_ended_quarter


def _parse_quarter(text):
    try:
        p = parse_period_key(text.upper().replace(" ", ""))
    except ValueError:
        p = parse_period(text)
    return p if p and p.is_quarter else None


def _show(found: ib.Intake) -> None:
    root = ib.inbox_dir(found.symbol)
    for f in found.files:
        q = f.detected.label if f.detected else "quarter not found in text"
        if f.skipped:
            q += "  (skipped: another quarter)"
        print(f"  {str(f.path.relative_to(root)):<60} {ib.DOC_LABEL.get(f.doc_type, '?? unknown type'):<28} "
              f"{f.pages:>3} pages  {q}" + (f"\n      ! {f.note}" if f.note else ""))
    for p in found.problems:
        print(f"  ! {p}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("company", help="NSE symbol or company name, e.g. TCS or 'Tata Consultancy'")
    ap.add_argument("--quarter", help="e.g. FY2027Q2 or 'Q2 FY27' (default: the quarter the documents cover, "
                                      "else the latest ended quarter)")
    ap.add_argument("--init", action="store_true", help="create the drop folder and exit")
    ap.add_argument("--check", action="store_true", help="show what is in the drop folder; change nothing")
    ap.add_argument("--reanalyse", action="store_true", help="use documents already filed for the quarter")
    ap.add_argument("--keep-inbox", action="store_true", help="do not move the dropped files afterwards")
    ap.add_argument("--no-llm", action="store_true", help="skip Gemini")
    ap.add_argument("--no-prices", action="store_true", help="skip the share-price update")
    ap.add_argument("--fast", action="store_true", help="word-list tone instead of FinBERT")
    args = ap.parse_args(argv)

    company = config.resolve_company(args.company)
    if not company:
        ap.error(f"{args.company!r} is not configured. Add a row for it to config/companies_extra.csv "
                 "(same columns as config/nifty50.csv); see the README, 'Extending to any listed Indian company'.")
    sym = company.symbol

    if args.init:
        d = ib.init_inbox(sym)
        print(f"Drop folder ready: {d}")
        for g in ib.GROUP_DIRS:
            print(f"  {d / g}")
        return 0

    target = _parse_quarter(args.quarter) if args.quarter else None
    if args.quarter and not target:
        ap.error(f"not a quarter: {args.quarter!r} (use e.g. FY2027Q2 or 'Q2 FY27')")

    found = ib.Intake(sym) if args.reanalyse else ib.collect(sym)
    print(f"\n{company.name} ({sym}): drop folder {ib.inbox_dir(sym)}")
    found.resolve()
    found_q = found.quarters()
    if target:
        periods = [target]
    elif found_q:
        periods = found_q
    else:
        periods = [latest_ended_quarter()]
    # Undated documents go with the latest quarter in the folder (or the target)
    for f in found.usable:
        if not f.detected:
            f.note = (f.note + "; " if f.note else "") + f"no quarter in the text; taken as {periods[-1].label}"
            f.detected = periods[-1]
    if target:
        skipped = found.select(target)
    else:
        skipped = []
    _show(found)
    if skipped:
        print(f"  ! Left in the drop folder (another quarter): {', '.join(f.path.name for f in skipped)}")
    print(f"\n  Quarter{'s' if len(periods) > 1 else ''}: " + ", ".join(f"{p.label} ({p.key})" for p in periods)
          + (" — processed oldest first, so each one is compared with the one before" if len(periods) > 1 else ""))
    if args.check:
        return 0

    status = 0
    for period in periods:
        part = found.subset(period, latest=period == periods[-1])
        status |= _process(sym, period, part, args)
    return status


def _process(sym, period, part, args) -> int:
    print(f"\n── {period.label} ──")
    if part.usable and not args.reanalyse:
        docs = ib.file_documents(part, period)
        print("  Filed: " + ", ".join(p.name for v in docs.values() for p in v))
        # Files from an earlier run for the same quarter count too
        for dt, paths in ib.filed_documents(sym, period).items():
            for p in paths:
                if p not in docs.get(dt, []):
                    docs.setdefault(dt, []).append(p)
    else:
        docs = ib.filed_documents(sym, period)
        if not docs:
            print(f"  Nothing to analyse: the drop folder is empty and no documents are filed for {period.key}.")
            print(f"  Put the quarter's files in {ib.inbox_dir(sym)} (create it with --init).")
            return 1
        print("  Using filed documents: " + ", ".join(p.name for v in docs.values() for p in v))

    print("  Scoring sentiment" + (" (word list)" if args.fast else " (FinBERT; the first run loads the model)")
          + " ...", flush=True)
    block = sentiment.analyse(sym, period, docs, ib.read_pages, use_llm=not args.no_llm,
                              use_finbert=not args.fast, previous=sentiment.previous_block(sym, period))
    # Key figures from the XBRL files when on file (same as the quarterly run), then the signals
    from src.quarterly import financials, flags
    from src.quarterly.runner import default_companies, window
    from src.quarterly.sentiment_step import _with_comparatives, apply_figures
    financials.build_all([sym], _with_comparatives([period]))
    apply_figures(sym, period, block)
    store.save_quarterly_block(sym, period, block)
    flags.update_flags(sorted(set(default_companies()) | {sym}), window(period))
    block = store.load_record(sym, period)["quarterly"]
    t = block["tone"]
    print(f"  Combined tone {t['net_tone'] if t['net_tone'] is not None else 'n/a'} "
          f"({t['coverage']} coverage)"
          + (f", {t['change_qoq']:+.2f} vs previous quarter" if t.get("change_qoq") is not None else "")
          + f"; topics: {len(block['topics'])}; key figures: "
          + ("XBRL" if (block.get("results") or {}).get("source") == "xbrl" else "yes" if block["results"] else "no")
          + f"; signals: {', '.join(f['label'] for f in block.get('flags') or []) or 'none'}")

    if not args.no_prices:
        from src.quarterly.runner import run_quarterly
        try:
            run_quarterly(target=period, companies=[sym], n_quarters=1, refresh_latest=True,
                          use_llm=not args.no_llm, verbose=False)
            print("  Share-price move for the quarter updated.")
        except Exception as exc:  # noqa: BLE001
            print(f"  ! Share-price update skipped: {exc}")
    else:
        import sqlite3
        from src.knowledge.db_builder import _ensure_db, _insert_companies
        config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        created = not config.DB_PATH.exists()
        with sqlite3.connect(config.DB_PATH) as conn:
            if created:
                _ensure_db(conn)
                _insert_companies(conn)
            store.load_into_db(conn)

    sys.path.insert(0, str(config.ROOT_DIR / "reports"))
    from generate_sentiment_pdf import build_sentiment_pdf  # noqa: E402
    out = build_sentiment_pdf(sym, period)
    print(f"  Report: {out}")

    if part.usable and not args.reanalyse and not args.keep_inbox:
        dest = ib.archive(part, period)
        print(f"  Dropped files moved to {dest}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
