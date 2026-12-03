"""
Trend analyzer.

Computes YoY changes, CAGR (in ₹ crore), financial ratios, data-quality
flags, trigger flags and the qualitative alignment for every company-year
in the knowledge base.  All calculations are deterministic Python.

Triggers
  Financial (all templates)
    is_revenue_spike / drop   |Revenue YoY| > 20 %
    is_profit_spike / drop    |PAT YoY| > 20 %
    is_debt_surge             borrowings YoY > 30 %   (corporates only — borrowing is the business for lenders)
    is_cashflow_concern       operating cash flow YoY < −20 %
    net margin                |Δ net margin| ≥ 5 pp
  India-specific
    is_exceptional_heavy      |exceptional items| > 10 % of PBT
    is_contingent_rise        contingent liabilities YoY > +25 % or > 10 % of net worth
    is_pledge_rise            promoter pledge up ≥ 5 pp
    is_rating_downgrade       a downgrade / negative outlook signal in the year
    is_audit_modified         a modified opinion or auditor resignation signal
    is_asset_quality_stress   banks/NBFCs: GNPA up ≥ 1 pp, or CAR below the regulatory floor
  data_quality_suspect        implausible change (> 500 %) — such years never trigger on that metric
"""
import json
import sqlite3
from pathlib import Path
from typing import List, Optional

import pandas as pd

from .. import config
from ..knowledge.db_builder import PERIOD_COLS

DB_PATH = config.DB_PATH

SPIKE_THRESHOLD = 20.0
DEBT_THRESHOLD = 30.0
MARGIN_DELTA = 5.0
SUSPECT_THRESHOLD = 500.0
EXCEPTIONAL_PBT_SHARE = 10.0
CONTINGENT_YOY = 25.0
CONTINGENT_NETWORTH_SHARE = 10.0
PLEDGE_DELTA_PP = 5.0
GNPA_DELTA_PP = 1.0
# Regulatory capital floors (total CRAR) — RBI Basel III incl. capital conservation buffer
# for banks (11.5 %); RBI scale-based regulation for NBFCs (15 %).
MIN_CAR = {"bank": 11.5, "nbfc": 15.0}

_FIN_COLS = ["revenue", "net_income", "operating_income", "total_debt", "operating_cash_flow",
             "net_margin_pct", "total_equity", "total_assets", "interest_expense", "capex",
             "exceptional_items", "profit_before_tax", "contingent_liabilities",
             "promoter_pledge_pct", "gross_npa_pct", "capital_adequacy_ratio_pct",
             "statement_template"]


def _pct(new: Optional[float], old: Optional[float]) -> Optional[float]:
    if new is None or old is None or pd.isna(new) or pd.isna(old) or old == 0:
        return None
    return round((new - old) / abs(old) * 100, 2)


def _delta(new, old) -> Optional[float]:
    if new is None or old is None or pd.isna(new) or pd.isna(old):
        return None
    return round(float(new) - float(old), 2)


def _cagr(end, start, periods: int) -> Optional[float]:
    if end is None or start is None or pd.isna(end) or pd.isna(start):
        return None
    if start <= 0 or end <= 0 or periods <= 0:
        return None
    return round(((end / start) ** (1.0 / periods) - 1) * 100, 2)


def _ratio(num, den) -> Optional[float]:
    if num is None or den is None or pd.isna(num) or pd.isna(den) or den == 0:
        return None
    return round(float(num) / float(den), 4)


def _val(row, col) -> Optional[float]:
    v = row.get(col) if hasattr(row, "get") else row[col]
    return None if v is None or pd.isna(v) else float(v)


def _is_suspect(yoy: Optional[float], val: Optional[float], prev_rev: Optional[float]) -> bool:
    if yoy is None:
        return False
    if abs(yoy) > SUSPECT_THRESHOLD:
        return True
    return bool(val is not None and prev_rev and prev_rev > 0 and abs(val) < prev_rev * 0.0001)


def _signal_flags(conn: sqlite3.Connection) -> dict:
    """{(company, year): {"downgrade": [...agencies], "audit": [...kinds]}}"""
    out: dict = {}
    try:
        rows = conn.execute(
            "SELECT company, year, signal_type, direction, agency FROM india_signals"
            " WHERE (signal_type='rating_action' AND direction='downgrade')"
            "    OR (signal_type='auditor_qualification' AND direction IN ('modified','resignation'))"
        ).fetchall()
    except sqlite3.OperationalError:
        return out
    for co, yr, st, direction, agency in rows:
        d = out.setdefault((co, int(yr)), {"downgrade": [], "audit": []})
        if st == "rating_action":
            d["downgrade"].append(agency or "agency")
        else:
            d["audit"].append(direction)
    return out


