"""
Industry-based peer group & direct competition discovery, online data fetcher, and KB loader.

Selects peers and direct competitors by Indian industry (e.g. HDFCBANK -> ICICIBANK,
AXISBANK, KOTAKBANK, SBIN), discovers additional NSE peers online via Gemini Google
Search when available, downloads quantitative statements & prices via Yahoo Finance
(<SYMBOL>.NS), enriches sector KPIs and competitive positioning via online search +
Google News RSS, caches JSON in data/peers/<SYMBOL>_peers.json, and loads into SQLite.
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import config
from ..common.fiscal import Period, fy_label, parse_period_key, prev_quarter, quarter_dates, quarter_of
from ..common.llm import parse_json
from ..common.llm_guard import gemini_enabled, note_error
from . import prices as px

_CRO = 1e7  # 1 crore INR = 10,000,000 INR

PEER_DDL = """
CREATE TABLE IF NOT EXISTS peer_competitors (
    target_company TEXT NOT NULL,
    peer_symbol TEXT NOT NULL,
    peer_name TEXT,
    relation TEXT,
    priority_order INTEGER DEFAULT 0,
    industry TEXT,
    sector TEXT,
    in_universe INTEGER DEFAULT 0,
    rationale TEXT,
    market_cap_cr REAL,
    current_price REAL,
    trailing_pe REAL,
    price_to_book REAL,
    roe_pct REAL,
    roa_pct REAL,
    competitive_summary TEXT,
    recent_developments TEXT,
    sources TEXT,
    updated_at TEXT,
    PRIMARY KEY (target_company, peer_symbol)
);

CREATE TABLE IF NOT EXISTS peer_financials (
    peer_symbol TEXT NOT NULL,
    year INTEGER NOT NULL,
    fy_label TEXT,
    revenue REAL,
    net_interest_income REAL,
    interest_earned REAL,
    interest_expended REAL,
    operating_income REAL,
    operating_profit REAL,
    ebitda REAL,
    profit_before_tax REAL,
    net_income REAL,
    total_assets REAL,
    total_equity REAL,
    total_debt REAL,
    advances REAL,
    deposits REAL,
    net_margin_pct REAL,
    operating_margin_pct REAL,
    gross_npa_pct REAL,
    net_npa_pct REAL,
    capital_adequacy_ratio_pct REAL,
    casa_ratio_pct REAL,
    nim_pct REAL,
    vnb_margin_pct REAL,
    solvency_ratio REAL,
    roe_pct REAL,
    roa_pct REAL,
    revenue_yoy_pct REAL,
    net_income_yoy_pct REAL,
    source TEXT,
    PRIMARY KEY (peer_symbol, year)
);

