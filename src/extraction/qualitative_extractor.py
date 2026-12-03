"""
Qualitative extractor.
Uses ONE Gemini call per report to extract all qualitative context:
  - Section summaries (mda, risk_factors, business_overview, strategy, directors_report)
  - Key business events
  - Risk themes
  - Strategic priorities

Single-call design keeps API usage to one call per report.
Results are cached on disk — re-runs skip the API entirely.
All generated text passes through name redaction: people are referred to by
role only (e.g. "the Chief Financial Officer").
"""
import json
from pathlib import Path
from typing import Dict, Optional

from .. import config
from ..common.llm import gemini, parse_json
from ..common.fiscal import fy_label
from ..common.redact import redact_names
from .schema import BusinessEvent, CompanyYearRecord, EVENT_TYPES, RISK_THEMES


# ── Combined single-call prompt ───────────────────────────────────────────────

_COMBINED_PROMPT = """\
You are a senior equity research analyst covering Indian listed companies. You are reviewing the
annual report of {company} for {fy} (Indian fiscal year April–March, Ind AS financial statements,
amounts in ₹ crore unless stated).

--- MANAGEMENT DISCUSSION & ANALYSIS (excerpt, {mda_chars} chars) ---
{mda}

--- RISK MANAGEMENT / RISKS AND CONCERNS (excerpt, {risk_chars} chars) ---
{risk}

--- BUSINESS OVERVIEW (excerpt, {biz_chars} chars) ---
{biz}

--- STRATEGY / LEADERSHIP MESSAGE (excerpt, {strategy_chars} chars) ---
{strategy}

--- BOARD'S REPORT (excerpt, {dr_chars} chars) ---
{dr}

Perform ALL of the following in a SINGLE response:

1. SECTION SUMMARIES — 2-4 sentences each, include key numbers (₹ crore, %) and trends.
2. KEY EVENTS — up to 6 significant events: acquisitions, schemes of arrangement / demergers,
   capacity additions, exceptional items, SEBI or tax matters, rating actions, auditor remarks,
   changes in Board or key managerial personnel, revenue or margin changes, etc.
   NEVER name individuals — refer to people only by role (e.g. "the Managing Director & CEO").
3. RISK THEMES — top 3 from: {risk_themes}
4. STRATEGIC PRIORITIES — top 3 as short phrases

Return ONLY valid JSON with this exact structure:
{{
  "section_summaries": {{
    "mda": "...",
    "risk_factors": "...",
    "business_overview": "...",
    "strategy": "...",
    "directors_report": "..."
  }},
  "key_events": [
    {{
      "event_type": "<one of: {event_types}>",
      "description": "<1-2 sentence description with specifics>",
      "section": "<mda | risk_factors | business_overview | strategy | directors_report>",
      "sentiment": "<positive | negative | neutral>",
      "financial_links": ["<revenue | net_income | exceptional_items | total_debt | operating_cash_flow | capex>"]
    }}
  ],
  "risk_themes": ["theme1", "theme2"],
  "strategic_priorities": ["priority1", "priority2", "priority3"]
}}

Omit section summaries for empty sections (use empty string "").
Return ONLY the JSON object. No explanation."""


def _build_combined_prompt(company: str, year: int, sections: Dict[str, str]) -> str:
    mda      = sections.get("mda", "")[:2000]
    risk     = sections.get("risk_factors", "")[:1500]
    biz      = sections.get("business_overview", "")[:1200]
    strategy = sections.get("strategy", "")[:800]
    dr       = sections.get("directors_report", "")[:1500]
    comp     = config.get_company(company)
    return _COMBINED_PROMPT.format(
        company=f"{comp.reporting_entity} (NSE: {company})" if comp else company,
        fy=fy_label(year),
        dr=dr, dr_chars=len(dr),
        mda=mda, mda_chars=len(mda),
        risk=risk, risk_chars=len(risk),
        biz=biz, biz_chars=len(biz),
        strategy=strategy, strategy_chars=len(strategy),
        risk_themes=", ".join(RISK_THEMES),
        event_types=", ".join(EVENT_TYPES),
    )


# ── Cache helpers ─────────────────────────────────────────────────────────────

def _cache_path(cache_dir: Path, company: str, year: int) -> Path:
    slug = f"{company}_{year}".replace(" ", "_").replace("(", "").replace(")", "")
    return cache_dir / f"{slug}_qualitative.json"


def load_cached(cache_dir: Path, company: str, year: int) -> Optional[dict]:
    p = _cache_path(cache_dir, company, year)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def save_cache(cache_dir: Path, company: str, year: int, data: dict):
    cache_dir.mkdir(parents=True, exist_ok=True)
    _cache_path(cache_dir, company, year).write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
    )


# ── Main entry point ──────────────────────────────────────────────────────────

def extract_qualitative(
    sections: Dict[str, str],
    company: str,
    year: int,
    record: CompanyYearRecord,
    cache_dir: Optional[Path] = None,
) -> None:
    """
    Fill record qualitative fields using ONE Gemini call.
    Results are cached — repeated runs skip the API entirely.
    Modifies record in place.
    """
    # Load from cache if available
    if cache_dir:
        cached = load_cached(cache_dir, company, year)
        if cached:
            _apply_cached(cached, record)
            print(f"  [cache] {company} {year} qualitative loaded from cache", flush=True)
            return

    # Check that there's actually text to summarise
    has_content = any(
        sections.get(s, "").strip()
        for s in ("mda", "risk_factors", "business_overview", "strategy", "directors_report")
    )
    if not has_content:
        return

    print(f"  [Gemini] {company} {year} qualitative (1 call) ...", flush=True)
    prompt = _build_combined_prompt(company, year, sections)

    try:
        data = parse_json(gemini(prompt, json_mode=True, label=f"{company} {year} qualitative"),
                          default=None)
        if not isinstance(data, dict):
            print(f"  [Gemini] {company} {year}: bad JSON response", flush=True)
            return
    except Exception as exc:
        print(f"  [Gemini] {company} {year} failed: {exc}", flush=True)
        return

    _apply_cached(data, record)

    if cache_dir:
        save_cache(cache_dir, company, year, data)


def _apply_cached(data: dict, record: CompanyYearRecord) -> None:
    """Write cached/parsed qualitative data into record."""
    record.section_summaries    = {k: redact_names(v) for k, v in data.get("section_summaries", {}).items()
                                   if isinstance(v, str)}
    record.risk_themes          = [t for t in data.get("risk_themes", []) if isinstance(t, str)]
    record.strategic_priorities = [redact_names(p) for p in data.get("strategic_priorities", [])
                                   if isinstance(p, str)]

    events_raw = data.get("key_events", [])
    record.key_events = [
        BusinessEvent(
            event_type     = e.get("event_type", "other"),
            description    = redact_names(e.get("description", "")),
            section        = e.get("section", "mda"),
            sentiment      = e.get("sentiment", "neutral"),
            financial_links= e.get("financial_links", []),
        )
        for e in events_raw if isinstance(e, dict)
    ]
