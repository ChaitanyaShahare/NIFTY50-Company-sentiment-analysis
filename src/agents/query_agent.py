"""
Query agent — natural-language Q&A over the NIFTY 50 knowledge base.

A ReAct loop (Reason → Act → Observe) over plain-Python tools, so it works
with any chat LLM without SDK-specific function calling.  Gemini is the
default backend.

    from src.agents.query_agent import QueryAgent
    agent = QueryAgent()
    print(agent.ask("Why did Tata Steel's PAT fall in FY2023-24?"))

Conventions in every answer: monetary values in ₹ crore, fiscal years as
FY2024-25 (April–March), consolidated statements unless standalone is asked
for.  Individuals are never named — Board / KMP changes are described by role.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from typing import Any, Dict, List, Optional

from .. import config
from ..common.fiscal import fy_label, parse_fy
from ..common.llm import agent_chat
from ..common.redact import redact_names

_DB_PATH = config.DB_PATH
_OUTPUT_DIR = config.AGENT_OUTPUT_DIR

_FIN_COLS = {
    "revenue", "other_income", "total_income", "net_income", "net_income_owners", "operating_income",
    "ebitda", "gross_profit", "profit_before_tax", "exceptional_items", "total_assets", "total_equity",
    "total_debt", "operating_cash_flow", "free_cash_flow", "capex", "contingent_liabilities",
    "gross_margin_pct", "operating_margin_pct", "net_margin_pct", "eps_diluted",
    "interest_earned", "net_interest_income", "advances", "deposits", "gross_npa_pct", "net_npa_pct",
    "capital_adequacy_ratio_pct", "casa_ratio_pct", "nim_pct", "aum", "gross_written_premium",
    "net_premium", "vnb_margin_pct", "solvency_ratio", "promoter_pledge_pct",
}
_TREND_COLS = {
    "revenue_yoy_pct", "net_income_yoy_pct", "operating_income_yoy_pct", "total_debt_yoy_pct",
    "operating_cash_flow_yoy_pct", "net_margin_delta", "contingent_liabilities_yoy_pct",
    "promoter_pledge_delta_pp", "gross_npa_delta_pp", "roe", "roa", "debt_to_equity",
    "asset_turnover", "revenue_cagr_5y",
}
_YOY_COLS = {"revenue_yoy_pct", "net_income_yoy_pct", "operating_income_yoy_pct", "total_debt_yoy_pct",
             "operating_cash_flow_yoy_pct", "net_margin_delta", "contingent_liabilities_yoy_pct"}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _sym(company: str) -> str:
    """Resolve 'TCS', 'Tata Consultancy', 'Reliance' … to an NSE symbol."""
    c = config.resolve_company(company or "")
    return c.symbol if c else (company or "").upper()


def _yr(year) -> Optional[int]:
    if year is None or year == "":
        return None
    if isinstance(year, int):
        return year
    return parse_fy(str(year)) or (int(year) if str(year).isdigit() else None)


def _decode(d: Dict, keys=("trigger_reasons", "section_summaries", "risk_themes",
                           "strategic_priorities", "missing_values", "validation_flags")) -> Dict:
    for k in keys:
        if isinstance(d.get(k), str):
            try:
                d[k] = json.loads(d[k])
            except ValueError:
                pass
    if "year" in d and d["year"] is not None:
        d["fy"] = fy_label(int(d["year"]))
    return d


def _no_data(company: str, year=None) -> Dict:
    return {"error": f"No data for {company}{' ' + fy_label(year) if year else ''}. "
                     f"Known symbols: {', '.join(config.all_symbols())}."}


# ── Tools ─────────────────────────────────────────────────────────────────────

def get_financial_summary(company: str, year) -> Dict:
    """(company, year) Key consolidated metrics (₹ crore) for one company and fiscal year, plus
    standalone figures and sector KPIs when available. year = fiscal END year (2025 = FY2024-25)
    or a label such as "FY2024-25"."""
    sym, yr = _sym(company), _yr(year)
    with _conn() as conn:
        row = conn.execute("SELECT * FROM financials WHERE company=? AND year=?", (sym, yr)).fetchone()
        if not row:
            return _no_data(sym, yr)
        d = {k: v for k, v in dict(row).items() if v is not None and k != "id"}
        sa = conn.execute("SELECT metric, value FROM standalone WHERE company=? AND year=?", (sym, yr)).fetchall()
        kp = conn.execute("SELECT kpi, value, unit FROM operational_kpis WHERE company=? AND year=?",
                          (sym, yr)).fetchall()
    if sa:
        d["standalone"] = {r["metric"]: r["value"] for r in sa}
    if kp:
        d["sector_kpis"] = {r["kpi"]: f"{r['value']} {r['unit']}".strip() for r in kp}
    return _decode(d)


def get_trigger_analysis(company: str, year) -> Dict:
    """(company, year) Pre-computed explanation of WHY metrics changed. Only exists for trigger years."""
    sym, yr = _sym(company), _yr(year)
    path = _OUTPUT_DIR / f"{sym}_{yr}.json"
    if not path.exists():
        return {"error": f"No trigger analysis for {sym} {fy_label(yr) if yr else year}: "
                         "not a trigger year, or the agent stage has not been run."}
    d = json.loads(path.read_text(encoding="utf-8"))
    d.pop("pipeline_messages", None)
    return d


def list_trigger_years(company: Optional[str] = None) -> List[Dict]:
    """(company=None) Years with significant changes (financial or India-specific triggers)."""
    sql = ("SELECT company, year, trigger_reasons, revenue_yoy_pct, net_income_yoy_pct FROM trend_flags"
           " WHERE is_trigger_year=1 AND data_quality_suspect=0")
    params: list = []
    if company:
        sql += " AND company=?"
        params.append(_sym(company))
    with _conn() as conn:
        rows = conn.execute(sql + " ORDER BY company, year", params).fetchall()
    return [_decode(dict(r)) for r in rows]


def compare_companies(metric: str, year, peer_group: Optional[str] = None) -> List[Dict]:
    """(metric, year, peer_group=None) Rank companies by a metric for one fiscal year (descending).
    Pass peer_group (e.g. "banks", "it_services") or a symbol to restrict to its sector peers.
    Metrics: revenue, net_income, ebitda, operating_margin_pct, net_margin_pct, total_debt,
    operating_cash_flow, gross_npa_pct, capital_adequacy_ratio_pct, nim_pct, ... and trend metrics
    revenue_yoy_pct, net_income_yoy_pct, roe, roa, debt_to_equity, revenue_cagr_5y."""
    yr = _yr(year)
    symbols = None
    if peer_group:
        c = config.resolve_company(peer_group)
        grp = c.peer_group if c else peer_group
        symbols = [s.symbol for s in config.load_universe().values() if s.peer_group == grp]
    with _conn() as conn:
        if metric in _FIN_COLS:
            sql = (f"SELECT f.company, f.year, f.{metric}, f.unit, c.sector FROM financials f"
                   f" LEFT JOIN companies c ON c.name=f.company WHERE f.year=? AND f.{metric} IS NOT NULL")
        elif metric in _TREND_COLS:
            sql = (f"SELECT t.company, t.year, t.{metric}, c.sector FROM trend_flags t"
                   f" LEFT JOIN companies c ON c.name=t.company WHERE t.year=? AND t.{metric} IS NOT NULL")
        else:
            return [{"error": f"Unknown metric '{metric}'.",
                     "valid": sorted(_FIN_COLS | _TREND_COLS)}]
        params: list = [yr]
        if symbols:
            sql += f" AND {'f' if metric in _FIN_COLS else 't'}.company IN ({','.join('?' * len(symbols))})"
            params += symbols
        rows = conn.execute(sql + f" ORDER BY {metric} DESC", params).fetchall()
    if not rows:
        return [{"message": f"No data for {metric} in {fy_label(yr) if yr else year}."}]
    return [_decode(dict(r)) for r in rows]


def get_company_timeline(company: str) -> List[Dict]:
    """(company) All fiscal years for one company: revenue, PAT, margin, OCF, borrowings, triggers."""
    sym = _sym(company)
    with _conn() as conn:
        rows = conn.execute(
            "SELECT f.year, f.revenue, f.net_income, f.net_margin_pct, f.operating_cash_flow,"
            " f.total_debt, f.exceptional_items, f.contingent_liabilities, f.basis, f.unit,"
            " t.is_trigger_year, t.trigger_reasons, t.revenue_yoy_pct, t.net_income_yoy_pct"
            " FROM financials f LEFT JOIN trend_flags t ON f.company=t.company AND f.year=t.year"
            " WHERE f.company=? ORDER BY f.year", (sym,)).fetchall()
    return [_decode(dict(r)) for r in rows] or [_no_data(sym)]


def get_key_events(company: str, year=None) -> List[Dict]:
    """(company, year=None) Business events extracted from the annual report (no personal names)."""
    sym, yr = _sym(company), _yr(year)
    sql, params = "SELECT year, event_type, description, sentiment FROM events WHERE company=?", [sym]
    if yr:
        sql += " AND year=?"
        params.append(yr)
    with _conn() as conn:
        rows = conn.execute(sql + " ORDER BY year", params).fetchall()
    return [_decode(dict(r)) for r in rows] or [{"message": f"No events for {sym}."}]


def get_india_signals(company: str, year=None, signal_type: Optional[str] = None) -> List[Dict]:
    """(company, year=None, signal_type=None) Governance & regulatory signals with evidence quotes:
    sebi_action, promoter_pledge, related_party, contingent_liability, tax_dispute,
    insolvency_proceeding, rating_action, auditor_qualification, board_kmp_change (role only),
    exceptional_item, restatement, scheme_of_arrangement."""
    sym, yr = _sym(company), _yr(year)
    sql = ("SELECT year, signal_type, description, evidence, section, page, amount_cr, value_pct,"
           " direction, severity, agency FROM india_signals WHERE company=?")
    params: list = [sym]
    if yr:
        sql += " AND year=?"
        params.append(yr)
    if signal_type:
        sql += " AND signal_type=?"
        params.append(signal_type)
    with _conn() as conn:
        rows = conn.execute(sql + " ORDER BY year, signal_type", params).fetchall()
    out = []
    for r in rows:
        d = {k: v for k, v in dict(r).items() if v not in (None, "")}
        d["evidence"] = redact_names(d.get("evidence", ""), use_spacy=False)[:500]
        out.append(_decode(d))
    return out or [{"message": f"No India-specific signals recorded for {sym}."}]


def get_benchmarks(year) -> Dict:
    """(year) Macro context for a fiscal year: NIFTY 50 price return for the FY and the RBI policy
    repo rate at the start and end of the FY. Values come from config/benchmarks (see source URLs)."""
    yr = _yr(year)
    if not yr:
        return {"error": "Give a fiscal year, e.g. 2025 or 'FY2024-25'."}
    start, end = date(yr - 1, 4, 1), date(yr, 3, 31)
    return {
        "fy": fy_label(yr),
        "nifty50_price_return_pct": config.nifty_fy_return_pct(yr),
        "nifty50_total_return_pct": config.nifty_fy_return_pct(yr, total_return=True),
        "repo_rate_start_pct": config.repo_rate_on(start),
        "repo_rate_end_pct": config.repo_rate_on(end),
        "note": "None means the value could not be verified and is not stored.",
    }


def list_sector_peers(company: str) -> Dict:
    """(company) The company's industry, statement template, sector peers, direct competitors, and online peer profiles."""
    c = config.resolve_company(company)
    if not c:
        return _no_data(company)
    comp = config.competition_peers(c.symbol)
    out = {
        "symbol": c.symbol, "company": c.display, "sector": c.sector, "industry": comp["industry"],
        "template": c.template, "peer_group": c.peer_group, "direct_competitors": comp["direct_competitors"],
        "peers": config.sector_peers(c.symbol), "notes": c.notes,
    }
    try:
        with _conn() as conn:
            rows = conn.execute(
                "SELECT peer_symbol, peer_name, relation, industry, market_cap_cr, trailing_pe, "
                "price_to_book, roe_pct, competitive_summary FROM peer_competitors WHERE target_company=?",
                (c.symbol,),
            ).fetchall()
            if rows:
                out["online_peers"] = [dict(r) for r in rows]
    except sqlite3.OperationalError:
        pass
    return out


