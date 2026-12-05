"""
Quarterly figures from XBRL: storage, growth and the cross-check against Gemini.

One JSON file per company-quarter, data/quarterly/financials/<SYMBOL>_FY2027Q2.json,
built from the XBRL files in data/quarterly/xbrl/<SYMBOL>/ (one per basis).  A
file is rebuilt only when its XBRL files change, so runs are incremental.  The
knowledge base loads every file into `quarterly_financials` on each build.

The results block the sentiment step stores (and the PDFs show) is made from
these files when they exist:
- this quarter from its own XBRL; the same quarter last year and the previous
  quarter from theirs (XBRL has no comparative columns), so growth needs the
  window's earlier quarters on file;
- the consolidated figures lead; a bank's asset-quality and capital ratios come
  from its standalone file (they are reported on the bank's own book);
- Gemini's revenue and profit are compared, and a gap over 1% is listed (a
  profit that matches the owners' share instead of total profit is not a gap).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from .. import config
from ..common.fiscal import Period, period_from_filename, prev_quarter, same_quarter_last_year
from ..common.io import read_json, write_json
from ..extraction.quarterly_results import parse_xbrl

VERSION = 1
CROSS_CHECK_PCT = 1.0
BASIS_ORDER = ("consolidated", "standalone")
# Shown in the results table; the rest stay in the stored figures
GROWTH_FIELDS = ("revenue", "revenue_net_of_excise", "profit_before_tax", "net_income", "net_interest_income",
                 "gross_premium", "net_premium")
BANK_STANDALONE_FIELDS = ("gross_npa_pct", "net_npa_pct", "gross_npa", "net_npa", "cet1_pct", "at1_pct",
                          "return_on_assets_pct")


def _xbrl_dir(xbrl_dir: Optional[Path]) -> Path:
    return Path(xbrl_dir) if xbrl_dir else config.QUARTERLY_XBRL_DIR


def _fin_dir(fin_dir: Optional[Path]) -> Path:
    return Path(fin_dir) if fin_dir else config.QUARTERLY_FINANCIALS_DIR


def _name(symbol: str) -> str:
    return symbol.replace("&", "and")


def xbrl_files(symbol: str, period: Period, xbrl_dir: Optional[Path] = None) -> Dict[str, Path]:
    """{basis: path} for the company-quarter's XBRL files (FY2027Q2_results_xbrl_<basis>.xml)."""
    out = {}
    for p in sorted((_xbrl_dir(xbrl_dir) / symbol).glob(f"{period.key}_results_xbrl_*.xml")):
        out[p.stem.rsplit("_", 1)[-1]] = p
    return out


def record_path(symbol: str, period: Period, fin_dir: Optional[Path] = None) -> Path:
    return _fin_dir(fin_dir) / f"{_name(symbol)}_{period.key}.json"


def load(symbol: str, period: Period, fin_dir: Optional[Path] = None) -> Optional[Dict]:
    p = record_path(symbol, period, fin_dir)
    return read_json(p) if p.exists() else None


def _stamp(files: Dict[str, Path]) -> Dict[str, List]:
    return {b: [p.name, p.stat().st_size, int(p.stat().st_mtime)] for b, p in files.items()}


def build(symbol: str, period: Period, xbrl_dir: Optional[Path] = None, fin_dir: Optional[Path] = None,
          refresh: bool = False) -> Optional[Dict]:
    """Parse the company-quarter's XBRL files into its financials record (kept when the files are unchanged)."""
    files = xbrl_files(symbol, period, xbrl_dir)
    if not files:
        return None
    old = load(symbol, period, fin_dir)
    stamp = _stamp(files)
    if old and not refresh and old.get("version") == VERSION and old.get("files") == stamp:
        return old
    template = config.template_for(symbol)
    by_basis, notes = {}, []
    for basis, path in files.items():
        try:
            parsed = parse_xbrl(path, template=template)
        except Exception as exc:  # noqa: BLE001 — a malformed file is reported, not fatal
            notes.append(f"{path.name}: could not be read ({exc.__class__.__name__}: {exc})")
            continue
        if parsed["period"] and parsed["period"] != period.key:
            notes.append(f"{path.name}: the quarter in the file is {parsed['period']}, not {period.key}")
        if parsed["basis"] and parsed["basis"] != basis:
            notes.append(f"{path.name}: the file says {parsed['basis']}")
        by_basis[basis] = parsed
    rec = {"version": VERSION, "company": symbol, "period": period.key, "fy_end": period.fy_end,
           "quarter": period.quarter, "template": template,
           "primary_basis": next((b for b in BASIS_ORDER if b in by_basis), None),
           "figures": by_basis, "files": stamp, "notes": notes,
           "built_at": datetime.now().isoformat(timespec="seconds")}
    write_json(record_path(symbol, period, fin_dir), rec)
    return rec