CREATE TABLE IF NOT EXISTS peer_quarterly (
    peer_symbol TEXT NOT NULL,
    period TEXT NOT NULL,
    fy_end INTEGER,
    quarter INTEGER,
    label TEXT,
    revenue REAL,
    net_interest_income REAL,
    profit_before_tax REAL,
    net_income REAL,
    top_line_yoy_pct REAL,
    core_profit_yoy_pct REAL,
    net_margin_pct REAL,
    nim_pct REAL,
    gross_npa_pct REAL,
    capital_adequacy_ratio_pct REAL,
    return_pct REAL,
    tone_score REAL,
    tone_summary TEXT,
    source TEXT,
    PRIMARY KEY (peer_symbol, period)
);
"""


def cache_path(symbol: str, peers_dir: Optional[Path] = None) -> Path:
    root = Path(peers_dir) if peers_dir else config.PEERS_DIR
    return root / f"{symbol.replace('&', 'and')}_peers.json"


def load_peer_cache(symbol: str, peers_dir: Optional[Path] = None) -> Optional[Dict]:
    p = cache_path(symbol, peers_dir)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None


def save_peer_cache(symbol: str, data: Dict, peers_dir: Optional[Path] = None) -> Path:
    p = cache_path(symbol, peers_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return p


def _fnum(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
        return None if not math.isfinite(f) else round(f, 3)
    except (TypeError, ValueError):
        return None


def _cr(v: Any) -> Optional[float]:
    f = _fnum(v)
    return round(f / _CRO, 2) if f is not None else None


def _pct_from_frac(v: Any) -> Optional[float]:
    f = _fnum(v)
    return round(f * 100.0, 2) if f is not None else None


def _fy_end_from_date(d: date) -> int:
    return d.year if d.month <= 3 else d.year + 1


# ── Online search helpers ────────────────────────────────────────────────────

def _gemini_grounded(prompt: str, *, model: Optional[str] = None, label: str = "") -> Dict[str, Any]:
    """Call Gemini with Google Search grounding when available; returns {'data': dict, 'sources': [str]}."""
    if not gemini_enabled() or not os.environ.get("GEMINI_API_KEY"):
        return {"data": {}, "sources": []}
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    mdl = model or config.GEMINI_FAST_MODEL
    cfg = types.GenerateContentConfig(
        tools=[types.Tool(google_search=types.GoogleSearch())],
    )
    last_err: Optional[Exception] = None
    for attempt in range(2):
        try:
            resp = client.models.generate_content(model=mdl, contents=prompt, config=cfg)
            text = (resp.text or "").strip()
            sources: List[str] = []
            try:
                for cand in resp.candidates or []:
                    gm = getattr(cand, "grounding_metadata", None)
                    for ch in (getattr(gm, "grounding_chunks", None) or []):
                        web = getattr(ch, "web", None)
                        uri = getattr(web, "uri", None) if web else None
                        title = getattr(web, "title", None) if web else None
                        if uri:
                            sources.append(f"{title}: {uri}" if title else uri)
            except Exception:  # noqa: BLE001
                pass
            parsed = parse_json(text) if text else {}
            if isinstance(parsed, list):
                parsed = {"items": parsed}
            return {"data": parsed if isinstance(parsed, dict) else {}, "sources": list(dict.fromkeys(sources))}
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if "429" in str(exc) or "503" in str(exc) or "quota" in str(exc).lower():
                time.sleep(8)
                continue
            note_error(exc, mdl)
            break
    if last_err and label:
        print(f"  [peers] Gemini grounded search skipped for {label}: {last_err}")
    return {"data": {}, "sources": []}


def fetch_google_news_rss(query: str, max_items: int = 4) -> List[Dict[str, str]]:
    """Lightweight online news lookup via Google News India RSS (no API key needed)."""
    import requests

    try:
        resp = requests.get(
            "https://news.google.com/rss/search",
            params={"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"},
            headers={"User-Agent": "Mozilla/5.0 (compatible; nifty50-peer-research/1.0)"},
            timeout=15,
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
    except Exception:  # noqa: BLE001
        return []

    out: List[Dict[str, str]] = []
    for item in root.findall(".//item")[:max_items]:
        title = (item.findtext("title") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        link = (item.findtext("link") or "").strip()
        src_el = item.find("source")
        src_name = (src_el.text or "").strip() if src_el is not None else ""
        if title:
            out.append({"title": title, "date": pub, "source": src_name, "url": link})
    return out


# ── Peer & competition discovery ─────────────────────────────────────────────

def discover_peers_and_competitors(
    symbol: str,
    max_peers: int = 5,
    use_online: bool = True,
    use_llm: bool = True,
) -> Dict[str, Any]:
    """
    Identify relevant industry peer group & direct competition for `symbol`.

    Prioritizes configured direct industry competitors first (e.g. HDFCBANK ->
    ICICIBANK, AXISBANK, KOTAKBANK, SBIN), then enriches rationale & optional
    additional NSE-listed peers online via Gemini Google Search when enabled.
    """
    comp = config.get_company(symbol)
    if not comp:
        raise ValueError(f"Unknown NSE symbol: {symbol}")

    base = config.competition_peers(symbol)
    industry = base["industry"] or comp.sector
    uni = config.load_universe()

    peers_out: List[Dict[str, Any]] = []
    seen = {symbol}

    for i, sym in enumerate(base["direct_competitors"]):
        if sym in seen:
            continue
        if len(peers_out) >= max_peers:
            break
        o = uni.get(sym)
        seen.add(sym)
        peers_out.append({
            "symbol": sym,
            "name": o.name if o else sym,
            "relation": "direct_competitor",
            "industry": config.industry_for(sym),
            "in_universe": sym in uni,
            "rationale": f"Core {industry} competitor in Indian listed universe (rank #{i + 1} match).",
        })

    for sym in base["sector_peers"]:
        if sym in seen:
            continue
        if len(peers_out) >= max_peers:
            break
        o = uni.get(sym)
        seen.add(sym)
        peers_out.append({
            "symbol": sym,
            "name": o.name if o else sym,
            "relation": "industry_peer",
            "industry": config.industry_for(sym),
            "in_universe": sym in uni,
            "rationale": f"Configured NIFTY 50 {comp.peer_group.replace('_', ' ')} peer.",
        })

    discovery_sources: List[str] = ["config/nifty50.csv (industry taxonomy)"]
    selection_rationale = (
        f"Selected {industry} direct competitors and {comp.peer_group.replace('_', ' ')} peers "
        f"for {comp.name} ({symbol})."
    )

    if use_online and use_llm and gemini_enabled() and os.environ.get("GEMINI_API_KEY"):
        prompt = f"""\
Identify the exact Indian sub-industry and top {max_peers} NSE-listed peer group and direct competitors for {comp.name} (NSE: {symbol}, broad sector: {comp.sector}).
Focus on companies that compete directly in the same Indian core business lines (for example, for HDFCBANK the primary direct private/universal bank competitors are ICICIBANK, AXISBANK, KOTAKBANK, SBIN).

