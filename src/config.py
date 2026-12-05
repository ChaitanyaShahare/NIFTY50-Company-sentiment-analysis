"""
Project configuration: paths, model names, the NIFTY 50 universe and
macro benchmarks.

Every path is relative to the repository root unless FINSENT_DATA_DIR is set.
Nothing in the codebase should hard-code an absolute path; import from here.
"""
from __future__ import annotations

import csv
import os
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

# ── Paths ─────────────────────────────────────────────────────────────────────

ROOT_DIR = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT_DIR / "config"
DATA_DIR = Path(os.getenv("FINSENT_DATA_DIR", ROOT_DIR / "data")).resolve()

REPORTS_DIR = DATA_DIR / "reports"                 # source PDFs: <SYMBOL>/FY<yyyy>_<doctype>.pdf
EXTRACTED_DIR = DATA_DIR / "extracted"
TEXT_DIR = EXTRACTED_DIR / "text"
SECTIONS_DIR = EXTRACTED_DIR / "sections"
CSV_DIR = EXTRACTED_DIR / "csv"
FINANCIAL_DIR = DATA_DIR / "financial"
RECORDS_DIR = FINANCIAL_DIR / "records"
CACHE_DIR = FINANCIAL_DIR / "cache"
KNOWLEDGE_DIR = DATA_DIR / "knowledge"
DB_PATH = KNOWLEDGE_DIR / "knowledge.db"
CHARTS_DIR = KNOWLEDGE_DIR / "charts"
PRICES_DIR = DATA_DIR / "prices"                   # <SYMBOL>.csv you export (wins) + yahoo/ cache
QUARTERLY_DIR = DATA_DIR / "quarterly"
QUARTERLY_RECORDS_DIR = QUARTERLY_DIR / "records"  # <SYMBOL>_FY<yyyy>Q<n>.json, append-only history
QUARTERLY_XBRL_DIR = QUARTERLY_DIR / "xbrl"        # <SYMBOL>/FY<yyyy>Q<n>_results_xbrl_<basis>.xml (NSE filings)
QUARTERLY_FINANCIALS_DIR = QUARTERLY_DIR / "financials"  # <SYMBOL>_FY<yyyy>Q<n>.json, figures read from XBRL
OUTPUT_DIR = DATA_DIR / "output"
PEERS_DIR = DATA_DIR / "peers"                     # <SYMBOL>_peers.json (discovered industry peers & online data)
# Drop folder for one company's quarterly documents: inbox/<SYMBOL>/ (see inbox/README.md)
INBOX_DIR = Path(os.getenv("FINSENT_INBOX_DIR", ROOT_DIR / "inbox")).resolve()
AGENT_OUTPUT_DIR = OUTPUT_DIR / "agent_runs"
REPORTS_OUT_DIR = OUTPUT_DIR / "reports"

UNIVERSE_CSV = CONFIG_DIR / "nifty50.csv"
# Any other listed Indian company you want to analyse: same columns as nifty50.csv (see the README,
# "Extending to any listed Indian company").  Merged into the universe; NIFTY 50 rows win on a clash.
EXTRA_COMPANIES_CSV = CONFIG_DIR / "companies_extra.csv"
MANIFEST_CSV = CONFIG_DIR / "filings_manifest.csv"
BENCHMARK_DIR = CONFIG_DIR / "benchmarks"

# ── Models (override via environment) ─────────────────────────────────────────

# Defaults checked against provider APIs; IDs are retired over time, so
# override in .env when one stops working (a 404 disables Gemini for the run).
GEMINI_FAST_MODEL = os.getenv("GEMINI_FAST_MODEL", "gemini-3.5-flash")
GEMINI_AGENT_MODEL = os.getenv("GEMINI_AGENT_MODEL", "gemini-3.5-pro")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")

# ── Reporting conventions ─────────────────────────────────────────────────────

CURRENCY = "INR"
BASE_UNIT = "crores"          # every monetary value in the knowledge base is ₹ crore
PRIMARY_BASIS = "consolidated"
DEFAULT_FY_RANGE = (2023, 2026)   # FY2022-23 … FY2025-26 (fiscal years named by end year)