def search_large_changes(metric: str = "net_income_yoy_pct", min_abs_pct: float = 50.0,
                         year=None) -> List[Dict]:
    """(metric="net_income_yoy_pct", min_abs_pct=50, year=None) Company-years where a YoY metric moved
    by at least min_abs_pct. Metrics: revenue_yoy_pct, net_income_yoy_pct, operating_income_yoy_pct,
    total_debt_yoy_pct, operating_cash_flow_yoy_pct, net_margin_delta, contingent_liabilities_yoy_pct."""
    if metric not in _YOY_COLS:
        return [{"error": f"metric must be one of {sorted(_YOY_COLS)}"}]
    yr = _yr(year)
    sql = (f"SELECT company, year, {metric}, is_trigger_year FROM trend_flags"
           f" WHERE ABS({metric}) >= ? AND data_quality_suspect=0")
    params: list = [float(min_abs_pct)]
    if yr:
        sql += " AND year=?"
        params.append(yr)
    with _conn() as conn:
        rows = conn.execute(sql + f" ORDER BY ABS({metric}) DESC", params).fetchall()
    return [_decode(dict(r)) for r in rows] or [{"message": f"No company-years with |{metric}| >= {min_abs_pct}"}]


# ── Quarterly sentiment ───────────────────────────────────────────────────────

