"""
Quarterly record store.

One JSON file per company-quarter: data/quarterly/records/<SYMBOL>_FY2027Q2.json.
Files are the durable history: the quarterly runner only adds files for
quarters that are missing (or explicitly refreshed), and the knowledge base
loads every file into the `quarterly_price_moves` table on each build (and the
XBRL figures into `quarterly_financials`), so rebuilding the database never
loses earlier quarters.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from .. import config
from ..common.fiscal import Period, parse_period_key
from ..common.io import append_csv, read_json, write_json

RECORD_VERSION = 1


def _dir(records_dir: Optional[Path]) -> Path:
    return Path(records_dir) if records_dir else config.QUARTERLY_RECORDS_DIR


def record_path(company: str, period: Period, records_dir: Optional[Path] = None) -> Path:
    return _dir(records_dir) / f"{company.replace('&', 'and')}_{period.key}.json"


def load_record(company: str, period: Period, records_dir: Optional[Path] = None) -> Optional[Dict]:
    p = record_path(company, period, records_dir)
    return read_json(p) if p.exists() else None


def save_record(rec: Dict, records_dir: Optional[Path] = None) -> Path:
    period = parse_period_key(rec["period"])
    path = record_path(rec["company"], period, records_dir)
    now = datetime.now().isoformat(timespec="seconds")
    old = read_json(path) if path.exists() else None
    rec = dict(rec, record_version=RECORD_VERSION, updated_at=now,
               created_at=(old or {}).get("created_at", now))
    return write_json(path, rec)


def save_quarterly_block(company: str, period: Period, block: Dict, records_dir: Optional[Path] = None) -> Path:
    """Store the document analysis (`quarterly` block) in the company-quarter record, keeping the price part."""
    rec = load_record(company, period, records_dir) or {
        "company": company, "period": period.key, "fy_end": period.fy_end, "quarter": period.quarter,
        "label": period.label, "complete": False}
    rec["quarterly"] = block
    return save_record(rec, records_dir)


def all_records(records_dir: Optional[Path] = None) -> List[Dict]:
    d = _dir(records_dir)
    return [read_json(p) for p in sorted(d.glob("*.json"))] if d.exists() else []


def company_records(company: str, records_dir: Optional[Path] = None) -> List[Dict]:
    """Read only `company`'s stored quarterly JSON files instead of scanning all companies."""
    d = _dir(records_dir)
    if not d.exists():
        return []
    prefix = company.replace("&", "and")
    return [read_json(p) for p in sorted(d.glob(f"{prefix}_*.json")) if read_json(p).get("company") == company]


def periods_on_file(company: str, records_dir: Optional[Path] = None,
                    complete_only: bool = True) -> List[str]:
    """Period keys already stored for a company (complete quarters only, by default)."""
    out = []
    for r in company_records(company, records_dir):
        if r.get("complete") or not complete_only:
            out.append(r["period"])
    return sorted(out, key=lambda k: tuple(parse_period_key(k)))


# ── Knowledge base ────────────────────────────────────────────────────────────

DDL = """
CREATE TABLE IF NOT EXISTS quarterly_price_moves (
    company TEXT NOT NULL,
    period TEXT NOT NULL,                 -- FY2027Q2
    period_type TEXT DEFAULT 'quarter',
    fy_end INTEGER, quarter INTEGER, label TEXT,
    start_date TEXT, end_date TEXT, start_close REAL, end_close REAL,
    return_pct REAL, nifty_return_pct REAL, sector_return_pct REAL,
    excess_vs_nifty_pp REAL, excess_vs_sector_pp REAL,
    max_drawdown_pct REAL, volatility_pct REAL, trading_days INTEGER,
    driver TEXT, explanation TEXT, explanation_source TEXT,
    evidence TEXT, biggest_moves TEXT, sector_peers TEXT, price_source TEXT,
    complete INTEGER, updated_at TEXT,
    UNIQUE(company, period)
);
CREATE INDEX IF NOT EXISTS idx_qpm_company_period ON quarterly_price_moves(company, period);
CREATE TABLE IF NOT EXISTS quarterly_sentiment (
    company TEXT NOT NULL, period TEXT NOT NULL, fy_end INTEGER, quarter INTEGER,
    doc_type TEXT NOT NULL,       -- earnings_call | press_release | investor_presentation | quarterly_results | combined
    part TEXT NOT NULL,           -- remarks | qa_management | qa_analyst | all
    coverage TEXT, net_tone REAL, pos REAL, neg REAL, neu REAL,
    uncertainty_per_1k REAL, n_sentences INTEGER, method TEXT,
    top_positive TEXT, top_negative TEXT, source_file TEXT,
    UNIQUE(company, period, doc_type, part)
);
CREATE TABLE IF NOT EXISTS topic_sentiment (
    company TEXT NOT NULL, period TEXT NOT NULL, topic TEXT NOT NULL,
    score INTEGER, reason TEXT, evidence TEXT, source TEXT,
    UNIQUE(company, period, topic)
);
"""


