"""
Why did the share price move this quarter?  Evidence first, words second.

For each company-quarter this module

1. gathers **evidence** with ids (E1, E2, …):
   - the stock's return vs NIFTY 50 and vs its NIFTY 50 sector peers;
   - the biggest single-day moves, each compared with NIFTY 50 that day
     (a stock falling 7% on a flat-market day is company news; falling with
     the market is not);
   - results: annual results land in Q1 (announced April–May) and quarterly
     results, management tone and topics in their own quarter, once those are
     in the quarterly record;
   - the annual trigger reasons and key events for the fiscal year just
     reported (Q1 only, since annual-report items carry no dates);
2. **classifies** the move by rule: market-driven, sector-driven,
   stock-specific (out- or under-performance) or flat;
3. asks Gemini for 2–3 sentences that use **only** that evidence and cite the
   ids.  Citations of unknown ids are removed; if Gemini is off or fails, a
   rule-based sentence is used.  A move the evidence does not explain is
   reported as unexplained rather than guessed.

This is analysis of past price moves, not investment advice.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Dict, List, Optional, Tuple

from .. import config
from ..common.fiscal import Period, fy_label, parse_period_key
from ..common.llm import LLMUnavailable, gemini, parse_json
from ..common.redact import redact_names

MARKET_BAND_PP = 3.0        # within ±3 pp of NIFTY 50 → moved with the market
FLAT_PCT = 3.0              # |return| below 3% and in line with market → flat
STOCK_DAY_PCT = 3.0         # a day move of ≥3% while NIFTY moved < 1% → stock-specific day
MARKET_DAY_PCT = 1.0

DRIVER_TEXT = {
    "flat": "Little change, in line with the market",
    "market": "Moved with the NIFTY 50",
    "sector": "Moved with its sector peers",
    "stock_up": "Outperformed: company-specific",
    "stock_down": "Underperformed: company-specific",
    "no_data": "Price data not available",
}


def classify(ret: Optional[float], nifty: Optional[float], sector: Optional[float]) -> str:
    """
    flat / market / sector / stock_up / stock_down.  A company-specific move is
    judged against sector peers when they are available (the closer yardstick),
    otherwise against NIFTY 50.
    """
    if ret is None or nifty is None:
        return "no_data"
    ex_n = ret - nifty
    if abs(ret) < FLAT_PCT and abs(ex_n) < MARKET_BAND_PP:
        return "flat"
    if abs(ex_n) <= MARKET_BAND_PP:
        return "market"
    if sector is not None and abs(ret - sector) <= MARKET_BAND_PP:
        return "sector"
    ref = ret - sector if sector is not None else ex_n
    return "stock_up" if ref > 0 else "stock_down"


SECTOR_DAY_PCT = 2.0        # peers moved ≥2% the same way → sector-wide day


def day_kind(stock: float, nifty: Optional[float], sector: Optional[float]) -> str:
    """Label one day's move: market-wide, sector-wide, stock-specific, or just a day move."""
    same = lambda x: x is not None and (x > 0) == (stock > 0)  # noqa: E731
    if same(nifty) and abs(nifty) >= MARKET_DAY_PCT:
        return "market-wide day"
    if same(sector) and abs(sector) >= SECTOR_DAY_PCT:
        return "sector-wide day"
    if abs(stock) >= STOCK_DAY_PCT and nifty is not None and abs(nifty) < MARKET_DAY_PCT:
        return "stock-specific day"
    return "day move"


# ── Evidence ──────────────────────────────────────────────────────────────────

def _fmt(v: Optional[float], unit: str = "%") -> str:
    return "n/a" if v is None else f"{v:+.1f}{unit}"


def _annual_results(conn: Optional[sqlite3.Connection], company: str, fy_end: int) -> List[str]:
    """Headline annual results and trigger reasons for one fiscal year, from the knowledge base."""
    if conn is None:
        return []
    out: List[str] = []
    try:
        r = conn.execute("SELECT revenue_yoy_pct, net_income_yoy_pct, trigger_reasons, is_trigger_year"
                         " FROM trend_flags WHERE company=? AND year=?", (company, fy_end)).fetchone()
    except sqlite3.Error:
        r = None
    if r:
        rev, pat, reasons, trig = r
        if rev is not None or pat is not None:
            out.append(f"Annual results for {fy_label(fy_end)} (announced April–May {fy_end}): "
                       f"revenue {_fmt(rev)} YoY, PAT {_fmt(pat)} YoY (consolidated).")
        if trig and reasons:
            try:
                items = json.loads(reasons)
            except ValueError:
                items = [reasons]
            if items:
                out.append(f"{fy_label(fy_end)} was flagged as a trigger year: " + "; ".join(map(str, items[:3])) + ".")
    try:
        evs = conn.execute("SELECT event_type, description FROM events WHERE company=? AND year=? LIMIT 3",
                           (company, fy_end)).fetchall()
    except sqlite3.Error:
        evs = []
    for et, desc in evs:
        if desc:
            out.append(f"{fy_label(fy_end)} annual report, {et.replace('_', ' ')}: {redact_names(desc)[:220]}")
    return out