Return STRICT JSON only:
{{
  "industry": "<specific Indian industry>",
  "selection_rationale": "<1-2 sentences explaining competitive overlap>",
  "peers": [
    {{
      "symbol": "<NSE ticker without .NS>",
      "name": "<Company name>",
      "relation": "direct_competitor|industry_peer",
      "rationale": "<short 1-sentence reason why it competes with {symbol}>"
    }}
  ]
}}"""
        res = _gemini_grounded(prompt, label=f"{symbol} peer discovery")
        data = res["data"]
        if res["sources"]:
            discovery_sources.extend(res["sources"][:5])
        if data.get("industry"):
            industry = str(data["industry"]).strip()
        if data.get("selection_rationale"):
            selection_rationale = str(data["selection_rationale"]).strip()

        by_sym = {p["symbol"]: p for p in peers_out}
        for item in data.get("peers") or []:
            psym = str(item.get("symbol") or "").upper().replace(".NS", "").strip()
            if not psym or psym == symbol:
                continue
            if psym in by_sym:
                if item.get("rationale"):
                    by_sym[psym]["rationale"] = str(item["rationale"]).strip()
                if item.get("relation") in ("direct_competitor", "industry_peer"):
                    by_sym[psym]["relation"] = item["relation"]
            elif len(peers_out) < max_peers and _verify_nse_yahoo(psym):
                co = uni.get(psym)
                peers_out.append({
                    "symbol": psym,
                    "name": (co.name if co else str(item.get("name") or psym)).strip(),
                    "relation": item.get("relation") if item.get("relation") in ("direct_competitor", "industry_peer")
                    else "industry_peer",
                    "industry": config.industry_for(psym) or industry,
                    "in_universe": psym in uni,
                    "rationale": str(item.get("rationale") or f"Online-discovered {industry} competitor.").strip(),
                })
                by_sym[psym] = peers_out[-1]

    return {
        "company": symbol,
        "company_name": comp.name,
        "sector": comp.sector,
        "industry": industry,
        "peer_group": comp.peer_group,
        "selection_rationale": selection_rationale,
        "sources": list(dict.fromkeys(discovery_sources)),
        "peers": peers_out[:max_peers],
    }


def _verify_nse_yahoo(symbol: str) -> bool:
    try:
        import yfinance as yf
        info = yf.Ticker(f"{symbol}.NS").info or {}
        return bool(info.get("regularMarketPrice") or info.get("currentPrice") or info.get("marketCap"))
    except Exception:  # noqa: BLE001
        return False


# ── Quantitative & online peer fetching ──────────────────────────────────────

def _pick(df, candidates: tuple, col) -> Any:
    if df is None or getattr(df, "empty", True) or col not in df.columns:
        return None
    for row_name in candidates:
        if row_name in df.index:
            val = df.loc[row_name, col]
            f = _fnum(val)
            if f is not None:
                return f
    return None


def _extract_statement_row(df, bs, col, template: str) -> Dict[str, Optional[float]]:
    rev = _pick(df, ("Total Revenue", "Operating Revenue"), col)
    nii = _pick(df, ("Net Interest Income",), col)
    int_earned = _pick(df, ("Interest Income",), col)
    int_exp = _pick(df, ("Interest Expense",), col)
    op_inc = _pick(df, ("Operating Income", "Total Operating Income As Reported"), col)
    ebitda = _pick(df, ("EBITDA", "Normalized EBITDA"), col)
    pbt = _pick(df, ("Pretax Income",), col)
    pat = _pick(df, ("Net Income", "Net Income Common Stockholders"), col)
    # Yahoo often reports bank top line via Total Revenue, while Indian banks compare NII + PAT cleanly.
    rev_cr = _cr(rev)
    nii_cr = _cr(nii)
    pat_cr = _cr(pat)
    op_cr = _cr(op_inc) or _cr(pbt)
    assets_cr = _cr(_pick(bs, ("Total Assets",), col)) if bs is not None else None
    equity_cr = _cr(_pick(bs, ("Stockholders Equity", "Common Stock Equity",
                               "Total Equity Gross Minority Interest"), col)) if bs is not None else None
    debt_cr = _cr(_pick(bs, ("Total Debt",), col)) if bs is not None else None
    adv_cr = _cr(_pick(bs, ("Net Loan", "Gross Loan"), col)) if bs is not None else None
    dep_cr = _cr(_pick(bs, ("Total Deposits", "Customer Deposits"), col)) if bs is not None else None

    net_margin = round(pat_cr / rev_cr * 100, 2) if rev_cr and pat_cr is not None and rev_cr > 0 else None
    op_margin = round(op_cr / rev_cr * 100, 2) if rev_cr and op_cr is not None and rev_cr > 0 else None
    roe = round(pat_cr / equity_cr * 100, 2) if equity_cr and pat_cr is not None and equity_cr > 0 else None
    roa = round(pat_cr / assets_cr * 100, 2) if assets_cr and pat_cr is not None and assets_cr > 0 else None
    return {
        "revenue": rev_cr,
        "net_interest_income": nii_cr,
        "interest_earned": _cr(int_earned),
        "interest_expended": _cr(int_exp),
        "operating_income": op_cr if template not in ("bank", "nbfc") else None,
        "operating_profit": op_cr if template in ("bank", "nbfc") else None,
        "ebitda": _cr(ebitda),
        "profit_before_tax": _cr(pbt),
        "net_income": pat_cr,
        "total_assets": assets_cr,
        "total_equity": equity_cr,
        "total_debt": debt_cr,
        "advances": adv_cr,
        "deposits": dep_cr,
        "net_margin_pct": net_margin,
        "operating_margin_pct": op_margin,
        "roe_pct": roe,
        "roa_pct": roa,
    }


def _yoy(cur: Optional[float], prev: Optional[float]) -> Optional[float]:
    if cur is None or prev is None or prev <= 0:
        return None
    val = round((cur - prev) / prev * 100, 2)
    return val if abs(val) <= 200 else None


def fetch_yahoo_peer(
    peer_symbol: str,
    template: str = "corporate",
    periods: Optional[List[Period]] = None,
    fetch_prices: bool = True,
    prices_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Download financial statements, ratios, and quarterly share returns from Yahoo Finance."""
    import yfinance as yf

    ticker = yf.Ticker(f"{peer_symbol}.NS")
    info: Dict[str, Any] = {}
    try:
        info = ticker.info or {}
    except Exception:  # noqa: BLE001
        info = {}

    market_data = {
        "name": info.get("longName") or info.get("shortName") or peer_symbol,
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "market_cap_cr": _cr(info.get("marketCap")),
        "current_price": _fnum(info.get("currentPrice") or info.get("regularMarketPrice")),
        "trailing_pe": _fnum(info.get("trailingPE")),
        "price_to_book": _fnum(info.get("priceToBook")),
        "roe_pct": _pct_from_frac(info.get("returnOnEquity")),
        "roa_pct": _pct_from_frac(info.get("returnOnAssets")),
        "profit_margin_pct": _pct_from_frac(info.get("profitMargins")),
        "operating_margin_pct": _pct_from_frac(info.get("operatingMargins")),
        "revenue_growth_pct": _pct_from_frac(info.get("revenueGrowth")),
        "earnings_growth_pct": _pct_from_frac(info.get("earningsGrowth")),
    }

    # Annual statements
    annual_metrics: Dict[int, Dict[str, Any]] = {}
    try:
        fin = ticker.financials
        bs = ticker.balance_sheet
        if fin is not None and not fin.empty:
            for col in sorted(fin.columns):
                yr = _fy_end_from_date(col.date())
                row = _extract_statement_row(fin, bs, col, template)
                row["year"] = yr
                row["fy_label"] = fy_label(yr)
                row["source"] = f"Yahoo Finance ({peer_symbol}.NS)"
                annual_metrics[yr] = row
            yrs = sorted(annual_metrics)
            for idx, yr in enumerate(yrs):
                if idx > 0:
                    prev_r = annual_metrics[yrs[idx - 1]]
                    cur_r = annual_metrics[yr]
                    top_cur = cur_r.get("net_interest_income") if template == "bank" and cur_r.get("net_interest_income") else cur_r.get("revenue")
                    top_prev = prev_r.get("net_interest_income") if template == "bank" and prev_r.get("net_interest_income") else prev_r.get("revenue")
                    cur_r["revenue_yoy_pct"] = _yoy(top_cur, top_prev)
                    cur_r["net_income_yoy_pct"] = _yoy(cur_r.get("net_income"), prev_r.get("net_income"))
    except Exception:  # noqa: BLE001
        pass

    # Quarterly share returns (reusing src.market.prices)
    q_returns: Dict[str, Optional[float]] = {}
    target_periods = periods or []
    if target_periods:
        start = quarter_dates(*prev_quarter(min(target_periods)))[1] - timedelta(days=14)
        end = quarter_dates(max(target_periods).fy_end, max(target_periods).quarter)[1]
        if fetch_prices:
            px.fetch_yahoo([peer_symbol], start, end, prices_dir=prices_dir)
        series, _ = px.load_series(peer_symbol, prices_dir=prices_dir)
        if series:
            today = date.today()
            for p in target_periods:
                qp = px.quarter_price(series, p, today=today)
                q_returns[p.key] = qp.return_pct

    # Quarterly financial statements
    quarterly_by_period: Dict[str, Dict[str, Any]] = {}
    try:
        qfin = ticker.quarterly_financials
        qbs = getattr(ticker, "quarterly_balance_sheet", None)
        raw_q: Dict[str, Dict[str, Any]] = {}
        if qfin is not None and not qfin.empty:
            for col in sorted(qfin.columns):
                p = quarter_of(col.date())
                row = _extract_statement_row(qfin, qbs, col, template)
                raw_q[p.key] = row
        for key, row in raw_q.items():
            p = parse_period_key(key)
            ly = raw_q.get(Period(p.fy_end - 1, p.quarter).key)
            top_cur = row.get("net_interest_income") if template == "bank" and row.get("net_interest_income") else row.get("revenue")
            top_ly = (ly.get("net_interest_income") if template == "bank" and ly.get("net_interest_income") else ly.get("revenue")) if ly else None
            quarterly_by_period[key] = {
                "period": key,
                "fy_end": p.fy_end,
                "quarter": p.quarter,
                "label": p.label,
                "revenue": row.get("revenue"),
                "net_interest_income": row.get("net_interest_income"),
                "profit_before_tax": row.get("profit_before_tax"),
                "net_income": row.get("net_income"),
                "top_line_yoy_pct": _yoy(top_cur, top_ly),
                "core_profit_yoy_pct": _yoy(row.get("net_income"), ly.get("net_income") if ly else None),
                "net_margin_pct": row.get("net_margin_pct"),
                "return_pct": q_returns.get(key),
                "source": f"Yahoo Finance ({peer_symbol}.NS)",
            }
    except Exception:  # noqa: BLE001
        pass

    # Ensure every requested quarter in `periods` at least carries share-price return even when
    # Yahoo's quarterly_financials column window is shorter than 8 quarters.
    for p in target_periods:
        if p.key not in quarterly_by_period and q_returns.get(p.key) is not None:
            quarterly_by_period[p.key] = {
                "period": p.key,
                "fy_end": p.fy_end,
                "quarter": p.quarter,
                "label": p.label,
                "return_pct": q_returns[p.key],
                "source": f"Yahoo Finance ({peer_symbol}.NS price)",
            }

    return {
        "market_data": market_data,
        "annual_metrics": {str(k): v for k, v in sorted(annual_metrics.items())},
        "quarterly_metrics": sorted(quarterly_by_period.values(), key=lambda r: tuple(parse_period_key(r["period"]))),
        "sources": [f"Yahoo Finance ({peer_symbol}.NS)"],
    }