def compute_trends(conn: sqlite3.Connection) -> pd.DataFrame:
    df = pd.read_sql_query(
        f"SELECT company, year, {', '.join(_FIN_COLS)} FROM financials ORDER BY company, year", conn)
    signals = _signal_flags(conn)
    rows = []

    for company, grp in df.groupby("company"):
        grp = grp.sort_values("year").reset_index(drop=True)
        n = len(grp)
        for i, row in grp.iterrows():
            year = int(row["year"])
            template = row["statement_template"] or config.template_for(company)
            prev = grp.iloc[i - 1] if i > 0 and int(grp.iloc[i - 1]["year"]) == year - 1 else None

            def yoy(col):
                return _pct(_val(row, col), _val(prev, col)) if prev is not None else None

            def dpp(col):
                return _delta(_val(row, col), _val(prev, col)) if prev is not None else None

            rev_yoy, ni_yoy, oi_yoy = yoy("revenue"), yoy("net_income"), yoy("operating_income")
            debt_yoy, ocf_yoy, cl_yoy = yoy("total_debt"), yoy("operating_cash_flow"), yoy("contingent_liabilities")
            nm_delta, pledge_dpp, gnpa_dpp = dpp("net_margin_pct"), dpp("promoter_pledge_pct"), dpp("gross_npa_pct")

            prev_rev = _val(prev, "revenue") if prev is not None else None
            rev_suspect = _is_suspect(rev_yoy, _val(row, "revenue"), prev_rev)
            ni_suspect = _is_suspect(ni_yoy, _val(row, "net_income"), prev_rev)

            rev_spike = not rev_suspect and rev_yoy is not None and rev_yoy > SPIKE_THRESHOLD
            rev_drop = not rev_suspect and rev_yoy is not None and rev_yoy < -SPIKE_THRESHOLD
            prof_spike = not ni_suspect and ni_yoy is not None and ni_yoy > SPIKE_THRESHOLD
            prof_drop = not ni_suspect and ni_yoy is not None and ni_yoy < -SPIKE_THRESHOLD
            debt_surge = template == "corporate" and debt_yoy is not None and debt_yoy > DEBT_THRESHOLD
            ocf_concern = (template == "corporate" and ocf_yoy is not None and ocf_yoy < -SPIKE_THRESHOLD)

            reasons: List[str] = []
            if rev_spike:   reasons.append(f"Revenue from operations +{rev_yoy:.1f}% YoY")
            if rev_drop:    reasons.append(f"Revenue from operations {rev_yoy:.1f}% YoY")
            if prof_spike:  reasons.append(f"PAT +{ni_yoy:.1f}% YoY")
            if prof_drop:   reasons.append(f"PAT {ni_yoy:.1f}% YoY")
            if debt_surge:  reasons.append(f"Borrowings +{debt_yoy:.1f}% YoY")
            if ocf_concern: reasons.append(f"Operating cash flow {ocf_yoy:.1f}% YoY")
            if nm_delta is not None and abs(nm_delta) >= MARGIN_DELTA:
                reasons.append(f"Net margin {'+' if nm_delta > 0 else ''}{nm_delta:.1f}pp YoY")

            # ── India-specific triggers ──────────────────────────────────────
            exc, pbt = _val(row, "exceptional_items"), _val(row, "profit_before_tax")
            exc_heavy = bool(exc and pbt and abs(pbt) > 0
                             and abs(exc) / abs(pbt) * 100 > EXCEPTIONAL_PBT_SHARE)
            if exc_heavy:
                reasons.append(f"Exceptional items {abs(exc) / abs(pbt) * 100:.0f}% of PBT")

            cl, nw = _val(row, "contingent_liabilities"), _val(row, "total_equity")
            cl_share = (cl / nw * 100) if cl and nw and nw > 0 else None
            cl_rise = bool((cl_yoy is not None and cl_yoy > CONTINGENT_YOY)
                           or (cl_share is not None and cl_share > CONTINGENT_NETWORTH_SHARE
                               and template == "corporate"))
            if cl_rise:
                parts = []
                if cl_yoy is not None and cl_yoy > CONTINGENT_YOY:
                    parts.append(f"+{cl_yoy:.0f}% YoY")
                if cl_share is not None and cl_share > CONTINGENT_NETWORTH_SHARE:
                    parts.append(f"{cl_share:.0f}% of net worth")
                reasons.append("Contingent liabilities " + ", ".join(parts))

            pledge_rise = pledge_dpp is not None and pledge_dpp >= PLEDGE_DELTA_PP
            if pledge_rise:
                reasons.append(f"Promoter pledge +{pledge_dpp:.1f}pp")

            sig = signals.get((company, year), {})
            downgrade = bool(sig.get("downgrade"))
            if downgrade:
                reasons.append("Credit rating downgrade / negative outlook (" +
                               ", ".join(sorted(set(sig["downgrade"]))) + ")")
            audit_mod = bool(sig.get("audit"))
            if audit_mod:
                reasons.append("Auditor: " + ", ".join(sorted(set(sig["audit"]))))

            aq_stress = False
            if template in MIN_CAR:
                car = _val(row, "capital_adequacy_ratio_pct")
                if gnpa_dpp is not None and gnpa_dpp >= GNPA_DELTA_PP:
                    aq_stress = True
                    reasons.append(f"Gross NPA +{gnpa_dpp:.1f}pp")
                if car is not None and car < MIN_CAR[template]:
                    aq_stress = True
                    reasons.append(f"CRAR {car:.1f}% below {MIN_CAR[template]}% floor")

            # ── Ratios ───────────────────────────────────────────────────────
            # Interest coverage is not meaningful for lenders (finance cost is their cost of goods).
            cov = _ratio(row["operating_income"], row["interest_expense"]) if template == "corporate" else None

            rev_cagr = ni_cagr = None
            if i == n - 1 and n >= 2:
                first = grp.iloc[0]
                periods = year - int(first["year"])
                rev_cagr = _cagr(_val(row, "revenue"), _val(first, "revenue"), periods)
                ni_cagr = _cagr(_val(row, "net_income"), _val(first, "net_income"), periods)

            rows.append({
                "company": company, "year": year,
                "revenue_yoy_pct": rev_yoy, "net_income_yoy_pct": ni_yoy,
                "operating_income_yoy_pct": oi_yoy, "total_debt_yoy_pct": debt_yoy,
                "operating_cash_flow_yoy_pct": ocf_yoy, "net_margin_delta": nm_delta,
                "contingent_liabilities_yoy_pct": cl_yoy, "promoter_pledge_delta_pp": pledge_dpp,
                "gross_npa_delta_pp": gnpa_dpp,
                "is_revenue_spike": int(rev_spike), "is_revenue_drop": int(rev_drop),
                "is_profit_spike": int(prof_spike), "is_profit_drop": int(prof_drop),
                "is_debt_surge": int(debt_surge), "is_cashflow_concern": int(ocf_concern),
                "is_exceptional_heavy": int(exc_heavy), "is_contingent_rise": int(cl_rise),
                "is_pledge_rise": int(pledge_rise), "is_rating_downgrade": int(downgrade),
                "is_audit_modified": int(audit_mod), "is_asset_quality_stress": int(aq_stress),
                "is_trigger_year": int(bool(reasons)),
                "data_quality_suspect": int(rev_suspect or ni_suspect),
                "trigger_reasons": json.dumps(reasons, ensure_ascii=False),
                "debt_to_equity": _ratio(row["total_debt"], row["total_equity"]),
                "interest_coverage": cov,
                "roe": _ratio(row["net_income"], row["total_equity"]),
                "roa": _ratio(row["net_income"], row["total_assets"]),
                "asset_turnover": _ratio(row["revenue"], row["total_assets"]),
                "capex_intensity": _ratio(row["capex"], row["revenue"]),
                "revenue_cagr_5y": rev_cagr, "net_income_cagr_5y": ni_cagr,
            })
    return pd.DataFrame(rows)