def build_evidence(company: str, period: Period, price: Dict, bench: Dict,
                   day_context: Dict[str, Dict], conn: Optional[sqlite3.Connection] = None,
                   quarterly: Optional[Dict] = None) -> List[Dict]:
    """[{id, kind, text}] for one company-quarter."""
    ev: List[Tuple[str, str]] = []
    ret, nifty, sector = price.get("return_pct"), bench.get("nifty_return_pct"), bench.get("sector_return_pct")
    if ret is not None:
        line = f"Share price {_fmt(ret)} in {period.label} vs NIFTY 50 {_fmt(nifty)}"
        if sector is not None:
            peers = ", ".join(bench.get("sector_peers_used", []))
            line += f" and NIFTY 50 sector peers {_fmt(sector)} (average of {peers})"
        ev.append(("market", line + "."))
        if price.get("max_drawdown_pct") is not None:
            ev.append(("market", f"Largest fall from a peak within the quarter: {price['max_drawdown_pct']:.1f}%; "
                                 f"annualised volatility {price.get('volatility_pct') or 0:.0f}%."))
    for m in price.get("biggest_moves", []):
        ctx = day_context.get(m["date"], {})
        n_day, s_day = ctx.get("nifty"), ctx.get("sector")
        kind = day_kind(m["change_pct"], n_day, s_day)
        txt = f"{m['date']}: share price {_fmt(m['change_pct'])} that day; NIFTY 50 {_fmt(n_day)}"
        if s_day is not None:
            txt += f", sector peers {_fmt(s_day)}"
        ev.append(("day", f"{txt} ({kind})."))
    if period.quarter == 1:
        for t in _annual_results(conn, company, period.fy_end - 1):
            ev.append(("results", t))
    q = quarterly or {}
    r = q.get("results")
    if not r:       # no documents analysed for the quarter: the XBRL results alone, when on file
        from ..quarterly.financials import results_block
        r = results_block(company, period)
    if r:
        src = " (XBRL filing)" if r.get("source") == "xbrl" else " (read from the results documents)"
        # A bank's consolidated total income includes its insurance arm's premiums and investment gains:
        # net interest income is the meaningful top line
        top = ("net interest income", r.get("net_interest_income_yoy_pct")) \
            if r.get("net_interest_income_yoy_pct") is not None else ("revenue", r.get("revenue_yoy_pct"))
        ev.append(("results", f"Quarterly results {period.label}{src}: {top[0]} {_fmt(top[1])} YoY, "
                              f"PAT {_fmt(r.get('net_income_yoy_pct'))} YoY."))
        core = (r.get("comparable") or {}).get("core_profit") or {}
        if core.get("label") and core.get("label") != "profit before tax":
            g = _fmt(core["yoy_pct"]) if core.get("yoy_pct") is not None else (core.get("yoy_note") or "n/a")
            ev.append(("results", f"{core['label'].capitalize()} {g} YoY{src}."))
    if q.get("tone"):
        t = q["tone"]
        ev.append(("tone", f"Management tone {period.label}: net tone {t.get('net_tone', 0):+.2f} "
                           f"(change vs previous quarter {'n/a' if t.get('change_qoq') is None else format(t['change_qoq'], '+.2f')})."))
    for topic in (q.get("topics") or [])[:4]:
        ev.append(("tone", f"{topic.get('topic')}: score {topic.get('score')} — {redact_names(topic.get('reason', ''), use_spacy=False)}"))
    rank = q.get("peer_rank")
    if rank:
        grp = rank.get("group")
        who = "pilot companies" if not grp or grp == "pilot" else f"{grp.replace('_', ' ')} peers"
        ev.append(("signal", f"Tone rank {period.label}: {rank['rank']} of {rank['of']} {who} "
                             f"(median net tone {rank['median_tone']:+.2f})."))
    for f in q.get("flags") or []:
        ev.append(("signal", f"Signal — {f['label']}: {redact_names(f.get('detail', ''), use_spacy=False)}"))
    return [{"id": f"E{i}", "kind": k, "text": t} for i, (k, t) in enumerate(ev, 1)]


# ── Explanations ──────────────────────────────────────────────────────────────