def search_online_peer_intel(
    target_symbol: str,
    peer_symbol: str,
    peer_name: str,
    template: str,
    industry: str,
    latest_fy: int,
    latest_period: Optional[Period],
    use_llm: bool = True,
) -> Dict[str, Any]:
    """
    Search online for sector KPIs, recent developments, and competitive positioning for a peer.

    Combines Google News India RSS headlines (no API key needed) and Gemini Google Search
    grounding (to fill banking/insurer/sector KPIs not on Yahoo Finance + competitive stance).
    """
    news = fetch_google_news_rss(f'"{peer_name}" OR "{peer_symbol}" NSE quarterly results', max_items=4)
    intel: Dict[str, Any] = {"recent_developments": news, "sources": [n["url"] for n in news if n.get("url")][:3]}

    if not (use_llm and gemini_enabled() and os.environ.get("GEMINI_API_KEY")):
        return intel

    kpi_hint = (
        "net_interest_income (₹ crore), nim_pct, gross_npa_pct, net_npa_pct, crar_pct, casa_ratio_pct, "
        "advances (₹ crore), deposits (₹ crore), pat_cr (₹ crore)"
        if template in ("bank", "nbfc")
        else "net_premium_cr (₹ crore), pat_cr (₹ crore), vnb_margin_pct, solvency_ratio"
        if template == "insurer"
        else "revenue_cr (₹ crore), pat_cr (₹ crore), ebitda_margin_pct, net_margin_pct"
    )
    q_lbl = latest_period.label if latest_period else "latest reported quarter"
    target_co = config.get_company(target_symbol)
    target_name = target_co.name if target_co else target_symbol

    prompt = f"""\
Search online financial results and investor releases for {peer_name} (NSE: {peer_symbol}, industry: {industry}).
Retrieve verified consolidated (or bank standalone where standard) metrics for:
1) Latest fiscal year {fy_label(latest_fy)} (or latest completed FY)
2) Recent quarter ({q_lbl}, plus the preceding 2-3 quarters if reported)
Metrics needed (all INR amounts in ₹ crore, percentages as numbers like 1.24 for 1.24%): {kpi_hint}.
Also summarize how {peer_symbol} compares competitively against {target_name} ({target_symbol}) on growth, margins/asset quality, and management tone (-1.0 cautious to +1.0 confident).

If any figure cannot be verified from search results, use null rather than guessing.
Return STRICT JSON only:
{{
  "annual_kpis": {{
    "<fy_end_int_as_str>": {{
      "net_interest_income": <number|null>,
      "nim_pct": <number|null>,
      "gross_npa_pct": <number|null>,
      "net_npa_pct": <number|null>,
      "capital_adequacy_ratio_pct": <number|null>,
      "casa_ratio_pct": <number|null>,
      "advances": <number|null>,
      "deposits": <number|null>,
      "net_income": <number|null>,
      "revenue": <number|null>,
      "vnb_margin_pct": <number|null>,
      "solvency_ratio": <number|null>
    }}
  }},
  "quarterly_kpis": [
    {{
      "period_label": "<e.g. Q2 FY2026-27 or Q1 FY2026-27>",
      "revenue": <number|null>,
      "net_interest_income": <number|null>,
      "net_income": <number|null>,
      "top_line_yoy_pct": <number|null>,
      "core_profit_yoy_pct": <number|null>,
      "nim_pct": <number|null>,
      "gross_npa_pct": <number|null>,
      "capital_adequacy_ratio_pct": <number|null>,
      "tone_score": <number -1 to +1|null>,
      "tone_summary": "<1 concise sentence on management tone & results>"
    }}
  ],
  "competitive_summary": "<2 concise factual sentences comparing {peer_symbol} vs {target_symbol}>"
}}"""
    res = _gemini_grounded(prompt, label=f"{peer_symbol} online KPIs")
    data = res["data"]
    if res["sources"]:
        intel["sources"].extend(res["sources"][:5])
    if data:
        intel["annual_kpis"] = data.get("annual_kpis") or {}
        intel["quarterly_kpis"] = data.get("quarterly_kpis") or []
        if data.get("competitive_summary"):
            intel["competitive_summary"] = str(data["competitive_summary"]).strip()
    intel["sources"] = list(dict.fromkeys(intel["sources"]))
    return intel