def build_all(companies: List[str], periods: List[Period], xbrl_dir: Optional[Path] = None,
              fin_dir: Optional[Path] = None, refresh: bool = False) -> Dict[str, List[str]]:
    """Build every company-quarter with XBRL files on file. Returns {company: [period keys with figures]}."""
    out: Dict[str, List[str]] = {}
    for c in companies:
        for p in sorted(periods):
            if build(c, p, xbrl_dir, fin_dir, refresh):
                out.setdefault(c, []).append(p.key)
    return out


def _column(rec: Optional[Dict], bank: bool) -> Dict:
    """One results column (this quarter, last year, previous quarter) from a financials record."""
    if not rec or not rec.get("primary_basis"):
        return {}
    col = dict(rec["figures"][rec["primary_basis"]]["fields"])
    if bank:
        sa = (rec["figures"].get("standalone") or {}).get("fields") or {}
        for k in BANK_STANDALONE_FIELDS:
            if sa.get(k) is not None:
                col[k] = sa[k]
        # Core operating profit on the bank's own book: consolidated other income carries the group's
        # insurance premiums and one-off stake-sale gains
        if sa.get("operating_profit") is not None:
            col["core_operating_profit"] = round(sa["operating_profit"] - (sa.get("other_income") or 0), 2)
        if col.get("interest_earned") is not None and col.get("interest_expended") is not None:
            col["net_interest_income"] = round(col["interest_earned"] - col["interest_expended"], 2)
    return col


def _growth(a, b) -> Optional[float]:
    if a is None or b in (None, 0) or b < 0:
        return None
    return round((a / b - 1) * 100, 1)


def results_block(symbol: str, period: Period, fin_dir: Optional[Path] = None) -> Optional[Dict]:
    """The results block (the shape the sentiment step stores) from XBRL, or None without this quarter's file."""
    rec = load(symbol, period, fin_dir)
    if not rec or not rec.get("primary_basis"):
        return None
    bank = rec.get("template") == "bank"
    cur = _column(rec, bank)
    ly_rec, pq_rec = load(symbol, same_quarter_last_year(period), fin_dir), load(symbol, prev_quarter(period), fin_dir)
    ly, pq = _column(ly_rec, bank), _column(pq_rec, bank)
    basis = rec["primary_basis"]
    out = {"basis": basis, "unit_in_filing": "₹ (XBRL)", "this_quarter": cur, "same_quarter_last_year": ly,
           "previous_quarter": pq, "source": "xbrl", "read_from": "XBRL results filing",
           "files": {"this_quarter": list(rec["files"].get(basis, [None]))[0],
                     "same_quarter_last_year": (ly_rec or {}).get("files", {}).get(basis, [None])[0]
                     if ly_rec else None,
                     "previous_quarter": (pq_rec or {}).get("files", {}).get(basis, [None])[0] if pq_rec else None},
           "comparatives_basis": {"same_quarter_last_year": (ly_rec or {}).get("primary_basis"),
                                  "previous_quarter": (pq_rec or {}).get("primary_basis")}}
    for k in GROWTH_FIELDS:
        same_ly = out["comparatives_basis"]["same_quarter_last_year"] == basis
        same_pq = out["comparatives_basis"]["previous_quarter"] == basis
        out[f"{k}_yoy_pct"] = _growth(cur.get(k), ly.get(k)) if same_ly else None
        out[f"{k}_qoq_pct"] = _growth(cur.get(k), pq.get(k)) if same_pq else None
    return out


# ── Comparable growth ─────────────────────────────────────────────────────────
# The growth a reader would compare with management's tone: the top line that means something for the
# company type, and profit before one-offs.  Growth over NM_GROWTH_PCT either way, or off a base at or
# below zero, is "not meaningful" (a low base or a one-off) and is not used by the signals.