def _period(period):
    """'Q2 FY27', 'FY2027Q2', 'Q2 FY2026-27' → period key; None → None."""
    if period in (None, ""):
        return None
    from ..common.fiscal import parse_period
    p = parse_period(str(period))
    return p.key if p and p.quarter else None


def _group_symbols(sector: Optional[str]) -> Optional[List[str]]:
    """Symbols for a sector filter: a company (its NIFTY 50 peer group), a peer group ("banks"), a sector
    name ("Information Technology") or a statement template ("bank", "insurer")."""
    if not sector:
        return None
    uni = config.load_universe()
    key = sector.strip().lower().replace(" ", "_")
    c = config.resolve_company(sector)
    if c:
        return [s for s, o in uni.items() if o.peer_group == c.peer_group]
    for test in (lambda o: o.peer_group == key, lambda o: o.peer_group.rstrip("s") == key.rstrip("s"),
                 lambda o: o.template == key.rstrip("s"), lambda o: sector.lower() in o.sector.lower()):
        syms = [s for s, o in uni.items() if test(o)]
        if syms:
            return syms
    return []


def _tone_rows(conn, where: str, params: list) -> List[Dict]:
    try:
        rows = conn.execute(f"SELECT * FROM quarterly_tone WHERE {where}", params).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for r in rows:
        d = {k: v for k, v in dict(r).items() if v is not None}
        d["flags"] = json.loads(d.get("flags") or "[]")
        if d.get("summary"):
            d["summary"] = redact_names(d["summary"], use_spacy=False)
        out.append(d)
    return out