def _merge_intel(peer_bundle: Dict[str, Any], intel: Dict[str, Any], template: str) -> None:
    """Overlay verified online KPIs & competitive summary onto Yahoo Finance baseline without overwriting."""
    annual = peer_bundle.setdefault("annual_metrics", {})
    for yr_key, kpis in (intel.get("annual_kpis") or {}).items():
        if not isinstance(kpis, dict):
            continue
        yr_str = str(yr_key).strip()
        if not yr_str.isdigit():
            continue
        target = annual.setdefault(yr_str, {"year": int(yr_str), "fy_label": fy_label(int(yr_str))})
        for fld, val in kpis.items():
            f = _fnum(val)
            if f is not None and target.get(fld) is None:
                target[fld] = f
        if target.get("source") and "Google Search" not in target["source"]:
            target["source"] += " + Web Search"
        elif not target.get("source"):
            target["source"] = "Web Search"

    q_list = peer_bundle.setdefault("quarterly_metrics", [])
    q_by_lbl = {r.get("label", "").lower(): r for r in q_list}
    for item in intel.get("quarterly_kpis") or []:
        if not isinstance(item, dict):
            continue
        lbl = str(item.get("period_label") or "").strip().lower()
        row = q_by_lbl.get(lbl)
        if not row:
            # Try parsing "Q2 FY2026-27" -> FY2027Q2
            from ..common.fiscal import parse_period
            p = parse_period(item.get("period_label") or "")
            if p and p.is_quarter:
                row = next((r for r in q_list if r.get("period") == p.key), None)
                if not row:
                    row = {"period": p.key, "fy_end": p.fy_end, "quarter": p.quarter, "label": p.label}
                    q_list.append(row)
        if not row:
            continue
        for fld in ("revenue", "net_interest_income", "net_income", "top_line_yoy_pct", "core_profit_yoy_pct",
                    "nim_pct", "gross_npa_pct", "capital_adequacy_ratio_pct", "tone_score"):
            f = _fnum(item.get(fld))
            if f is not None and row.get(fld) is None:
                row[fld] = f
        if item.get("tone_summary") and not row.get("tone_summary"):
            row["tone_summary"] = str(item["tone_summary"]).strip()
        row["source"] = (row.get("source") + " + Web Search") if row.get("source") and "Web Search" not in row.get("source", "") else (row.get("source") or "Web Search")

    if intel.get("competitive_summary"):
        peer_bundle["competitive_summary"] = intel["competitive_summary"]
    peer_bundle["recent_developments"] = intel.get("recent_developments") or []
    peer_bundle["sources"] = list(dict.fromkeys((peer_bundle.get("sources") or []) + (intel.get("sources") or [])))