def _load_sentiment(conn: sqlite3.Connection, r: Dict) -> None:
    q = r.get("quarterly") or {}
    if not q.get("documents"):
        return
    key = (r["company"], r["period"])
    conn.execute("DELETE FROM quarterly_sentiment WHERE company=? AND period=?", key)
    conn.execute("DELETE FROM topic_sentiment WHERE company=? AND period=?", key)
    tone = q.get("tone") or {}
    rows = [{"doc_type": "combined", "part": "all", "net_tone": tone.get("net_tone"),
             "uncertainty_per_1k": tone.get("uncertainty_per_1k"), "method": tone.get("method")}]
    for d in q["documents"]:
        for part, sc in (d.get("parts") or {}).items():
            rows.append(dict(sc, doc_type=d["doc_type"], part=part, source_file=d.get("file")))
    seen = set()
    for row in rows:
        k = (row["doc_type"], row["part"])
        if k in seen:          # a second file of the same type: keep the first
            continue
        seen.add(k)
        conn.execute(
            "INSERT INTO quarterly_sentiment(company, period, fy_end, quarter, doc_type, part, coverage, net_tone, "
            "pos, neg, neu, uncertainty_per_1k, n_sentences, method, top_positive, top_negative, source_file) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [r["company"], r["period"], r.get("fy_end"), r.get("quarter"), row["doc_type"], row["part"],
             tone.get("coverage"), row.get("net_tone"), row.get("pos"), row.get("neg"), row.get("neu"),
             row.get("uncertainty_per_1k"), row.get("n_sentences"), row.get("method"),
             json.dumps(row.get("top_positive") or [], ensure_ascii=False),
             json.dumps(row.get("top_negative") or [], ensure_ascii=False), row.get("source_file")])
    for t in q.get("topics") or []:
        conn.execute("INSERT OR REPLACE INTO topic_sentiment(company, period, topic, score, reason, evidence, source) "
                     "VALUES(?,?,?,?,?,?,?)", [r["company"], r["period"], t.get("topic"), t.get("score"),
                                              t.get("reason"), t.get("quote"), t.get("source")])


def load_into_db(conn: sqlite3.Connection, records_dir: Optional[Path] = None) -> int:
    """Upsert every quarterly record into the knowledge base. Returns the row count loaded."""
    conn.executescript(DDL)
    n = 0
    for r in all_records(records_dir):
        pr, b, mv = r.get("price") or {}, r.get("benchmarks") or {}, r.get("move") or {}
        row = {
            "company": r["company"], "period": r["period"], "fy_end": r.get("fy_end"),
            "quarter": r.get("quarter"), "label": r.get("label"),
            "start_date": pr.get("start_date"), "end_date": pr.get("end_date"),
            "start_close": pr.get("start_close"), "end_close": pr.get("end_close"),
            "return_pct": pr.get("return_pct"), "nifty_return_pct": b.get("nifty_return_pct"),
            "sector_return_pct": b.get("sector_return_pct"),
            "excess_vs_nifty_pp": b.get("excess_vs_nifty_pp"), "excess_vs_sector_pp": b.get("excess_vs_sector_pp"),
            "max_drawdown_pct": pr.get("max_drawdown_pct"), "volatility_pct": pr.get("volatility_pct"),
            "trading_days": pr.get("trading_days"),
            "driver": mv.get("driver"), "explanation": mv.get("explanation"),
            "explanation_source": mv.get("explanation_source"),
            "evidence": json.dumps(mv.get("evidence", []), ensure_ascii=False),
            "biggest_moves": json.dumps(pr.get("biggest_moves", []), ensure_ascii=False),
            "sector_peers": json.dumps(b.get("sector_peers_used", []), ensure_ascii=False),
            "price_source": pr.get("source"), "complete": int(bool(r.get("complete"))),
            "updated_at": r.get("updated_at"),
        }
        cols = list(row)
        conn.execute(f"INSERT INTO quarterly_price_moves({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})"
                     f" ON CONFLICT(company, period) DO UPDATE SET "
                     + ", ".join(f"{c}=excluded.{c}" for c in cols if c not in ("company", "period")),
                     [row[c] for c in cols])
        _load_sentiment(conn, r)
        n += 1
    conn.commit()
    # Figures read from the XBRL files (data/quarterly/financials/) go to quarterly_financials
    from .financials import load_into_db as _load_financials
    _load_financials(conn)
    # Flags and peer ranks stored in the quarterly blocks go to quarterly_flags
    from .flags import load_into_db as _load_flags
    from .views import load_into_db as _load_tone
    recs = all_records(records_dir)
    _load_flags(conn, recs)
    _load_tone(conn, recs)              # one summary row per company-quarter, for the agent and dashboard
    return n


def log_run(entry: Dict) -> None:
    append_csv(config.QUARTERLY_DIR / "runs.csv", entry)