def get_quarterly_sentiment(company: str, period=None) -> Dict:
    """(company, period=None) Management tone for one company-quarter (latest analysed if no period;
    period like "Q2 FY27" or "FY2027Q2"): net tone (−1..+1) and change vs the previous quarter,
    release-vs-call and answers-vs-remarks gaps, uncertainty, rank among the companies analysed, comparable
    growth, topic scores (−2..+2) with reasons, the signals with their evidence, and the tone of the
    previous quarters."""
    sym, key = _sym(company), _period(period)
    with _conn() as conn:
        hist = _tone_rows(conn, "company=? ORDER BY period", [sym])
        if not hist:
            return {"error": f"No quarterly sentiment for {sym}. Quarters are analysed by "
                             "scripts/run/run_quarterly.py."}
        row = next((h for h in hist if h["period"] == key), None) if key else hist[-1]
        if not row:
            return {"error": f"No quarterly sentiment for {sym} {period}.",
                    "quarters_on_file": [h["period"] for h in hist]}
        topics = conn.execute("SELECT topic, score, reason, evidence FROM topic_sentiment WHERE company=? AND "
                              "period=?", (sym, row["period"])).fetchall()
        try:
            flags = conn.execute("SELECT label, severity, detail, evidence FROM quarterly_flags WHERE company=? "
                                 "AND period=?", (sym, row["period"])).fetchall()
        except sqlite3.OperationalError:
            flags = []
    out = dict(row)
    out["topics"] = [{"topic": t["topic"], "score": t["score"],
                      "reason": redact_names(t["reason"] or "", use_spacy=False),
                      "quote": redact_names(t["evidence"] or "", use_spacy=False)} for t in topics]
    out["signals"] = []
    for f in flags:
        ev = [e for e in json.loads(f["evidence"] or "[]") if e.get("kind") in ("quote", "reason")][:2]
        out["signals"].append({"signal": f["label"], "severity": f["severity"], "detail": f["detail"],
                               "evidence": [{"text": redact_names(e["text"], use_spacy=False),
                                             "file": e.get("file")} for e in ev]})
    out["tone_history"] = [{"period": h["period"], "net_tone": h.get("net_tone"), "flags": h["flags"]}
                           for h in hist if h["period"] <= row["period"]][-8:]
    return out