def _default_competitive_summary(peer: Dict[str, Any], template: str) -> str:
    """Data-grounded fallback comparison summary from Yahoo Finance & RSS when LLM search is unavailable."""
    md = peer.get("market_data") or {}
    ann = peer.get("annual_metrics") or {}
    parts: List[str] = []
    stats = []
    if md.get("market_cap_cr") is not None:
        stats.append(f"market cap ₹{md['market_cap_cr']:,.0f} cr")
    if md.get("trailing_pe") is not None:
        stats.append(f"P/E {md['trailing_pe']:.1f}x")
    if md.get("price_to_book") is not None:
        stats.append(f"P/B {md['price_to_book']:.2f}x")
    if md.get("roe_pct") is not None:
        stats.append(f"ROE {md['roe_pct']:.1f}%")
    if stats:
        parts.append("Valuation & profitability: " + ", ".join(stats) + ".")
    if ann:
        ly = max(ann, key=int)
        ar = ann[ly]
        top_lbl, top_v = ("NII", ar.get("net_interest_income")) if template == "bank" and ar.get("net_interest_income") else ("Revenue", ar.get("revenue"))
        fy_s = ar.get("fy_label") or fy_label(int(ly))
        line = []
        if top_v is not None:
            line.append(f"{top_lbl} ₹{top_v:,.0f} cr" + (f" ({ar['revenue_yoy_pct']:+.1f}% YoY)" if ar.get("revenue_yoy_pct") is not None else ""))
        if ar.get("net_income") is not None:
            line.append(f"PAT ₹{ar['net_income']:,.0f} cr" + (f" ({ar['net_income_yoy_pct']:+.1f}% YoY)" if ar.get("net_income_yoy_pct") is not None else ""))
        if line:
            parts.append(f"{fy_s}: " + ", ".join(line) + ".")
    return " ".join(parts)