def save_trend_flags(conn: sqlite3.Connection, df: pd.DataFrame) -> None:
    conn.execute("DROP TABLE IF EXISTS trend_flags")
    if df.empty:
        conn.commit()
        return
    types = {c: ("TEXT" if c in ("company", "trigger_reasons") else
                 "INTEGER" if c == "year" or c.startswith("is_") or c == "data_quality_suspect" else "REAL")
             for c in df.columns}
    cols_sql = ", ".join(f"{c} {t}" for c, t in types.items())
    conn.execute(f"CREATE TABLE trend_flags (id INTEGER PRIMARY KEY AUTOINCREMENT, {cols_sql},"
                 f" {PERIOD_COLS}, UNIQUE(company, year))")
    cols = list(df.columns)
    clean = df.astype(object).where(pd.notna(df), None)
    conn.executemany(f"INSERT INTO trend_flags({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                     [tuple(r) for r in clean.itertuples(index=False)])
    conn.commit()


def build_qualitative_alignment(conn: sqlite3.Connection) -> pd.DataFrame:
    """Join each clean trigger year with that year's events, India signals and NLP sentiment."""
    try:
        triggers = pd.read_sql_query(
            "SELECT company, year, trigger_reasons, revenue_yoy_pct, net_income_yoy_pct"
            "  FROM trend_flags WHERE is_trigger_year = 1 AND data_quality_suspect = 0"
            " ORDER BY company, year", conn)
    except Exception:  # noqa: BLE001 — empty knowledge base
        return pd.DataFrame()
    events = pd.read_sql_query("SELECT company, year, event_type, description, sentiment FROM events", conn)
    signals = pd.read_sql_query("SELECT company, year, signal_type, description, severity FROM india_signals", conn)
    nlp = pd.read_sql_query("SELECT company, year, sentiment_pos, sentiment_neg, top_negative FROM nlp_data", conn)

    rows = []
    for _, t in triggers.iterrows():
        co, yr = t["company"], t["year"]
        ev = events[(events.company == co) & (events.year == yr)]
        sg = signals[(signals.company == co) & (signals.year == yr)]
        nl = nlp[(nlp.company == co) & (nlp.year == yr)]
        sentiment = {}
        if not nl.empty:
            r = nl.iloc[0]
            sentiment = {"positive": r["sentiment_pos"], "negative": r["sentiment_neg"],
                         "top_negative": json.loads(r["top_negative"]) if r["top_negative"] else []}
        rows.append({
            "company": co, "year": yr,
            "trigger_reasons": json.loads(t["trigger_reasons"]),
            "revenue_yoy_pct": t["revenue_yoy_pct"], "ni_yoy_pct": t["net_income_yoy_pct"],
            "events": [{"type": e.event_type, "description": e.description, "sentiment": e.sentiment}
                       for e in ev.itertuples()]
                      + [{"type": s.signal_type, "description": s.description, "sentiment": s.severity}
                         for s in sg.itertuples()],
            "nlp_sentiment": sentiment,
        })
    return pd.DataFrame(rows)


def save_alignment_to_db(conn: sqlite3.Connection, df: pd.DataFrame) -> None:
    conn.execute("DROP TABLE IF EXISTS trigger_alignment")
    conn.execute("""
        CREATE TABLE trigger_alignment (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company TEXT NOT NULL, year INTEGER NOT NULL,
            """ + PERIOD_COLS + """,
            trigger_reasons TEXT, revenue_yoy_pct REAL, ni_yoy_pct REAL,
            events TEXT, nlp_sentiment TEXT,
            UNIQUE(company, year))""")
    conn.executemany(
        "INSERT INTO trigger_alignment(company, year, trigger_reasons, revenue_yoy_pct, ni_yoy_pct,"
        " events, nlp_sentiment) VALUES(?,?,?,?,?,?,?)",
        [(r["company"], int(r["year"]), json.dumps(r["trigger_reasons"], ensure_ascii=False),
          None if pd.isna(r["revenue_yoy_pct"]) else r["revenue_yoy_pct"],
          None if pd.isna(r["ni_yoy_pct"]) else r["ni_yoy_pct"],
          json.dumps(r["events"], ensure_ascii=False), json.dumps(r["nlp_sentiment"], ensure_ascii=False))
         for _, r in df.iterrows()])
    conn.commit()


def print_summary(df: pd.DataFrame) -> None:
    if df.empty:
        print("\nTrend analysis: no records.")
        return
    clean = df[(df.is_trigger_year == 1) & (df.data_quality_suspect == 0)]
    suspect = df[df.data_quality_suspect == 1]
    print("\nTrend analysis summary")
    print(f"  Company-years:          {len(df)}")
    print(f"  Trigger years (clean):  {len(clean)}")
    print(f"  Data-quality suspect:   {len(suspect)}\n")
    for _, r in suspect.iterrows():
        print(f"    suspect: {r['company']:<12} FY{int(r['year'])}")
    print(f"  {'Symbol':<12} {'FY':>6}  Reasons")
    for _, r in clean.sort_values(["company", "year"]).iterrows():
        print(f"  {r['company']:<12} {int(r['year']):>6}  {'; '.join(json.loads(r['trigger_reasons']))}")

    latest = df.sort_values("year").groupby("company").last().reset_index()
    latest = latest[latest.roe.notna()].sort_values("roe", ascending=False)
    print(f"\n  {'Symbol':<12} {'D/E':>6} {'ROE':>7} {'ROA':>7} {'Rev CAGR':>9}")
    for _, r in latest.head(10).iterrows():
        de = f"{r['debt_to_equity']:.2f}" if pd.notna(r["debt_to_equity"]) else "n/a"
        cagr = f"{r['revenue_cagr_5y']:.1f}%" if pd.notna(r["revenue_cagr_5y"]) else "n/a"
        roa = f"{r['roa'] * 100:.1f}%" if pd.notna(r["roa"]) else "n/a"
        print(f"  {r['company']:<12} {de:>6} {r['roe'] * 100:>6.1f}% {roa:>7} {cagr:>9}")


def run_trend_analysis(db_path: Path = DB_PATH, verbose: bool = True) -> pd.DataFrame:
    conn = sqlite3.connect(db_path)
    try:
        df = compute_trends(conn)
        save_trend_flags(conn, df)
        save_alignment_to_db(conn, build_qualitative_alignment(conn))
    finally:
        conn.close()
    if verbose:
        print_summary(df)
    return df
