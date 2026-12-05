"""
Read-only views of the quarterly records, shared by the reports, the dashboard and the query agent.

    summary(rec)                    # one flat row per company-quarter: tone, gaps, rank, growth, flags
    history("TCS", Period(2027, 2)) # the last 8 quarters for a company, oldest first
    peers(Period(2027, 2))          # every company with a tone that quarter, most positive first

The knowledge-base table `quarterly_tone` holds the same rows (store.load_into_db), so the query agent and
the dashboard can filter them in SQL.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Dict, List, Optional

from .. import config
from ..common.fiscal import Period, parse_period_key, prev_quarter
from . import store

COLUMNS = ("company", "period", "fy_end", "quarter", "label", "sector", "peer_group", "net_tone", "change_qoq",
           "coverage", "release_minus_call", "answers_minus_remarks", "uncertainty_per_1k", "peer_rank",
           "peer_group_size", "peer_percentile", "top_line_label", "top_line_yoy_pct", "core_profit_label",
           "core_profit_yoy_pct", "growth_source", "n_flags", "flags", "return_pct", "excess_vs_nifty_pp",
           "summary")


def _comparable(symbol: str, period: Period, q: Dict) -> Dict:
    """Comparable growth from the block, or straight from the XBRL figures when no documents were analysed."""
    r = q.get("results")
    if not r:
        from .financials import results_block, with_comparable
        r = with_comparable(results_block(symbol, period), config.template_for(symbol))
    return r or {}


def summary(rec: Dict) -> Optional[Dict]:
    """One flat row for a company-quarter record (None for a record without a period)."""
    if not rec or not rec.get("period"):
        return None
    sym, p = rec["company"], parse_period_key(rec["period"])
    q = rec.get("quarterly") or {}
    t = q.get("tone") or {}
    rank = q.get("peer_rank") or {}
    r = _comparable(sym, p, q)
    comp = r.get("comparable") or {}
    top, core = comp.get("top_line") or {}, comp.get("core_profit") or {}
    c = config.get_company(sym)
    flags = q.get("flags") or []
    price, bench = rec.get("price") or {}, rec.get("benchmarks") or {}
    return {
        "company": sym, "period": p.key, "fy_end": p.fy_end, "quarter": p.quarter, "label": p.label,
        "sector": c.sector if c else None, "peer_group": c.peer_group if c else None,
        "net_tone": t.get("net_tone"), "change_qoq": t.get("change_qoq"), "coverage": t.get("coverage"),
        "release_minus_call": t.get("release_minus_call"), "answers_minus_remarks": t.get("answers_minus_remarks"),
        "uncertainty_per_1k": t.get("uncertainty_per_1k"),
        "peer_rank": rank.get("rank"), "peer_group_size": rank.get("of"), "peer_percentile": rank.get("percentile"),
        "top_line_label": top.get("label"), "top_line_yoy_pct": top.get("yoy_pct"),
        "core_profit_label": core.get("label"), "core_profit_yoy_pct": core.get("yoy_pct"),
        "growth_source": r.get("source"),
        "n_flags": len(flags), "flags": [f["flag"] for f in flags],
        "return_pct": price.get("return_pct"), "excess_vs_nifty_pp": bench.get("excess_vs_nifty_pp"),
        "summary": q.get("summary"),
    }


def history(symbol: str, upto: Optional[Period] = None, n: int = 8) -> List[Dict]:
    """Rows for the last `n` quarters ending at `upto` (default: the latest on file), oldest first.
    Quarters with no record at all are left out."""
    if upto is None:
        keys = [r["period"] for r in store.all_records() if r.get("company") == symbol and r.get("period")]
        if not keys:
            return []
        upto = max(parse_period_key(k) for k in keys)
    out, p = [], upto
    for _ in range(n):
        rec = store.load_record(symbol, p)
        if rec:
            out.append(summary(rec))
        p = prev_quarter(p)
    return list(reversed([r for r in out if r]))


def peers(period: Period, companies: Optional[List[str]] = None) -> List[Dict]:
    """Every company with a tone in `period` (optionally only `companies`), most positive first."""
    rows = []
    for rec in store.all_records():
        if rec.get("period") != period.key or (companies and rec.get("company") not in companies):
            continue
        row = summary(rec)
        if row and row["net_tone"] is not None:
            rows.append(row)
    return sorted(rows, key=lambda r: -r["net_tone"])


def latest_period_with_tone(symbol: Optional[str] = None) -> Optional[Period]:
    keys = [r["period"] for r in store.all_records()
            if ((r.get("quarterly") or {}).get("tone") or {}).get("net_tone") is not None
            and (symbol is None or r.get("company") == symbol)]
    return max((parse_period_key(k) for k in keys), default=None)


# ── Knowledge base ────────────────────────────────────────────────────────────

DDL = """
CREATE TABLE IF NOT EXISTS quarterly_tone (
    company TEXT NOT NULL, period TEXT NOT NULL, fy_end INTEGER, quarter INTEGER, label TEXT,
    sector TEXT, peer_group TEXT, net_tone REAL, change_qoq REAL, coverage TEXT,
    release_minus_call REAL, answers_minus_remarks REAL, uncertainty_per_1k REAL,
    peer_rank INTEGER, peer_group_size INTEGER, peer_percentile REAL,
    top_line_label TEXT, top_line_yoy_pct REAL, core_profit_label TEXT, core_profit_yoy_pct REAL,
    growth_source TEXT, n_flags INTEGER, flags TEXT, return_pct REAL, excess_vs_nifty_pp REAL, summary TEXT,
    UNIQUE(company, period)
);
"""


def load_into_db(conn: sqlite3.Connection, records: List[Dict]) -> int:
    """Replace quarterly_tone with one row per record that has a tone. Returns the row count."""
    conn.executescript(DDL)
    conn.execute("DELETE FROM quarterly_tone")
    n = 0
    for rec in records:
        row = summary(rec)
        if not row or row["net_tone"] is None:
            continue
        row = dict(row, flags=json.dumps(row["flags"]))
        conn.execute(f"INSERT INTO quarterly_tone({', '.join(COLUMNS)}) VALUES({', '.join('?' * len(COLUMNS))})",
                     [row[c] for c in COLUMNS])
        n += 1
    conn.commit()
    return n