def rule_explanation(driver: str, price: Dict, bench: Dict, evidence: List[Dict]) -> str:
    ret, nifty, sector = price.get("return_pct"), bench.get("nifty_return_pct"), bench.get("sector_return_pct")
    if driver == "no_data":
        return "No price data for this quarter."
    base = f"The stock moved {_fmt(ret)} against {_fmt(nifty)} for the NIFTY 50"
    if driver in ("flat", "market"):
        return base + "; the move was broadly in line with the market."
    if driver == "sector":
        return base + f"; it moved with its sector peers ({_fmt(sector)}), so the move was sector-wide."
    stock_days = [e for e in evidence if e["kind"] == "day" and "stock-specific day" in e["text"]]
    sector_days = [e for e in evidence if e["kind"] == "day" and "sector-wide day" in e["text"]]
    tail = ""
    if sector_days:
        tail += (f" Some of the largest moves came on days the sector moved the same way "
                 f"({', '.join(e['id'] for e in sector_days)}).")
    if stock_days:
        tail += (f" {'Others' if sector_days else 'Some of the largest moves'} came on days the market "
                 f"and sector were quiet "
                 f"({', '.join(e['id'] for e in stock_days)}), pointing to company news.")
    results = [e for e in evidence if e["kind"] in ("results", "tone", "signal")]
    why = (" The filings data available for this quarter: " + "; ".join(e["id"] for e in results) + "."
           if results else " The data available does not explain the company-specific part of the move.")
    word = "outperformed" if driver == "stock_up" else "underperformed"
    ref, ref_name = (sector, "its sector peers") if sector is not None else (nifty, "the NIFTY 50")
    return (base + f"; it {word} {ref_name} by {abs((ret or 0) - (ref or 0)):.1f} percentage points."
            + tail + why)


_PROMPT = """You are an equity analyst writing a short, factual note on why the share price of {company} ({symbol}),
a NIFTY 50 constituent, moved in each fiscal quarter listed below. Indian fiscal quarters: Q1 = Apr–Jun,
Q2 = Jul–Sep, Q3 = Oct–Dec, Q4 = Jan–Mar.

Rules:
- Use ONLY the evidence given for that quarter. Do not use outside knowledge, news you remember, or guesses.
- Cite evidence ids in square brackets, e.g. [E2].
- Say whether the move was market-wide, sector-wide or company-specific, using the numbers given.
- If the evidence does not explain a company-specific move, say so plainly
  ("The available data does not explain the company-specific part of the move.").
- 2–3 sentences per quarter. No investment advice, no price targets, no personal names.

Quarters and evidence:
{blocks}

Return JSON: {{"quarters": [{{"period": "<period key>", "explanation": "<text with [E#] citations>"}}]}}"""


def _block(item: Dict) -> str:
    lines = [f"### {item['period']} ({item['label']}); rule-based classification: {DRIVER_TEXT[item['driver']]}"]
    lines += [f"[{e['id']}] {e['text']}" for e in item["evidence"]]
    return "\n".join(lines)


def _clean_citations(text: str, ids: set) -> str:
    text = re.sub(r"\[(E\d+)\]", lambda m: m.group(0) if m.group(1) in ids else "", text)
    return redact_names(re.sub(r"\s{2,}", " ", text).strip(), use_spacy=False)


def explain(company: str, items: List[Dict], use_llm: bool = True) -> Dict[str, Tuple[str, str]]:
    """
    items: [{period, label, driver, price, bench, evidence}] for one company.
    Returns {period: (explanation, source)} where source is 'gemini' or 'rules'.
    """
    out = {it["period"]: (rule_explanation(it["driver"], it["price"], it["bench"], it["evidence"]), "rules")
           for it in items}
    todo = [it for it in items if it["driver"] != "no_data"]
    if not (use_llm and todo):
        return out
    comp = config.get_company(company)
    prompt = _PROMPT.format(company=comp.name if comp else company, symbol=company,
                            blocks="\n\n".join(_block(it) for it in todo))
    try:
        data = parse_json(gemini(prompt, json_mode=True, cache=True, max_tokens=2500,
                                 label=f"{company} price moves"), default=None)
    except LLMUnavailable:
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"  [Gemini] {company} price-move explanations failed: {exc}", flush=True)
        return out
    quarters = data.get("quarters", []) if isinstance(data, dict) else data if isinstance(data, list) else []
    for q in quarters:
        if not isinstance(q, dict):
            continue
        p, text = q.get("period"), q.get("explanation")
        item = next((it for it in todo if it["period"] == p), None)
        if item and isinstance(text, str) and text.strip():
            out[p] = (_clean_citations(text, {e["id"] for e in item["evidence"]}), "gemini")
    return out


def sort_periods(keys: List[str]) -> List[str]:
    return sorted(keys, key=lambda k: tuple(parse_period_key(k)))
