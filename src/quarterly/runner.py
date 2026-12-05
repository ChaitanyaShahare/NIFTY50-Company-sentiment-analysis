"""
Quarterly incremental run.

    run_quarterly()                       # latest ended quarter, pilot/annual companies
    run_quarterly(target=Period(2027, 2), companies=["TCS"])

Steps:

1. **Target quarter**: the latest fiscal quarter that has ended (override with
   `target`).  The report window is the 8 quarters ending there.
2. **Sentiment** (when `sentiment=True`): documents filed under
   data/reports/<SYMBOL>/ for quarters in the window are scored unless the
   stored analysis already covers exactly those files (src/quarterly/sentiment_step.py).
   A quarter analysed this way also has its share-price explanation rebuilt,
   since the tone and results are part of its evidence.  Then the flags and
   peer ranks are recomputed for the window (src/quarterly/flags.py); a quarter
   whose flags changed has its explanation rebuilt too.
3. **What is on file**: every company-quarter already stored in
   data/quarterly/records/ is kept as it is.  Only missing quarters (and
   quarters stored before the quarter was complete) are built, unless
   `refresh=True`.
4. **Prices**: one Yahoo Finance download covers the missing range for the
   companies, their NIFTY 50 sector peers and the NIFTY 50 index; your own
   exports in data/prices/ take priority.
5. **Explanations**: evidence and rule-based classification for each new
   quarter, then one Gemini call per company for the wording (cached).
6. **Save and load**: new records are written, then every record is loaded
   into the knowledge base table `quarterly_price_moves`.
7. **Reports**: the caller (scripts/run/run_quarterly.py) writes one PDF per
   company into data/output/reports/<target>/ and refreshes .../latest/, plus
   a sentiment PDF for each company-quarter analysed in this run.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional

from .. import config
from ..common.fiscal import Period, parse_period_key, prev_quarter, quarter_dates, quarter_of, quarters_between
from ..market import moves as mv
from ..market import prices as px
from . import store

if TYPE_CHECKING:
    from .sentiment_step import SentimentResult

WINDOW = 8
RESULTS_DAYS = {1: 45, 2: 45, 3: 45, 4: 60}       # LODR Reg 33 deadlines after quarter end


def latest_ended_quarter(today: Optional[date] = None) -> Period:
    """The most recent fiscal quarter whose last day is before `today`."""
    today = today or date.today()
    return prev_quarter(quarter_of(today))


def results_deadline(p: Period) -> date:
    return quarter_dates(p.fy_end, p.quarter)[1] + timedelta(days=RESULTS_DAYS[p.quarter])


def window(target: Period, n: int = WINDOW) -> List[Period]:
    first = target
    for _ in range(n - 1):
        first = prev_quarter(first)
    return quarters_between(first, target)


def default_companies() -> List[str]:
    """Companies with annual records (the processed universe); falls back to the pilot list."""
    syms = sorted({p.stem.rsplit("_", 1)[0] for p in config.RECORDS_DIR.glob("*_*.json")})
    uni = config.load_universe()
    return [s for s in syms if s in uni] or ["RELIANCE", "TCS", "HDFCBANK", "BAJFINANCE", "SBILIFE",
                                              "ITC", "LT", "SUNPHARMA", "BHARTIARTL", "TATASTEEL"]


@dataclass
class RunResult:
    target: Period
    periods: List[Period]
    added: Dict[str, List[str]] = field(default_factory=dict)       # company -> periods added
    kept: Dict[str, List[str]] = field(default_factory=dict)        # company -> periods already on file
    price_status: Dict[str, str] = field(default_factory=dict)
    sentiment: Optional["SentimentResult"] = None                      # set when the sentiment step ran
    flags_updated: Dict[str, List[str]] = field(default_factory=dict)  # flags or peer rank changed
    notes: List[str] = field(default_factory=list)

    @property
    def n_added(self) -> int:
        return sum(len(v) for v in self.added.values())


def _returns(series: px.Series, periods: List[Period], today: date) -> Dict[str, px.QuarterPrice]:
    return {p.key: px.quarter_price(series, p, today=today) for p in periods}


def _daily_change(series: px.Series) -> Dict[str, float]:
    return {series[i][0].isoformat(): (series[i][1] / series[i - 1][1] - 1) * 100 for i in range(1, len(series))}


def _avg(vals: List[Optional[float]]) -> Optional[float]:
    v = [x for x in vals if x is not None]
    return round(sum(v) / len(v), 2) if v else None


def run_quarterly(target: Optional[Period] = None, companies: Optional[List[str]] = None,
                  n_quarters: int = WINDOW, refresh: bool = False, refresh_latest: bool = False,
                  fetch: bool = True,
                  use_llm: bool = True, today: Optional[date] = None,
                  db_path: Optional[Path] = None, verbose: bool = True,
                  sentiment: bool = False, refresh_sentiment: bool = False, use_finbert: bool = True,
                  reports_dir: Optional[Path] = None) -> RunResult:
    today = today or date.today()
    target = target or latest_ended_quarter(today)
    if quarter_dates(target.fy_end, target.quarter)[1] >= today:
        raise ValueError(f"{target.label} has not ended yet (it ends "
                         f"{quarter_dates(target.fy_end, target.quarter)[1]:%d %b %Y}).")
    periods = window(target, n_quarters)
    companies = companies or default_companies()
    res = RunResult(target=target, periods=periods)
    say = print if verbose else (lambda *a, **k: None)

    say(f"\nQuarterly run: {target.label} ({target.key}); window {periods[0].key} … {periods[-1].key}")
    if today < results_deadline(target):
        res.notes.append(f"Results for {target.label} are due by {results_deadline(target):%d %b %Y}; "
                         "rerun with --refresh-latest after that to add them to the explanations.")

    # 1. Sentiment for quarters with new or changed documents
    rebuild: Dict[str, set] = {}
    if sentiment:
        from .sentiment_step import run_sentiment
        res.sentiment = run_sentiment(companies, periods, refresh=refresh_sentiment, use_llm=use_llm,
                                      use_finbert=use_finbert, reports_dir=reports_dir, say=say)
        res.notes.extend(res.sentiment.notes)
        rebuild = {c: set(v) for c, v in res.sentiment.analysed.items()}
        for c, v in res.sentiment.figures_updated.items():    # the figures are part of the price evidence
            rebuild.setdefault(c, set()).update(v)
        # Flags and peer ranks, recomputed from the stored blocks (no model calls)
        from .flags import update_flags
        res.flags_updated = update_flags(companies, periods)
        n_f = sum(len(v) for v in res.flags_updated.values())
        if n_f:
            say(f"  Signals: flags or peer rank changed for {n_f} company-quarter(s).")
        for c, v in res.flags_updated.items():              # flags are cited in the price evidence
            rebuild.setdefault(c, set()).update(v)

    # 2. What is missing
    todo: Dict[str, List[Period]] = {}
    for c in companies:
        on_file = set(store.periods_on_file(c))
        redo = {p.key for p in periods} if refresh else ({target.key} if refresh_latest else set())
        redo |= rebuild.get(c, set())
        missing = [p for p in periods if p.key in redo or p.key not in on_file]
        res.kept[c] = [p.key for p in periods if p.key in on_file and p.key not in redo]
        if missing:
            todo[c] = missing
    if not todo:
        say("  Nothing to add: every company-quarter in the window is already on file.")
    else:
        say(f"  To build: {sum(len(v) for v in todo.values())} company-quarters for {len(todo)} companies "
            f"({sum(len(v) for v in res.kept.values())} already on file)")

        # 3. Peers & competition selection (industry peers + direct competitors) + prices
        uni = config.load_universe()
        from ..market import peers as pr_mod
        peers: Dict[str, List[str]] = {}
        for c in todo:
            p_cache = pr_mod.load_peer_cache(c)
            if fetch and not p_cache:
                try:
                    p_cache = pr_mod.sync_peer_data(
                        c, periods=periods, refresh=refresh, use_online=True, use_llm=use_llm, verbose=verbose,
                    )
                except Exception as exc:  # noqa: BLE001
                    res.notes.append(f"{c}: online peer sync failed ({exc})")
                    p_cache = None
            cached_syms = [p["symbol"] for p in (p_cache or {}).get("peers") or [] if p.get("symbol")]
            cfg_syms = [s for s in config.sector_peers(c) if s in uni]
            peers[c] = list(dict.fromkeys(cached_syms + cfg_syms))
        symbols = sorted(set(todo) | {s for v in peers.values() for s in v} | {px.INDEX})
        first = min(p for ps in todo.values() for p in ps)
        start = quarter_dates(*prev_quarter(first))[1] - timedelta(days=14)
        end = quarter_dates(target.fy_end, target.quarter)[1]
        if fetch:
            say(f"  Prices: {len(symbols)} series from {start} to {end} ...")
            res.price_status = px.fetch_yahoo(symbols, start, end)
            bad = {s: v for s, v in res.price_status.items() if v not in ("ok", "cached", "skipped (own export)")}
            if bad:
                res.notes.append("Price problems: " + "; ".join(f"{s}: {v}" for s, v in bad.items()))
        series = {s: px.load_series(s) for s in symbols}
        stats = {s: _returns(ser, periods, today) for s, (ser, _) in series.items()}
        daily = {s: _daily_change(ser) for s, (ser, _) in series.items()}

        conn = None
        db_file = Path(db_path) if db_path else config.DB_PATH
        if db_file.exists():
            conn = sqlite3.connect(db_file)

        # 4. Evidence, classification, explanations, records
        for c, missing in todo.items():
            if not series[c][0]:
                res.notes.append(f"{c}: no price data; skipped")
                continue
            items = []
            for p in missing:
                pr = stats[c][p.key]
                nifty = stats[px.INDEX][p.key].return_pct
                used = [s for s in peers[c] if stats.get(s, {}).get(p.key) and stats[s][p.key].return_pct is not None]
                sector = _avg([stats[s][p.key].return_pct for s in used])
                bench = {"nifty_return_pct": nifty, "sector_return_pct": sector, "sector_peers_used": used,
                         "excess_vs_nifty_pp": None if pr.return_pct is None or nifty is None
                         else round(pr.return_pct - nifty, 2),
                         "excess_vs_sector_pp": None if pr.return_pct is None or sector is None
                         else round(pr.return_pct - sector, 2)}
                day_ctx = {m["date"]: {"nifty": daily[px.INDEX].get(m["date"]),
                                       "sector": _avg([daily[s].get(m["date"]) for s in used])}
                           for m in pr.biggest_moves}
                prior = store.load_record(c, p) or {}
                evidence = mv.build_evidence(c, p, pr.to_dict(), bench, day_ctx, conn,
                                             quarterly=prior.get("quarterly"))
                items.append({"period": p.key, "label": p.label, "driver": mv.classify(pr.return_pct, nifty, sector),
                              "price": dict(pr.to_dict(), source=series[c][1]), "bench": bench,
                              "evidence": evidence, "complete": pr.complete, "prior": prior})
            texts = mv.explain(c, items, use_llm=use_llm)
            for it in items:
                p = parse_period_key(it["period"])
                text, source = texts[it["period"]]
                rec = {
                    "company": c, "period": it["period"], "fy_end": p.fy_end, "quarter": p.quarter,
                    "label": it["label"], "complete": it["complete"],
                    "price": it["price"], "benchmarks": it["bench"],
                    "move": {"driver": it["driver"], "driver_text": mv.DRIVER_TEXT[it["driver"]],
                             "explanation": text, "explanation_source": source, "evidence": it["evidence"]},
                    # Kept from an earlier record: quarterly results / tone added by later phases
                    "quarterly": it["prior"].get("quarterly", {}),
                }
                store.save_record(rec)
                if it["complete"]:
                    res.added.setdefault(c, []).append(it["period"])
            say(f"  [{'+' if res.added.get(c) else '='}] {c:<11} added {', '.join(res.added.get(c, [])) or '—'}")
        if conn:
            conn.close()

    # 5. Load all records into the knowledge base (initialise DB if this is a fresh quarterly-only run)
    db_file = Path(db_path) if db_path else config.DB_PATH
    db_file.parent.mkdir(parents=True, exist_ok=True)
    created = not db_file.exists()
    with sqlite3.connect(db_file) as conn:
        if created:
            from ..knowledge.db_builder import _ensure_db, _insert_companies
            _ensure_db(conn)
            _insert_companies(conn)
        n = store.load_into_db(conn)
        from ..market import peers as pr_mod
        pr_mod.load_into_db(conn)
    say(f"  Knowledge base: {n} company-quarters in quarterly_price_moves")
    store.log_run({"run_at": datetime.now().isoformat(timespec="seconds"), "target": target.key,
                   "window": f"{periods[0].key}-{periods[-1].key}", "companies": len(companies),
                   "added": res.n_added, "refresh": int(refresh),
                   "sentiment_analysed": res.sentiment.n_analysed if res.sentiment else ""})
    for n in res.notes:
        say(f"  Note: {n}")
    return res
