"""
Shared data access for the report generators (PDF, HTML, contents guide).

Everything is read from the knowledge base built by src.knowledge.db_builder
and the agent outputs written by scripts/run/run_agents.py.  Monetary values
are ₹ crore; `year` is the fiscal END year (2025 = FY2024-25).
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.common.fiscal import fy_label  # noqa: E402
from src.common.units import format_inr, format_pct, format_per_share  # noqa: E402

DB_PATH = config.DB_PATH
AGENT_DIR = config.AGENT_OUTPUT_DIR
REPORTS_OUT = config.REPORTS_OUT_DIR
SEGMENTS_JSON = config.OUTPUT_DIR / "segment_data.json"

PER_SHARE = {"eps_basic", "eps_diluted"}


def _rows(sql: str, params=()) -> List[dict]:
    if not Path(DB_PATH).exists():
        return []
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def _json(v):
    if not v or not isinstance(v, str):
        return v
    try:
        return json.loads(v)
    except ValueError:
        return v


def by_company_year(rows: List[dict]) -> Dict[str, Dict[int, dict]]:
    out: Dict[str, Dict[int, dict]] = {}
    for r in rows:
        out.setdefault(r["company"], {})[int(r["year"])] = r
    return out


def load_financials() -> Dict[str, Dict[int, dict]]:
    rows = _rows("SELECT * FROM financials ORDER BY company, year")
    for r in rows:
        for k in ("section_summaries", "risk_themes", "strategic_priorities",
                  "missing_values", "validation_flags"):
            r[k] = _json(r.get(k))
    return by_company_year(rows)


def load_trend_flags() -> Dict[str, Dict[int, dict]]:
    rows = _rows("SELECT * FROM trend_flags ORDER BY company, year")
    for r in rows:
        r["trigger_reasons"] = _json(r.get("trigger_reasons")) or []
    return by_company_year(rows)


def load_triggers() -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = {}
    for r in _rows("SELECT company, year, trigger_reasons FROM trend_flags"
                   " WHERE is_trigger_year=1 AND data_quality_suspect=0 ORDER BY company, year"):
        reasons = _json(r["trigger_reasons"]) or []
        out.setdefault(r["company"], []).append({"year": int(r["year"]),
                                                 "reasons": reasons if isinstance(reasons, list) else [reasons]})
    return out


def load_signals(company: Optional[str] = None) -> Dict[str, List[dict]]:
    sql = "SELECT * FROM india_signals"
    params: tuple = ()
    if company:
        sql += " WHERE company=?"
        params = (company,)
    out: Dict[str, List[dict]] = {}
    for r in _rows(sql + " ORDER BY company, year, signal_type", params):
        out.setdefault(r["company"], []).append(r)
    return out


def load_kpis(company: str) -> Dict[int, Dict[str, tuple]]:
    out: Dict[int, Dict[str, tuple]] = {}
    for r in _rows("SELECT year, kpi, value, unit FROM operational_kpis WHERE company=? ORDER BY year, kpi",
                   (company,)):
        out.setdefault(int(r["year"]), {})[r["kpi"]] = (r["value"], r["unit"])
    return out


def load_standalone(company: str) -> Dict[int, Dict[str, float]]:
    out: Dict[int, Dict[str, float]] = {}
    for r in _rows("SELECT year, metric, value FROM standalone WHERE company=?", (company,)):
        out.setdefault(int(r["year"]), {})[r["metric"]] = r["value"]
    return out


def load_nlp() -> Dict[str, Dict[int, dict]]:
    rows = _rows("SELECT * FROM nlp_data ORDER BY company, year")
    for r in rows:
        for k in ("top_positive", "top_negative", "entities", "evidence"):
            r[k] = _json(r.get(k))
    return by_company_year(rows)


def load_agent_output(company: str, year: int) -> Optional[dict]:
    p = AGENT_DIR / f"{company}_{year}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None


def load_segments() -> dict:
    if SEGMENTS_JSON.exists():
        try:
            return json.loads(SEGMENTS_JSON.read_text(encoding="utf-8"))
        except ValueError:
            return {}
    return {}


def num(rec: Optional[dict], key: str) -> Optional[float]:
    v = rec.get(key) if rec else None
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def fv(value: Optional[float], kind: str = "money", na: str = "—") -> str:
    """Single formatter for every figure in the reports: money (₹ crore), pct, per_share (₹), ratio."""
    if value is None:
        return na
    if kind == "pct":
        return format_pct(value, na=na)
    if kind == "per_share":
        return format_per_share(value, na=na)
    if kind == "ratio":
        return f"{value:.2f}x"
    return format_inr(value, na=na)


def kind_of(field: str) -> str:
    if field in PER_SHARE:
        return "per_share"
    if field.endswith("_pct"):
        return "pct"
    if field == "solvency_ratio":
        return "ratio"
    return "money"


def load_peer_competition(company: str, peers_dir: Optional[Path] = None) -> dict:
    """
    Load discovered industry peers, direct competitors, annual metrics, quarterly
    metrics, and online intelligence for `company` (knowledge.db first, JSON cache fallback).
    """
    comp_rows = _rows(
        "SELECT * FROM peer_competitors WHERE target_company=? ORDER BY priority_order, peer_symbol",
        (company,),
    )
    if comp_rows:
        peers = []
        for r in comp_rows:
            psym = r["peer_symbol"]
            ann_rows = _rows("SELECT * FROM peer_financials WHERE peer_symbol=? ORDER BY year", (psym,))
            q_rows = _rows("SELECT * FROM peer_quarterly WHERE peer_symbol=? ORDER BY fy_end, quarter", (psym,))
            peers.append({
                "symbol": psym,
                "name": r.get("peer_name") or psym,
                "relation": r.get("relation") or "industry_peer",
                "industry": r.get("industry") or "",
                "sector": r.get("sector") or "",
                "in_universe": bool(r.get("in_universe")),
                "rationale": r.get("rationale") or "",
                "market_data": {
                    "market_cap_cr": r.get("market_cap_cr"),
                    "current_price": r.get("current_price"),
                    "trailing_pe": r.get("trailing_pe"),
                    "price_to_book": r.get("price_to_book"),
                    "roe_pct": r.get("roe_pct"),
                    "roa_pct": r.get("roa_pct"),
                },
                "annual_metrics": {str(ar["year"]): ar for ar in ann_rows},
                "quarterly_metrics": q_rows,
                "competitive_summary": r.get("competitive_summary") or "",
                "recent_developments": _json(r.get("recent_developments")) or [],
                "sources": _json(r.get("sources")) or [],
                "updated_at": r.get("updated_at") or "",
            })
        return {
            "company": company,
            "industry": comp_rows[0].get("industry") or config.industry_for(company),
            "peers": peers,
        }
    from src.market.peers import load_peer_cache
    return load_peer_cache(company, peers_dir=peers_dir) or {"company": company, "industry": config.industry_for(company), "peers": []}


__all__ = ["config", "fy_label", "fv", "kind_of", "num", "load_financials", "load_trend_flags",
           "load_triggers", "load_signals", "load_kpis", "load_standalone", "load_nlp",
           "load_agent_output", "load_segments", "load_peer_competition", "REPORTS_OUT"]


def load_price_moves(company: str, as_of: Optional[str] = None, n: int = 8) -> List[dict]:
    """
    The last `n` quarters of share-price moves for a company, oldest first,
    ending at period key `as_of` (default: the latest on file).
    """
    from src.common.fiscal import parse_period_key
    rows = _rows("SELECT * FROM quarterly_price_moves WHERE company=? AND complete=1", (company,))
    rows.sort(key=lambda r: tuple(parse_period_key(r["period"])))
    if as_of:
        end = tuple(parse_period_key(as_of))
        rows = [r for r in rows if tuple(parse_period_key(r["period"])) <= end]
    for r in rows:
        for k in ("evidence", "biggest_moves", "sector_peers"):
            r[k] = _json(r.get(k)) or []
    return rows[-n:]