TEMPLATES = ("corporate", "bank", "nbfc", "insurer")


# ── Universe ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Company:
    symbol: str
    name: str
    reporting_entity: str
    sector: str
    template: str
    peer_group: str
    kpi_pack: str
    date_added: str = ""
    isin: str = ""
    notes: str = ""
    aliases: tuple = field(default_factory=tuple)
    in_nifty50: bool = True          # False for a company added in config/companies_extra.csv

    @property
    def display(self) -> str:
        return f"{self.name} ({self.symbol})"


def _aliases(row: Dict[str, str]) -> tuple:
    names = {row["symbol"], row["company_name"], row["reporting_entity"]}
    stripped = row["reporting_entity"].replace(" Ltd", "").replace(" Limited", "")
    names.add(stripped)
    return tuple(sorted(n.lower() for n in names if n))


def _read_companies(src: Path, in_nifty50: bool) -> Dict[str, Company]:
    out: Dict[str, Company] = {}
    with open(src, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if not (row.get("symbol") or "").strip():
                continue
            row = {k: (v or "").strip() for k, v in row.items() if k}
            out[row["symbol"]] = Company(
                symbol=row["symbol"],
                name=row["company_name"],
                reporting_entity=row["reporting_entity"],
                sector=row["sector"],
                template=row["template"],
                peer_group=row["peer_group"],
                kpi_pack=row["kpi_pack"],
                date_added=row.get("date_added", ""),
                isin=row.get("isin", ""),
                notes=row.get("notes", ""),
                aliases=_aliases(row),
                in_nifty50=in_nifty50,
            )
    return out


@lru_cache(maxsize=4)
def load_universe(path: Optional[Path] = None, include_extra: bool = True) -> Dict[str, Company]:
    """{symbol: Company} for every row of config/nifty50.csv, plus (unless `include_extra` is False or an
    explicit `path` is given) the companies in config/companies_extra.csv."""
    out = _read_companies(Path(path) if path else UNIVERSE_CSV, in_nifty50=True)
    if include_extra and not path and EXTRA_COMPANIES_CSV.exists():
        for sym, c in _read_companies(EXTRA_COMPANIES_CSV, in_nifty50=False).items():
            if c.template not in TEMPLATES:
                raise ValueError(f"{EXTRA_COMPANIES_CSV.name}: {sym} has template {c.template!r}; "
                                 f"use one of {', '.join(TEMPLATES)}")
            out.setdefault(sym, c)
    return out


def nifty50_symbols() -> List[str]:
    """The index constituents only (config/nifty50.csv), without added companies."""
    return sorted(load_universe(include_extra=False))


def all_symbols() -> List[str]:
    return sorted(load_universe())


def get_company(symbol: str) -> Optional[Company]:
    return load_universe().get(symbol)


def resolve_company(query: str) -> Optional[Company]:
    """Resolve a symbol, short name or legal name (case-insensitive) to a Company."""
    if not query:
        return None
    q = query.strip().lower()
    uni = load_universe()
    if query.strip().upper() in uni:
        return uni[query.strip().upper()]
    for c in uni.values():
        if q in c.aliases:
            return c
    # Prefix / substring match as a last resort (e.g. "tata consultancy")
    hits = [c for c in uni.values() if any(q in a for a in c.aliases)]
    return hits[0] if len(hits) == 1 else None


# Fine-grained Indian industry labels inside broader `peer_group` buckets, plus ordered direct
# industry competitors where peer_group alone mixes distinct business models.
SUB_INDUSTRY: Dict[str, str] = {
    "HDFCBANK": "Private Sector Banks",
    "ICICIBANK": "Private Sector Banks",
    "AXISBANK": "Private Sector Banks",
    "KOTAKBANK": "Private Sector Banks",
    "SBIN": "Public Sector Banks",
    "BAJFINANCE": "Consumer & Retail NBFCs",
    "SHRIRAMFIN": "Commercial & Vehicle NBFCs",
    "BAJAJFINSV": "Financial Services Holdings",
    "JIOFIN": "Financial Services & Digital Lending",
    "BSE": "Capital Markets & Exchanges",
    "HDFCLIFE": "Life Insurance",
    "SBILIFE": "Life Insurance",
    "TCS": "IT Services & Consulting",
    "INFY": "IT Services & Consulting",
    "HCLTECH": "IT Services & Consulting",
    "TECHM": "IT Services & Consulting",
    "SUNPHARMA": "Pharmaceuticals",
    "CIPLA": "Pharmaceuticals",
    "DRREDDY": "Pharmaceuticals",
    "APOLLOHOSP": "Hospitals & Healthcare Services",
    "MAXHEALTH": "Hospitals & Healthcare Services",
    "HINDUNILVR": "Fast Moving Consumer Goods",
    "ITC": "Fast Moving Consumer Goods",
    "NESTLEIND": "Packaged Foods & Beverages",
    "TATACONSUM": "Packaged Foods & Beverages",
    "ASIANPAINT": "Paints & Coatings",
    "ETERNAL": "Online Food Delivery & Quick Commerce",
    "TITAN": "Jewellery, Watches & Lifestyle",
    "TRENT": "Apparel & Fashion Retail",
    "MARUTI": "Passenger & Utility Vehicles",
    "M&M": "Passenger & Utility Vehicles",
    "TMPV": "Passenger & Utility Vehicles",
    "BAJAJ-AUTO": "Two & Three Wheelers",
    "EICHERMOT": "Two & Three Wheelers",
    "TATASTEEL": "Integrated Steel",
    "JSWSTEEL": "Integrated Steel",
    "HINDALCO": "Aluminium & Non-Ferrous Metals",
    "ADANIENT": "Diversified Infrastructure & Commodities",
    "RELIANCE": "Integrated Oil, Retail & Digital Services",
    "ONGC": "Upstream Oil & Gas",
    "COALINDIA": "Coal & Mining",
    "NTPC": "Power Generation",
    "POWERGRID": "Power Transmission",
    "ULTRACEMCO": "Cement & Building Materials",
    "GRASIM": "Cement, Textiles & Building Materials",
    "LT": "Engineering & Construction",
    "BEL": "Defence & Aerospace Electronics",
    "ADANIPORTS": "Ports & Marine Infrastructure",
    "INDIGO": "Airlines & Aviation",
    "BHARTIARTL": "Telecom Operators",
}

DIRECT_COMPETITORS: Dict[str, tuple] = {
    "HDFCBANK": ("ICICIBANK", "AXISBANK", "KOTAKBANK"),
    "ICICIBANK": ("HDFCBANK", "AXISBANK", "KOTAKBANK"),
    "AXISBANK": ("HDFCBANK", "ICICIBANK", "KOTAKBANK"),
    "KOTAKBANK": ("HDFCBANK", "ICICIBANK", "AXISBANK"),
    "SBIN": ("HDFCBANK", "ICICIBANK", "AXISBANK"),
    "TCS": ("INFY", "HCLTECH", "TECHM"),
    "INFY": ("TCS", "HCLTECH", "TECHM"),
    "HCLTECH": ("TCS", "INFY", "TECHM"),
    "TECHM": ("INFY", "TCS", "HCLTECH"),
    "BAJFINANCE": ("SHRIRAMFIN", "BAJAJFINSV", "JIOFIN"),
    "SBILIFE": ("HDFCLIFE",),
    "HDFCLIFE": ("SBILIFE",),
    "SUNPHARMA": ("CIPLA", "DRREDDY"),
    "ITC": ("HINDUNILVR", "NESTLEIND", "TATACONSUM"),
    "TATASTEEL": ("JSWSTEEL", "HINDALCO", "ADANIENT"),
    "MARUTI": ("M&M", "TMPV", "BAJAJ-AUTO", "EICHERMOT"),
    "ULTRACEMCO": ("GRASIM",),
    "LT": ("BEL",),
    "NTPC": ("POWERGRID",),
    "RELIANCE": ("ONGC", "COALINDIA"),
}


def industry_for(symbol: str) -> str:
    """Fine-grained Indian industry label for `symbol`, falling back to NSE sector."""
    c = get_company(symbol)
    return SUB_INDUSTRY.get(symbol) or (c.sector if c else "")


def sector_peers(symbol: str) -> List[str]:
    """Other configured companies in the same industry / peer group, ordered by direct competitive relevance."""
    uni = load_universe()
    c = uni.get(symbol)
    if not c:
        return []
    priority = [s for s in DIRECT_COMPETITORS.get(symbol, ()) if s in uni and s != symbol]
    ind = industry_for(symbol)
    same_ind = sorted(
        s for s, o in uni.items()
        if s != symbol and s not in priority and o.peer_group == c.peer_group and industry_for(s) == ind
    )
    same_grp = sorted(
        s for s, o in uni.items()
        if s != symbol and s not in priority and s not in same_ind and o.peer_group == c.peer_group
    )
    return priority + same_ind + same_grp


def competition_peers(symbol: str) -> Dict[str, object]:
    """Structured industry peer group & direct competition selection for `symbol`."""
    uni = load_universe()
    c = uni.get(symbol)
    if not c:
        return {"symbol": symbol, "industry": "", "peer_group": "", "direct_competitors": [], "sector_peers": []}
    ind = industry_for(symbol)
    all_peers = sector_peers(symbol)
    explicit = [s for s in DIRECT_COMPETITORS.get(symbol, ()) if s in uni and s != symbol]
    if explicit:
        direct = explicit
    else:
        same_ind = [s for s in all_peers if industry_for(s) == ind]
        direct = same_ind or all_peers
    return {
        "symbol": symbol,
        "industry": ind,
        "peer_group": c.peer_group,
        "direct_competitors": direct,
        "sector_peers": all_peers,
    }


def template_for(symbol: str) -> str:
    c = get_company(symbol)
    return c.template if c else "corporate"


def display_name(symbol: str) -> str:
    c = get_company(symbol)
    return c.name if c else symbol


# ── Benchmarks ────────────────────────────────────────────────────────────────

def _float_or_none(s: str) -> Optional[float]:
    try:
        return float(s) if s not in ("", None) else None
    except ValueError:
        return None


@lru_cache(maxsize=1)
def load_repo_rate_history() -> List[Dict]:
    """Rows: {effective_date: date, repo_rate_pct: float|None, source_url: str}."""
    path = BENCHMARK_DIR / "rbi_repo_rate.csv"
    if not path.exists():
        return []
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            rows.append({
                "effective_date": date.fromisoformat(r["effective_date"]),
                "repo_rate_pct": _float_or_none(r["repo_rate_pct"]),
                "source_url": r.get("source_url", ""),
            })
    return sorted(rows, key=lambda r: r["effective_date"])


def repo_rate_on(day: date) -> Optional[float]:
    """Policy repo rate in force on `day`, or None if the series does not cover it."""
    rate = None
    for r in load_repo_rate_history():
        if r["effective_date"] <= day:
            rate = r["repo_rate_pct"]
        else:
            break
    return rate


@lru_cache(maxsize=1)
def load_nifty_fy_closes() -> Dict[int, Dict]:
    """{fy_end_year: {date, close, tri_close, source_url}} from the benchmark CSV."""
    path = BENCHMARK_DIR / "nifty50_fy_returns.csv"
    if not path.exists():
        return {}
    out: Dict[int, Dict] = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            out[int(r["fy_end_year"])] = {
                "date": r.get("date", ""),
                "close": _float_or_none(r.get("nifty50_close", "")),
                "tri_close": _float_or_none(r.get("nifty50_tri_close", "")),
                "source_url": r.get("source_url", ""),
            }
    return out


def nifty_fy_return_pct(fy_end: int, total_return: bool = False) -> Optional[float]:
    """NIFTY 50 return over the fiscal year ending 31 March `fy_end` (price or TRI)."""
    closes = load_nifty_fy_closes()
    key = "tri_close" if total_return else "close"
    a = closes.get(fy_end - 1, {}).get(key)
    b = closes.get(fy_end, {}).get(key)
    if a and b:
        return round((b / a - 1) * 100, 2)
    return None