NM_GROWTH_PCT = 100.0
COLUMNS = ("this_quarter", "same_quarter_last_year", "previous_quarter")


def _top_line(col: Dict, template: Optional[str]):
    """(label, value) of the comparable top line in one results column."""
    if template == "bank":
        return "net interest income", col.get("net_interest_income")
    if template == "insurer":
        return "net premium", col.get("net_premium")
    if template == "nbfc":
        rev, fin = col.get("revenue"), col.get("finance_costs")
        return "net total income", (round(rev - fin, 2) if rev is not None and fin is not None else None)
    if col.get("revenue_net_of_excise") is not None:
        return "revenue net of excise", col["revenue_net_of_excise"]
    return "revenue", col.get("revenue")


def _core_profit(col: Dict, template: Optional[str]):
    """
    (label, value) of profit before one-offs in one results column.  Other income is left out as well:
    one-off gains such as stake sales are often booked there (and a bank's treasury gains swing with rates).
    """
    oi = col.get("other_income") or 0
    if template == "bank":
        return "core operating profit (standalone, before provisions and other income)",             col.get("core_operating_profit")
    pbt = col.get("profit_before_tax")
    if pbt is None or template == "insurer":
        return "profit before tax", pbt
    exc = col.get("exceptional_items") or 0                    # exceptional losses are negative
    return "profit before other income, exceptional items and tax", round(pbt - exc - oi, 2)


def comparable_growth(cur, base) -> Dict:
    """{pct, note}: note is 'not meaningful' (low or negative base, or growth beyond ±100%) or None."""
    if cur is None or base is None:
        return {"pct": None, "note": "not available"}
    if base <= 0:
        return {"pct": None, "note": "not meaningful (base at or below zero)"}
    g = round((cur / base - 1) * 100, 1)
    if abs(g) > NM_GROWTH_PCT:
        return {"pct": None, "raw_pct": g, "note": f"not meaningful ({g:+.0f}%, a low base or one-off)"}
    return {"pct": g, "note": None}


def with_comparable(results: Optional[Dict], template: Optional[str]) -> Optional[Dict]:
    """Add results['comparable'] = {top_line: {...}, core_profit: {...}} (growth year on year and vs the previous
    quarter, on the same basis only)."""
    if not results:
        return results
    cols = {c: results.get(c) or {} for c in COLUMNS}
    cb = results.get("comparatives_basis") or {}
    basis = results.get("basis")
    out = {}
    for key, fn in (("top_line", _top_line), ("core_profit", _core_profit)):
        label, cur = fn(cols["this_quarter"], template)
        ly = fn(cols["same_quarter_last_year"], template)[1]
        pq = fn(cols["previous_quarter"], template)[1]
        if results.get("source") == "xbrl":           # XBRL comparatives come from other files: same basis only
            ly = ly if cb.get("same_quarter_last_year") == basis else None
            pq = pq if cb.get("previous_quarter") == basis else None
        yoy, qoq = comparable_growth(cur, ly), comparable_growth(cur, pq)
        out[key] = {"label": label, "value": cur, "yoy_pct": yoy["pct"], "yoy_note": yoy["note"],
                    "qoq_pct": qoq["pct"], "qoq_note": qoq["note"]}
    results["comparable"] = out
    return results


def _gap_pct(a, b) -> Optional[float]:
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return None
    return round(abs(a - b) / abs(b) * 100, 2) if b else None


def cross_check(xbrl: Dict, gemini: Optional[Dict], tolerance_pct: float = CROSS_CHECK_PCT) -> List[Dict]:
    """
    Where Gemini's revenue or profit after tax differs from XBRL by more than `tolerance_pct`:
    [{field, xbrl, gemini, gap_pct}].  A profit matching the owners' share, or a top line matching total
    income or premium income, is not a gap.
    """
    g = (gemini or {}).get("this_quarter") or {}
    x = xbrl.get("this_quarter") or {}
    out = []
    for field in ("revenue", "net_income"):
        gv, xv = g.get(field), x.get(field)
        if gv is None or xv is None:
            continue
        # Other definitions of the same line: the owners' share of profit; for the top line, total income
        # (other income included) or an insurer's premium income
        alts = ("net_income_owners",) if field == "net_income" else ("total_income", "gross_premium", "net_premium")
        gaps = [_gap_pct(gv, xv)] + [_gap_pct(gv, x[a]) for a in alts if x.get(a) is not None]
        gaps = [v for v in gaps if v is not None]
        if gaps and min(gaps) > tolerance_pct:
            out.append({"field": field, "xbrl": xv, "gemini": gv, "gap_pct": min(gaps)})
    return out