def compare_quarter(period=None, sector: Optional[str] = None, topic: Optional[str] = None) -> List[Dict]:
    """(period=None, sector=None, topic=None) Compare companies in one quarter (latest if no period).
    Without topic: ranked by net tone, with change vs the previous quarter, gaps, comparable growth and
    signals. With topic (e.g. "asset quality", "margins", "demand"): each company's topic score this
    quarter and last, sorted with the biggest fall first — use it for "who turned more cautious on X".
    sector: a peer group ("banks", "it_services"), a sector name, a template ("bank", "insurer") or a
    company (its peers). Covers only the companies analysed so far."""
    key = _period(period)
    syms = _group_symbols(sector)
    with _conn() as conn:
        if not key:
            try:
                (key,) = conn.execute("SELECT MAX(period) FROM quarterly_tone").fetchone()
            except sqlite3.OperationalError:
                key = None
        if not key:
            return [{"error": "No quarterly sentiment in the knowledge base yet."}]
        if syms == []:
            return [{"error": f"No companies match sector '{sector}'."}]
        if topic:
            from ..common.fiscal import parse_period_key, prev_quarter
            prev = prev_quarter(parse_period_key(key)).key
            rows = conn.execute("SELECT company, period, topic, score, reason FROM topic_sentiment WHERE "
                                "period IN (?, ?) AND LOWER(topic) LIKE ?",
                                (key, prev, f"%{topic.strip().lower()}%")).fetchall()
            now = {(r["company"], r["topic"]): r for r in rows if r["period"] == key}
            before = {(r["company"], r["topic"]): r["score"] for r in rows if r["period"] == prev}
            out = []
            for (c, t), r in now.items():
                if syms and c not in syms:
                    continue
                b = before.get((c, t))
                out.append({"company": c, "period": key, "topic": t, "score": r["score"], "previous_score": b,
                            "change": None if b is None or r["score"] is None else r["score"] - b,
                            "reason": redact_names(r["reason"] or "", use_spacy=False)})
            out.sort(key=lambda d: (d["change"] is None, d["change"] if d["change"] is not None else 0,
                                    d["score"] if d["score"] is not None else 0))
            return out or [{"message": f"No company discussed a topic matching '{topic}' in {key}."}]
        rows = _tone_rows(conn, "period=? ORDER BY net_tone DESC", [key])
    rows = [r for r in rows if not syms or r["company"] in syms]
    keep = ("company", "period", "label", "sector", "net_tone", "change_qoq", "peer_rank", "peer_group_size",
            "release_minus_call", "answers_minus_remarks", "uncertainty_per_1k", "top_line_label",
            "top_line_yoy_pct", "core_profit_label", "core_profit_yoy_pct", "flags", "coverage")
    return [{k: r.get(k) for k in keep if k in r} for r in rows] or \
        [{"message": f"No analysed companies{' in ' + sector if sector else ''} for {key}."}]


_TOOLS: Dict[str, Any] = {
    "get_financial_summary": get_financial_summary,
    "get_trigger_analysis": get_trigger_analysis,
    "list_trigger_years": list_trigger_years,
    "compare_companies": compare_companies,
    "get_company_timeline": get_company_timeline,
    "get_key_events": get_key_events,
    "get_india_signals": get_india_signals,
    "get_benchmarks": get_benchmarks,
    "list_sector_peers": list_sector_peers,
    "search_large_changes": search_large_changes,
    "get_quarterly_sentiment": get_quarterly_sentiment,
    "compare_quarter": compare_quarter,
}

_TOOL_DOCS = "\n".join(f"- {name}{' '.join((fn.__doc__ or '').split())}" for name, fn in _TOOLS.items())


def _system_prompt() -> str:
    lo, hi = config.DEFAULT_FY_RANGE
    return f"""You are a financial analysis assistant for the NIFTY 50 constituents (NSE), working from \
their annual reports, BRSRs and Ind AS financial statements for {fy_label(lo)} to {fy_label(hi)}, and their
quarterly results, earnings calls and press releases.

Call tools by replying with EXACTLY this format and nothing else on that turn:

Action: <tool_name>
ActionInput: {{"param": "value"}}

After the Observation, either call another tool or reply:

Final Answer: <answer>

Tools:
{_TOOL_DOCS}

Rules:
- Always fetch data before answering; never guess numbers.
- Companies may be named by NSE symbol or name (e.g. "TCS", "HDFC Bank"). Use the symbol in tool calls.
- Money is in ₹ crore (1 crore = 10 million; 1 lakh crore = 1 trillion). Write "₹12,345 crore" or
  "₹1.2 lakh crore"; never use $ or USD.
- Fiscal years run April–March: year 2025 = FY2024-25. Use FY labels in answers.
- Figures are consolidated unless the user asks for standalone.
- Revenue = "Revenue from operations"; PAT = profit after tax. For banks use NII, PPOP, GNPA/NNPA,
  CASA and CRAR; for insurers use premium, VNB margin and solvency ratio.
- For "why" questions call get_trigger_analysis and get_india_signals first.
- Quarterly questions (management tone, calls, "turned cautious", a quarter such as "Q2 FY27") use
  get_quarterly_sentiment and compare_quarter. Indian fiscal quarters: Q1 = Apr–Jun … Q4 = Jan–Mar.
  Net tone runs from −1 to +1; topic scores from −2 to +2. Tone comparisons cover only the companies
  analysed so far; say so when it matters. Quote the evidence given with signals.
- For market context use get_benchmarks (NIFTY 50 FY return, RBI repo rate).
  For peer comparisons use list_sector_peers, then compare_companies with peer_group.
- Never name individuals. Describe Board/KMP changes by role only (e.g. "the CFO resigned").
- Cite figures and short evidence quotes. Keep answers to 3–8 sentences unless asked for more.
- Answers are analysis, not investment advice.
"""