def sync_peer_data(
    symbol: str,
    max_peers: int = 5,
    periods: Optional[List[Period]] = None,
    latest_fy: int = 2026,
    refresh: bool = False,
    use_online: bool = True,
    use_llm: bool = True,
    peers_dir: Optional[Path] = None,
    prices_dir: Optional[Path] = None,
    verbose: bool = True,
) -> Dict[str, Any]:
    """
    Discover peers & direct competition for `symbol`, download online data for each peer,
    save to data/peers/<SYMBOL>_peers.json, and return the cached payload.
    """
    existing = None if refresh else load_peer_cache(symbol, peers_dir)
    if existing and existing.get("peers") and not refresh:
        return existing

    say = print if verbose else (lambda *a, **k: None)
    selection = discover_peers_and_competitors(symbol, max_peers=max_peers, use_online=use_online, use_llm=use_llm)
    say(f"Peers & competition for {symbol} ({selection['industry']}): "
        + ", ".join(f"{p['symbol']} [{p['relation']}]" for p in selection["peers"]))

    comp = config.get_company(symbol)
    template = comp.template if comp else "corporate"
    target_periods = periods
    if target_periods is None:
        from ..quarterly import views
        lp = views.latest_period_with_tone(symbol) or prev_quarter(quarter_of(date.today()))
        target_periods = []
        cur = lp
        for _ in range(8):
            target_periods.append(cur)
            cur = prev_quarter(cur)
        target_periods = list(reversed(target_periods))
    latest_p = max(target_periods) if target_periods else None

    enriched_peers: List[Dict[str, Any]] = []
    for peer in selection["peers"]:
        psym = peer["symbol"]
        if use_online:
            say(f"  Fetching online data for {psym} ({peer['name']}) ...")
            yf_data = fetch_yahoo_peer(
                psym,
                template=config.template_for(psym) if config.get_company(psym) else template,
                periods=target_periods,
                fetch_prices=True,
                prices_dir=prices_dir,
            )
            intel = search_online_peer_intel(
                symbol,
                psym,
                peer["name"],
                template=template,
                industry=selection["industry"],
                latest_fy=latest_fy,
                latest_period=latest_p,
                use_llm=use_llm,
            )
            _merge_intel(yf_data, intel, template)
            entry = {**peer, **yf_data, "updated_at": datetime.now().isoformat(timespec="seconds")}
            if not entry.get("competitive_summary"):
                entry["competitive_summary"] = _default_competitive_summary(entry, template)
        else:
            # Offline cache of price series only
            off = {"market_data": {}, "annual_metrics": {}, "quarterly_metrics": [], "sources": ["local cache"]}
            if target_periods:
                ser, _ = px.load_series(psym, prices_dir=prices_dir)
                if ser:
                    today = date.today()
                    for p in target_periods:
                        qp = px.quarter_price(ser, p, today=today)
                        if qp.return_pct is not None:
                            off["quarterly_metrics"].append({
                                "period": p.key, "fy_end": p.fy_end, "quarter": p.quarter,
                                "label": p.label, "return_pct": qp.return_pct, "source": "local price cache",
                            })
            entry = {**peer, **off, "updated_at": datetime.now().isoformat(timespec="seconds")}
        enriched_peers.append(entry)

    payload = {
        **selection,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "peers": enriched_peers,
    }
    save_peer_cache(symbol, payload, peers_dir)
    return payload