def merge(xbrl: Optional[Dict], gemini: Optional[Dict]) -> Optional[Dict]:
    """
    The stored results block: XBRL when on file (with Gemini's reading kept for its notes and
    the cross-check), otherwise Gemini's figures.
    """
    if not xbrl:
        return gemini
    out = dict(xbrl)
    if gemini:
        out["company_stated"] = gemini.get("company_stated")
        out["quote"] = gemini.get("quote")
        # Excise duty is not tagged separately in XBRL; keep Gemini's reading of it
        ed = (gemini.get("this_quarter") or {}).get("excise_duty")
        if ed:
            for col in ("this_quarter", "same_quarter_last_year", "previous_quarter"):
                g_ed = (gemini.get(col) or {}).get("excise_duty")
                c = dict(out.get(col) or {})
                if g_ed and c.get("revenue") is not None:
                    c["excise_duty"] = g_ed
                    c["revenue_net_of_excise"] = round(c["revenue"] - g_ed, 2)
                out[col] = c
            out["excise_change_note"] = gemini.get("excise_change_note")
            for k in ("revenue_net_of_excise",):
                cur, ly, pq = (out[c].get(k) for c in ("this_quarter", "same_quarter_last_year", "previous_quarter"))
                out[f"{k}_yoy_pct"], out[f"{k}_qoq_pct"] = _growth(cur, ly), _growth(cur, pq)
        out["gemini_check"] = cross_check(xbrl, gemini)
        out["gemini_figures"] = {k: (gemini.get("this_quarter") or {}).get(k) for k in ("revenue", "net_income")}
    return out


# ── Knowledge base ────────────────────────────────────────────────────────────

DDL = """
CREATE TABLE IF NOT EXISTS quarterly_financials (
    company TEXT NOT NULL, period TEXT NOT NULL, fy_end INTEGER, quarter INTEGER,
    basis TEXT NOT NULL, field TEXT NOT NULL, value REAL, unit TEXT,
    xbrl_tag TEXT, source_file TEXT,
    UNIQUE(company, period, basis, field)
);
CREATE INDEX IF NOT EXISTS idx_qfin_company_period ON quarterly_financials(company, period);
"""


def all_records(fin_dir: Optional[Path] = None) -> List[Dict]:
    d = _fin_dir(fin_dir)
    return [read_json(p) for p in sorted(d.glob("*.json"))] if d.exists() else []


def load_into_db(conn: sqlite3.Connection, fin_dir: Optional[Path] = None) -> int:
    """Upsert every financials record into `quarterly_financials`. Returns the number of company-quarters."""
    conn.executescript(DDL)
    n = 0
    for r in all_records(fin_dir):
        conn.execute("DELETE FROM quarterly_financials WHERE company=? AND period=?", (r["company"], r["period"]))
        for basis, f in (r.get("figures") or {}).items():
            for field, v in (f.get("fields") or {}).items():
                if v is None:
                    continue
                unit = "%" if field.endswith("_pct") else "₹" if field.startswith("eps") else \
                    "x" if field == "solvency_ratio" else "₹ crore"
                conn.execute("INSERT INTO quarterly_financials(company, period, fy_end, quarter, basis, field, value, "
                             "unit, xbrl_tag, source_file) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             [r["company"], r["period"], r.get("fy_end"), r.get("quarter"), basis, field, v, unit,
                              (f.get("tags") or {}).get(field), f.get("file")])
        n += 1
    conn.commit()
    return n


def periods_with_xbrl(symbol: str, xbrl_dir: Optional[Path] = None) -> List[Period]:
    d = _xbrl_dir(xbrl_dir) / symbol
    return sorted({p for p in (period_from_filename(f.stem) for f in d.glob("*.xml")) if p}) if d.exists() else []


__all__ = ["build", "build_all", "load", "results_block", "cross_check", "merge", "load_into_db",
           "xbrl_files", "periods_with_xbrl"]