# ── LLM call ─────────────────────────────────────────────────────────────────

def _call_llm(messages: List[Dict], max_tokens: int = 2048) -> str:
    return agent_chat(messages, max_tokens=max_tokens, label="query")


# ── ReAct loop ────────────────────────────────────────────────────────────────

_ACTION_RE = re.compile(r"Action:\s*(\w+)", re.IGNORECASE)
_INPUT_START_RE = re.compile(r"ActionInput:\s*(\{)", re.IGNORECASE)
_FINAL_RE = re.compile(r"Final Answer:\s*(.*)", re.DOTALL | re.IGNORECASE)


def _parse_action(text: str):
    am = _ACTION_RE.search(text)
    if not am:
        return None
    args = {}
    im = _INPUT_START_RE.search(text)
    if im:
        try:
            parsed, _ = json.JSONDecoder().raw_decode(text, im.start(1))
            if isinstance(parsed, dict):
                args = parsed
        except ValueError:
            pass
    return am.group(1).strip(), args


def _parse_final(text: str) -> Optional[str]:
    m = _FINAL_RE.search(text)
    return m.group(1).strip() if m else None


def _run_tool(tool_name: str, args: Dict) -> str:
    if tool_name not in _TOOLS:
        return json.dumps({"error": f"Unknown tool '{tool_name}'. Available: {list(_TOOLS)}"})
    try:
        text = json.dumps(_TOOLS[tool_name](**args), ensure_ascii=False, default=str)
    except (TypeError, sqlite3.Error) as exc:
        return json.dumps({"error": f"Tool call error: {exc}"})
    return text[:6000] + "\n... [truncated]" if len(text) > 6000 else text


def _finalise(text: str) -> str:
    return redact_names(text.strip(), use_spacy=False)


class QueryAgent:
    """Conversational agent; reuse an instance for multi-turn chat, call reset() to clear."""

    MAX_STEPS = 6

    def __init__(self):
        self._history: List[Dict] = [
            {"role": "user", "content": _system_prompt()},
            {"role": "model", "content": "Understood. I will use the tools and answer in ₹ crore with FY labels."},
        ]

    def reset(self):
        self.__init__()

    def ask(self, question: str, verbose: bool = False) -> str:
        self._history.append({"role": "user", "content": question})
        for step in range(self.MAX_STEPS):
            response = _call_llm(self._history, max_tokens=1024)
            if verbose:
                print(f"\n[step {step + 1}] LLM:\n{response}\n")
            final = _parse_final(response)
            if final:
                self._history.append({"role": "model", "content": response})
                return _finalise(final)
            parsed = _parse_action(response)
            if not parsed:
                self._history.append({"role": "model", "content": response})
                return _finalise(response)
            tool_name, args = parsed
            observation = _run_tool(tool_name, args)
            if verbose:
                print(f"  -> {tool_name}({args})\n  <- {observation[:300]}")
            self._history.append({"role": "model", "content": response})
            self._history.append({"role": "user", "content": f"Observation: {observation}"})

        self._history.append({"role": "user", "content":
                              "Tool-call limit reached. Reply ONLY with 'Final Answer: <answer>' "
                              "summarising what you found in 2-5 sentences."})
        response = _call_llm(self._history, max_tokens=512)
        self._history.append({"role": "model", "content": response})
        final = _parse_final(response) or "\n".join(
            ln for ln in response.splitlines() if not ln.strip().startswith(("Action:", "ActionInput:")))
        return _finalise(final) or "I could not find enough data to answer this question."