# ── SQLite knowledge base persistence ─────────────────────────────────────────

def load_into_db(conn: sqlite3.Connection, peers_dir: Optional[Path] = None) -> int:
    """Load every cached data/peers/*_peers.json into peer_competitors, peer_financials & peer_quarterly."""
    for tbl in ("peer_competitors", "peer_financials", "peer_quarterly"):
        conn.execute(f"DROP TABLE IF EXISTS {tbl}")
    conn.executescript(PEER_DDL)
    root = Path(peers_dir) if peers_dir else config.PEERS_DIR
    if not root.exists():
        conn.commit()
        return 0

    n_rows = 0
    for path in sorted(root.glob("*_peers.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        target = doc.get("company")
        if not target:
            continue
        for idx, peer in enumerate(doc.get("peers") or []):
            psym = peer.get("symbol")
            if not psym:
                continue
            md = peer.get("market_data") or {}
            conn.execute(
                "INSERT OR REPLACE INTO peer_competitors(target_company, peer_symbol, peer_name, relation, "
                "priority_order, industry, sector, in_universe, rationale, market_cap_cr, current_price, "
                "trailing_pe, price_to_book, roe_pct, roa_pct, competitive_summary, recent_developments, "
                "sources, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    target, psym, peer.get("name"), peer.get("relation"), idx,
                    peer.get("industry") or doc.get("industry"), md.get("sector") or doc.get("sector"),
                    1 if peer.get("in_universe") else 0, peer.get("rationale"),
                    md.get("market_cap_cr"), md.get("current_price"), md.get("trailing_pe"),
                    md.get("price_to_book"), md.get("roe_pct"), md.get("roa_pct"),
                    peer.get("competitive_summary"),
                    json.dumps(peer.get("recent_developments") or [], ensure_ascii=False),
                    json.dumps(peer.get("sources") or [], ensure_ascii=False),
                    peer.get("updated_at") or doc.get("updated_at"),
                ),
            )
            n_rows += 1

            for yr_key, row in (peer.get("annual_metrics") or {}).items():
                yr = int(row.get("year") or yr_key)
                conn.execute(
                    "INSERT OR REPLACE INTO peer_financials(peer_symbol, year, fy_label, revenue, "
                    "net_interest_income, interest_earned, interest_expended, operating_income, operating_profit, "
                    "ebitda, profit_before_tax, net_income, total_assets, total_equity, total_debt, advances, "
                    "deposits, net_margin_pct, operating_margin_pct, gross_npa_pct, net_npa_pct, "
                    "capital_adequacy_ratio_pct, casa_ratio_pct, nim_pct, vnb_margin_pct, solvency_ratio, "
                    "roe_pct, roa_pct, revenue_yoy_pct, net_income_yoy_pct, source) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        psym, yr, row.get("fy_label") or fy_label(yr),
                        row.get("revenue"), row.get("net_interest_income"), row.get("interest_earned"),
                        row.get("interest_expended"), row.get("operating_income"), row.get("operating_profit"),
                        row.get("ebitda"), row.get("profit_before_tax"), row.get("net_income"),
                        row.get("total_assets"), row.get("total_equity"), row.get("total_debt"),
                        row.get("advances"), row.get("deposits"), row.get("net_margin_pct"),
                        row.get("operating_margin_pct"), row.get("gross_npa_pct"), row.get("net_npa_pct"),
                        row.get("capital_adequacy_ratio_pct"), row.get("casa_ratio_pct"), row.get("nim_pct"),
                        row.get("vnb_margin_pct"), row.get("solvency_ratio"), row.get("roe_pct"),
                        row.get("roa_pct"), row.get("revenue_yoy_pct"), row.get("net_income_yoy_pct"),
                        row.get("source"),
                    ),
                )

            for q in peer.get("quarterly_metrics") or []:
                pkey = q.get("period")
                if not pkey:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO peer_quarterly(peer_symbol, period, fy_end, quarter, label, "
                    "revenue, net_interest_income, profit_before_tax, net_income, top_line_yoy_pct, "
                    "core_profit_yoy_pct, net_margin_pct, nim_pct, gross_npa_pct, "
                    "capital_adequacy_ratio_pct, return_pct, tone_score, tone_summary, source) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        psym, pkey, q.get("fy_end"), q.get("quarter"), q.get("label"),
                        q.get("revenue"), q.get("net_interest_income"), q.get("profit_before_tax"),
                        q.get("net_income"), q.get("top_line_yoy_pct"), q.get("core_profit_yoy_pct"),
                        q.get("net_margin_pct"), q.get("nim_pct"), q.get("gross_npa_pct"),
                        q.get("capital_adequacy_ratio_pct"), q.get("return_pct"),
                        q.get("tone_score"), q.get("tone_summary"), q.get("source"),
                    ),
                )
    conn.commit()
    return n_rows
