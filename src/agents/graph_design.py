"""
LangGraph agent workflow for NIFTY 50 trigger analysis.

State schema and node functions:

    ingestion → processing → analysis → contradiction → risk → trigger → validation → insight
    validation loops back to trigger on failure (max 2 retries).

Figures are in ₹ crore, fiscal years are April–March (2025 = FY2024-25),
peers are the company's NIFTY 50 sector peer group, and macro context comes
from config/benchmarks (NIFTY 50 FY return, RBI repo rate).  Individuals are
never named — Board / KMP changes are described by role.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional

from .. import config
from ..common.fiscal import fy_label
from ..common.llm import agent_call, parse_json
from ..common.redact import redact_names
from ..common.units import format_inr

try:
    from langgraph.graph import StateGraph, END
    _LANGGRAPH_AVAILABLE = True
except ImportError:
    _LANGGRAPH_AVAILABLE = False


# ── Paths & model ─────────────────────────────────────────────────────────────

_DB_PATH = config.DB_PATH
_SECTIONS_DIR = config.SECTIONS_DIR

# ═══════════════════════════════════════════════════════════════════════════════
# STATE SCHEMA
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class AgentState:
    # ── Input ──────────────────────────────────────────────────────────────────
    company: str = ""
    year:    int = 0

    # ── Ingestion output ───────────────────────────────────────────────────────
    financial_record: Dict[str, Any] = field(default_factory=dict)
    section_texts:    Dict[str, str] = field(default_factory=dict)
    metadata_ok:      bool           = False
    ingestion_notes:  List[str]      = field(default_factory=list)

    # ── Processing output ──────────────────────────────────────────────────────
    sections_validated: bool     = False
    processing_notes:   List[str] = field(default_factory=list)

    # ── Analysis output ────────────────────────────────────────────────────────
    trend_flags:        Dict[str, Any]  = field(default_factory=dict)
    financial_changes:  List[str]       = field(default_factory=list)
    evidence_sentences: List[Dict]      = field(default_factory=list)
    peer_benchmarks:    Dict[str, Any]  = field(default_factory=dict)   # vs NIFTY 50 sector peers
    contradictions:     List[Dict]      = field(default_factory=list)
    risk_flags:         List[Dict]      = field(default_factory=list)

    # ── Trigger output ─────────────────────────────────────────────────────────
    trigger_explanations: List[Dict[str, str]] = field(default_factory=list)
    retry_count: int = 0

    # ── Validation output ──────────────────────────────────────────────────────
    validation_passed: bool      = False
    validation_issues: List[str] = field(default_factory=list)

    # ── Insight output ─────────────────────────────────────────────────────────
    final_summary:   str       = ""
    insight_bullets: List[str] = field(default_factory=list)
    report_ready:    bool      = False

    # ── Control ────────────────────────────────────────────────────────────────
    error:    Optional[str] = None
    messages: List[str]     = field(default_factory=list)


# ═══════════════════════════════════════════════════════════════════════════════
# NODES
# ═══════════════════════════════════════════════════════════════════════════════

def ingestion_node(state: AgentState) -> dict:
    """
    Reads:   state.company, state.year
    Writes:  financial_record, section_texts, metadata_ok, ingestion_notes
    Source:  SQLite knowledge base (financials/events/nlp_data/trend_flags)
             + raw section JSON from data/extracted/sections/
    """
    import sqlite3

    company, year = state.company, state.year
    notes: List[str] = []
    financial_record: Dict[str, Any] = {}
    section_texts: Dict[str, str] = {}
    metadata_ok = False

    # ── Knowledge base ────────────────────────────────────────────────────────
    try:
        conn = sqlite3.connect(_DB_PATH)
        conn.row_factory = sqlite3.Row

        row = conn.execute(
            "SELECT * FROM financials WHERE company=? AND year=?", (company, year)
        ).fetchone()

        if row:
            financial_record = dict(row)
            for key in ("section_summaries", "risk_themes", "strategic_priorities",
                        "missing_values", "validation_flags"):
                val = financial_record.get(key)
                if val:
                    try:
                        financial_record[key] = json.loads(val)
                    except Exception:
                        pass

            events = conn.execute(
                "SELECT event_type, description, section, sentiment, financial_links"
                "  FROM events WHERE company=? AND year=?", (company, year)
            ).fetchall()
            financial_record["key_events"] = [dict(e) for e in events]

            signals = conn.execute(
                "SELECT signal_type, description, evidence, section, page, amount_cr, value_pct,"
                " direction, severity, agency FROM india_signals WHERE company=? AND year=?",
                (company, year)).fetchall()
            financial_record["india_signals"] = [dict(s) for s in signals]

            # Quarterly signals (tone, gaps, topics, growth) for the fiscal year's quarters, when loaded
            try:
                qf = conn.execute(
                    "SELECT period, quarter, flag, label, severity, detail FROM quarterly_flags"
                    " WHERE company=? AND fy_end=? ORDER BY period", (company, year)).fetchall()
                financial_record["quarterly_flags"] = [dict(r) for r in qf]
            except sqlite3.OperationalError:          # table not built yet
                financial_record["quarterly_flags"] = []

            nlp_row = conn.execute(
                "SELECT * FROM nlp_data WHERE company=? AND year=?", (company, year)
            ).fetchone()
            if nlp_row:
                nlp = dict(nlp_row)
                for key in ("top_positive", "top_negative", "entities", "evidence"):
                    if nlp.get(key):
                        try:
                            nlp[key] = json.loads(nlp[key])
                        except Exception:
                            pass
                financial_record["nlp_data"] = nlp

            trend_row = conn.execute(
                "SELECT * FROM trend_flags WHERE company=? AND year=?", (company, year)
            ).fetchone()
            if trend_row:
                tf = dict(trend_row)
                if tf.get("trigger_reasons"):
                    try:
                        tf["trigger_reasons"] = json.loads(tf["trigger_reasons"])
                    except Exception:
                        pass
                financial_record["trend_flags"] = tf

            financial_record["fy_label"] = financial_record.get("fy_label") or fy_label(year)
            financial_record["benchmarks"] = {
                "nifty50_fy_return_pct": config.nifty_fy_return_pct(year),
                "repo_rate_fy_end_pct": config.repo_rate_on(__import__("datetime").date(year, 3, 31)),
            }
            metadata_ok = True
        else:
            notes.append(f"No financial record in DB for {company} {year}")

        conn.close()
    except Exception as exc:
        notes.append(f"DB load error: {exc}")

    # ── Section texts from raw JSON ───────────────────────────────────────────
    slug = f"{company}_{year}"
    json_path = _SECTIONS_DIR / f"{slug}.json"
    if json_path.exists():
        try:
            raw = json.loads(json_path.read_text(encoding="utf-8"))
            for k, v in raw.get("sections", {}).items():
                if k != "preamble":
                    section_texts[k] = v.get("text", "")
        except Exception as exc:
            notes.append(f"Section JSON error: {exc}")
    else:
        notes.append(f"Section JSON not found: {json_path.name}")

    return {
        "financial_record": financial_record,
        "section_texts":    section_texts,
        "metadata_ok":      metadata_ok,
        "ingestion_notes":  notes,
    }


def processing_node(state: AgentState) -> dict:
    """
    Reads:   state.section_texts, state.metadata_ok
    Writes:  sections_validated, processing_notes
    """
    notes: List[str] = []
    sections = state.section_texts

    for sec in ("financial_statements", "mda"):
        if len(sections.get(sec, "")) < 200:
            notes.append(
                f"CRITICAL: '{sec}' missing or too short ({len(sections.get(sec,''))} chars)"
            )

    for sec in ("risk_factors", "business_overview", "directors_report"):
        if not sections.get(sec, "").strip():
            notes.append(f"Optional section '{sec}' is empty")

    if not state.metadata_ok:
        notes.append("Financial record not loaded from knowledge base")

    validated = state.metadata_ok and not any("CRITICAL" in n for n in notes)

    return {
        "sections_validated": validated,
        "processing_notes":   notes,
    }


def analysis_node(state: AgentState) -> dict:
    """
    Reads:   state.financial_record, state.section_texts
    Writes:  trend_flags, financial_changes, evidence_sentences
    No LLM — pure Python + Sentence-BERT.
    """
    tf = state.financial_record.get("trend_flags", {})

    # Plain-language financial change descriptions from trigger_reasons
    financial_changes: List[str] = []
    trigger_reasons = tf.get("trigger_reasons", [])
    if isinstance(trigger_reasons, list):
        financial_changes = trigger_reasons
    elif isinstance(trigger_reasons, str):
        try:
            financial_changes = json.loads(trigger_reasons)
        except Exception:
            pass

    # Fallback: derive from raw YoY pct fields when trigger_reasons is absent
    if not financial_changes:
        for field_name, label in [
            ("revenue_yoy_pct",             "Revenue from operations"),
            ("net_income_yoy_pct",          "PAT"),
            ("operating_income_yoy_pct",    "EBIT"),
            ("total_debt_yoy_pct",          "Borrowings"),
            ("operating_cash_flow_yoy_pct", "Operating cash flow"),
        ]:
            val = tf.get(field_name)
            if val is not None and abs(val) >= 20:
                direction = "increased" if val > 0 else "decreased"
                financial_changes.append(f"{label} {direction} {abs(val):.1f}% YoY")

    # Quarterly signals for the year's quarters (src/quarterly/flags.py), beside the annual YoY triggers
    for qf in state.financial_record.get("quarterly_flags") or []:
        financial_changes.append(f"Q{qf['quarter']} {qf['period'][:6]} quarterly signal — {qf['label']}: "
                                 f"{qf['detail']}")

    # ── Evidence: Sentence-BERT matching, top 5 passages per section
    evidence_sentences: List[Dict] = []
    SEARCH_SECTIONS = [
        ("mda",                           "Management Discussion & Analysis"),
        ("directors_report",              "Board's Report"),
        ("business_overview",             "Business Overview"),
        ("strategy",                      "Strategy"),
        ("risk_factors",                  "Risk Management"),
        ("notes_to_financial_statements", "Notes to Consolidated Financial Statements"),
        ("financial_statements",          "Consolidated Financial Statements"),
    ]
    if financial_changes:
        try:
            from ..extraction.nlp_extractor import match_evidence
            seen_texts: set = set()
            for sec_key, sec_label in SEARCH_SECTIONS:
                sec_text = state.section_texts.get(sec_key, "").strip()
                if len(sec_text) < 200:
                    continue
                sec_matches = match_evidence(
                    financial_changes, sec_text, top_k=5, min_score=0.12
                )
                for item in sec_matches:
                    deduped = []
                    for m in item.get("matches", []):
                        if m["text"] not in seen_texts:
                            seen_texts.add(m["text"])
                            deduped.append({**m, "section": sec_label})
                    if deduped:
                        texts = [d["text"][:200] for d in deduped[:5]]
                        evidence_sentences.append({
                            "query":        item["query"],
                            "matches":      deduped,
                            "passage_count": len(deduped),
                            "passages_raw": texts,
                        })
        except Exception:
            pass

    # ── Peer benchmarking — NIFTY 50 sector peers; whole index when < 3 peers have data
    peer_benchmarks: Dict[str, Any] = {}
    template = config.template_for(state.company)
    if template in ("bank", "nbfc"):
        BENCH_METRICS = [("net_income", "PAT"), ("net_interest_income", "Net Interest Income"),
                         ("gross_npa_pct", "Gross NPA %"), ("capital_adequacy_ratio_pct", "CRAR %"),
                         ("nim_pct", "NIM %"), ("total_assets", "Total Assets")]
    elif template == "insurer":
        BENCH_METRICS = [("net_premium", "Net Premium"), ("net_income", "PAT"),
                         ("vnb_margin_pct", "VNB Margin %"), ("solvency_ratio", "Solvency Ratio")]
    else:
        BENCH_METRICS = [("revenue", "Revenue from operations"), ("net_income", "PAT"),
                         ("net_margin_pct", "Net Margin %"), ("operating_margin_pct", "EBIT Margin %"),
                         ("free_cash_flow", "Free Cash Flow"), ("total_debt", "Borrowings")]
    try:
        import sqlite3, math
        conn_b = sqlite3.connect(_DB_PATH)
        conn_b.row_factory = sqlite3.Row
        cols_sql = ", ".join(m for m, _ in BENCH_METRICS)
        all_rows = [dict(r) for r in conn_b.execute(
            f"SELECT company, {cols_sql} FROM financials WHERE year=?", (state.year,)
        ).fetchall()]
        # Merge online-fetched industry peers & competitors (when local annual filings are absent)
        try:
            comp_syms = set(config.sector_peers(state.company)) | {
                r["peer_symbol"] for r in conn_b.execute(
                    "SELECT peer_symbol FROM peer_competitors WHERE target_company=?", (state.company,)
                ).fetchall()
            }
            have = {r["company"] for r in all_rows}
            p_rows = conn_b.execute(
                "SELECT peer_symbol AS company, " + ", ".join(m for m, _ in BENCH_METRICS) +
                " FROM peer_financials WHERE year=?", (state.year,)
            ).fetchall()
            for r in p_rows:
                if r["company"] in comp_syms and r["company"] not in have:
                    all_rows.append(dict(r))
                    have.add(r["company"])
        except sqlite3.OperationalError:
            comp_syms = set(config.sector_peers(state.company))
        conn_b.close()
        peers = comp_syms | {state.company}
        sector_rows = [r for r in all_rows if r["company"] in peers]
        peer_scope = "industry peers & competitors" if len(sector_rows) >= 2 else "NIFTY 50 constituents"
        peer_rows = sector_rows if len(sector_rows) >= 2 else all_rows

        for field_key, field_label in BENCH_METRICS:
            vals = []
            for row in peer_rows:
                v = row[field_key]
                if v is not None:
                    try:
                        fv = float(v)
                        if not math.isnan(fv):
                            vals.append((row["company"], fv))
                    except (TypeError, ValueError):
                        pass
            if len(vals) < 3:
                continue
            nums   = sorted(v for _, v in vals)
            median = nums[len(nums) // 2]
            mean   = sum(nums) / len(nums)
            # This company's value
            own    = next((v for c, v in vals if c == state.company), None)
            if own is None:
                continue
            # Percentile rank (% of companies this company beats)
            rank     = sum(1 for v in nums if v < own)
            pct_rank = round(rank / len(nums) * 100)
            peer_benchmarks[field_key] = {
                "scope":      peer_scope,
                "label":      field_label,
                "own_value":  round(own, 2),
                "peer_median":round(median, 2),
                "peer_mean":  round(mean, 2),
                "peer_count": len(vals),
                "percentile": pct_rank,    # 75 = top quartile
                "vs_median":  round((own - median) / abs(median) * 100, 1) if median != 0 else None,
            }
    except Exception:
        pass

    return {
        "trend_flags":        tf,
        "financial_changes":  financial_changes,
        "evidence_sentences": evidence_sentences,
        "peer_benchmarks":    peer_benchmarks,
    }


_UNIFIED_PROMPT = """\
You are an Indian equity research analyst writing a client note on {company_name} (NSE: {company}), {fy}.
Indian fiscal year: April–March. All amounts are in ₹ crore (1 lakh crore = 1,00,000 crore). Never use $ or USD.
Statements: Ind AS, {basis}.

DETECTED CHANGES (financial and governance / regulatory triggers):
{changes}

EVIDENCE FROM ANNUAL REPORT / BRSR ({passage_count} passages retrieved):
{evidence}

GOVERNANCE & REGULATORY SIGNALS (rule-based, with evidence):
{signals}

PEER BENCHMARKING (vs {peer_count} {peer_scope}, same fiscal year):
{peer_benchmarks}

MARKET & MACRO CONTEXT:
NIFTY 50 price return for {fy}: {nifty_return} | RBI policy repo rate at 31 March: {repo_rate}

KEY EVENTS:
{events}

FINANCIALS (₹ crore):
Revenue from operations={revenue} | PAT={net_income} | Net margin={net_margin}% | Operating cash flow={ocf}
Exceptional items={exceptional} | Contingent liabilities={contingent}

---

WRITING STYLE — short, precise sentences grounded in specific numbers.

BAD (do not write like this):
  "The direct cause of revenue growth was higher volumes, which resulted in increased revenues."
  "It is worth noting that profitability improved substantially due to operational leverage."

GOOD (write like this — illustrative only, not about this company):
  "Revenue from operations rose 18% to ₹42,310 crore as two new plants ran at full utilisation for the first time."
  "PAT fell 31% to ₹2,140 crore after a ₹1,050 crore exceptional impairment on the overseas subsidiary."
  "Contingent liabilities on disputed GST and income-tax demands climbed to ₹3,900 crore, 14% of net worth."
  "EBIT margin of 21.4% is the second-highest among sector peers, 380 bps above the peer median."

BANNED PHRASES: "it is worth noting", "this resulted in", "significant growth", "showcasing",
  "demonstrating", "underscoring", "this represents", "the company achieved", "highlighting", "testament to"
BANNED SENTENCE OPENINGS: "This", "These", "The company", "The results", "Overall"

NEVER name any individual (directors, KMP, auditors' partners, promoters who are natural persons).
Refer to roles instead: "the Managing Director", "the CFO", "an independent director".

---

For each detected change, write one `narrative` paragraph (3-4 sentences):
- Sentence 1: what happened, with the exact numbers (₹ crore, %).
- Sentence 2: the business mechanism that moved the number (cite evidence or a governance signal).
- Sentence 3: context — sector peers, the NIFTY 50 return or the repo-rate cycle, or the history.
- Sentence 4 (optional): one forward-looking sentence if directly supported by evidence.

Return EXACTLY this JSON (no markdown, no preamble):
{{
  "explanations": [
    {{
      "change": "<exact change text from DETECTED CHANGES>",
      "classification": "directly_supported|possible|insufficient_evidence",
      "narrative": "<3-4 sentence paragraph — specific numbers, causal mechanism, context>",
      "direct_cause": "<sentences 1-2 of the narrative>",
      "business_implication": "<sentence 3 of the narrative>",
      "so_what": "<sentence 4 of the narrative, or empty>",
      "peer_context": "<one sentence with the percentile rank and vs-median figure, or empty>",
      "confidence_pct": <integer 0-100>,
      "evidence_strength": "High|Medium|Low",
      "source_section": "<section name from the evidence, or 'Annual Report'>",
      "quote": "<one verbatim sentence copied from the evidence above, or empty string>"
    }}
  ],
  "summary": "<Opening paragraph of a research note on {company_name} {fy}. 3 sentences: the most important story with a number; what drove it; what changed in the investment case.>",
  "bullets": [
    "<One complete sentence per key insight, e.g. 'PAT fell 31% to ₹2,140 crore after a one-off impairment.'>"
  ]
}}

Classification rules:
- directly_supported: evidence explicitly states the cause with specific data
- possible: evidence hints at a plausible cause but does not confirm it
- insufficient_evidence: no relevant evidence found — say so plainly

Confidence: 85-100 multiple passages confirm with figures; 60-84 one strong passage;
35-59 reasonable inference; 10-34 no evidence support.

Hard rules:
- One explanation per change, same order as DETECTED CHANGES
- Each narrative contains at least one specific number
- Never fabricate quotes — use only text from the evidence passages above
- bullets: 3-4 complete sentences
- This is analysis, not investment advice"""


def trigger_node(state: AgentState) -> dict:
    """
    Single LLM call that handles trigger analysis + validation + insight in one shot.
    Reads:   state.financial_changes, state.evidence_sentences, state.financial_record
    Writes:  trigger_explanations, final_summary, insight_bullets, retry_count
    LLM:     Gemini (one call only — saves 2/3 of API credits vs separate nodes)
    """
    changes = state.financial_changes
    if not changes:
        return {"trigger_explanations": [], "retry_count": state.retry_count + 1}

    rec = state.financial_record

    # Evidence — top 5 passages per query with section tags
    evidence_lines = []
    total_passages = 0
    for item in state.evidence_sentences:
        for m in item.get("matches", [])[:5]:
            section = m.get("section", "Annual Report")
            score   = m.get("score", 0)
            evidence_lines.append(
                f'- [{section}] "{m["text"][:220]}"  (relevance: {score:.2f})'
            )
            total_passages += 1

    events_lines = [
        f'- [{ev.get("event_type","other")}] {ev.get("description","")[:120]}'
        for ev in rec.get("key_events", [])[:5]
    ]

    # Peer benchmark lines
    bench = state.peer_benchmarks
    peer_lines = []
    peer_count = 0
    peer_scope = "sector peers"
    for field_key, info in bench.items():
        pct  = info.get("percentile", 0)
        tier = ("Top quartile" if pct >= 75
                else "Above median" if pct >= 50
                else "Below median" if pct >= 25
                else "Bottom quartile")
        vs_med = info.get("vs_median")
        vs_str = f" ({'+' if vs_med and vs_med>0 else ''}{vs_med:.1f}% vs median)" if vs_med is not None else ""
        peer_lines.append(
            f"- {info['label']}: {info['own_value']}  |  "
            f"Peer median: {info['peer_median']}  |  "
            f"{tier} ({pct}th percentile){vs_str}"
        )
        peer_count = info.get("peer_count", 0)
        peer_scope = info.get("scope", peer_scope)

    signal_lines = [
        f'- [{sg.get("signal_type")}] {sg.get("description", "")}'
        + (f' ({format_inr(sg["amount_cr"])})' if sg.get("amount_cr") is not None else "")
        + f' — "{redact_names(str(sg.get("evidence", "")), use_spacy=False)[:200]}"'
        for sg in rec.get("india_signals", [])[:8]
    ]
    bm = rec.get("benchmarks", {}) or {}
    nifty = bm.get("nifty50_fy_return_pct")
    repo = bm.get("repo_rate_fy_end_pct")
    comp = config.get_company(state.company)

    prompt = _UNIFIED_PROMPT.format(
        company         = state.company,
        company_name    = comp.name if comp else state.company,
        fy              = rec.get("fy_label") or fy_label(state.year),
        basis           = f'{rec.get("basis", "consolidated")} statements',
        changes         = "\n".join(f"- {c}" for c in changes),
        evidence        = "\n".join(evidence_lines) or "(none matched)",
        signals         = "\n".join(signal_lines)   or "(none detected)",
        peer_benchmarks = "\n".join(peer_lines)     or "(not available)",
        peer_count      = peer_count or "N/A",
        peer_scope      = peer_scope,
        passage_count   = total_passages,
        nifty_return    = f"{nifty:+.2f}%" if nifty is not None else "n/a",
        repo_rate       = f"{repo:.2f}%" if repo is not None else "n/a",
        events          = "\n".join(events_lines)   or "(none available)",
        revenue         = format_inr(rec.get("revenue")),
        net_income      = format_inr(rec.get("net_income")),
        net_margin      = rec.get("net_margin_pct", "n/a"),
        ocf             = format_inr(rec.get("operating_cash_flow")),
        exceptional     = format_inr(rec.get("exceptional_items")),
        contingent      = format_inr(rec.get("contingent_liabilities")),
    )

    explanations: List[Dict] = []
    summary = ""
    bullets: List[str] = []

    try:
        raw    = redact_names(agent_call(prompt, max_tokens=1500), use_spacy=False)
        result = parse_json(raw)
        if isinstance(result, dict):
            explanations = result.get("explanations", [])
            summary      = result.get("summary", "")
            bullets      = result.get("bullets", [])
        elif isinstance(result, list):
            explanations = result
    except Exception:
        pass

    # Fallback when JSON parsing fails entirely
    if not explanations:
        ev_matches = [
            m for item in state.evidence_sentences
            for m in item.get("matches", [])[:1]
        ]
        for i, change in enumerate(changes):
            m   = ev_matches[i] if i < len(ev_matches) else {}
            txt = m.get("text", "")[:200]
            explanations.append({
                "change":              change,
                "direct_cause":        txt or f"No direct evidence found for: {change}.",
                "business_implication":"Insufficient annual report evidence to determine underlying driver.",
                "so_what":             "Further analysis required.",
                "peer_context":        "",
                "evidence_theme":      "",
                "classification":      "possible" if txt else "insufficient_evidence",
                "confidence_pct":      35 if txt else 10,
                "evidence_strength":   "Low",
                "source_section":      m.get("section", "Annual Report"),
                "quote":               txt,
            })
        summary = (
            f"{state.company} {fy_label(state.year)}: "
            + "; ".join(changes[:3])
            + ". See individual explanations for details."
        )
        bullets = [f"{c}" for c in changes[:4]]

    return {
        "trigger_explanations": explanations,
        "final_summary":        summary,
        "insight_bullets":      bullets,
        "retry_count":          state.retry_count + 1,
        "messages":             state.messages + [
            f"trigger_node: {len(explanations)} explanations, summary={bool(summary)}"
        ],
    }


_CONTRADICTION_PROMPT = """\
You are auditing evidence passages from the {fy} annual report of {company} (NSE-listed, Ind AS).

EVIDENCE PASSAGES:
{passages}

FINANCIAL SUMMARY (₹ crore):
Revenue from operations={revenue} | PAT={net_income} | Net margin={net_margin}%

Identify contradictions — where the annual report states two things that are logically inconsistent. Examples:
- "Revenue grew 30%" but also "customer demand weakened significantly"
- "Strong cash generation" but also "raised ₹5,000 crore of borrowings to fund working capital"
- "No material litigation" but contingent liabilities for tax disputes doubled
- "Market share gains" but also "revenue declined"

Return EXACTLY this JSON (empty array [] if no contradictions found):
[
  {{
    "statement_a": "<exact or paraphrased quote from evidence, max 150 chars>",
    "statement_b": "<conflicting quote from evidence, max 150 chars>",
    "contradiction_type": "financial|operational|strategic|market",
    "severity": "High|Medium|Low",
    "explanation": "<1 sentence: why these statements conflict and what it means for investors; never name individuals>"
  }}
]

Rules:
- Only flag genuine logical contradictions, not just tensions or nuances
- Maximum 3 contradictions (most important ones)
- Return [] if none found — do not fabricate contradictions"""


_RISK_PROMPT = """\
You are a risk analyst reviewing the {fy} results of {company} (NSE-listed, Ind AS, statement template: {template}).

FINANCIAL DATA (₹ crore unless stated):
  Revenue from operations: {revenue}  (YoY: {rev_yoy}%)
  PAT:                     {net_income}  (YoY: {ni_yoy}%)
  Net margin:              {net_margin}%
  Operating cash flow:     {ocf}
  Free cash flow:          {fcf}
  Borrowings:              {debt}
  Net worth (total equity): {equity}
  Exceptional items:       {exceptional}
  Contingent liabilities:  {contingent}
  Promoter pledge:         {pledge}%
  Bank/NBFC asset quality: GNPA {gnpa}% | CRAR {car}%

GOVERNANCE & REGULATORY SIGNALS:
{signals}

EVIDENCE FROM REPORT:
{evidence}

KEY EVENTS:
{events}

PEER CONTEXT:
{peer_context}

IMPORTANT: Use the raw financial numbers above as your primary evidence. Negative net income, negative cash flows, high debt, and declining margins are clear, objective risk signals — identify them even if the evidence section is sparse.

Identify risks across these categories:
1. debt        — High D/E, weak interest coverage, refinancing needs (corporates only; borrowing is a lender's business)
2. margin      — Negative or sharply declining net / EBIT margin
3. cashflow    — Negative OCF or FCF, inability to self-fund operations
4. asset       — Impairment, exceptional write-downs; for banks/NBFCs rising GNPA/Stage-3 or thin CRAR
5. revenue     — Decline, concentration, or softness
6. governance  — Promoter pledge, material related-party transactions, auditor qualification or resignation, KMP churn (roles only)
7. regulatory  — SEBI action, GST / income-tax disputes, IBC/NCLT proceedings, rating downgrades

Return EXACTLY this JSON (no markdown):
{{
  "risks": [
    {{
      "category": "debt|margin|cashflow|asset|revenue|governance|regulatory",
      "title": "<concise risk label, max 50 chars>",
      "severity": "Critical|High|Medium|Low",
      "evidence": "<1-2 sentences citing the specific numbers (₹ crore, %) above; never name individuals>",
      "mitigation_watch": "<1 sentence: what metric to watch to confirm if risk eases>"
    }}
  ],
  "overall_risk_level": "Critical|High|Medium|Low",
  "risk_summary": "<2-3 sentences: overall risk profile for investors, citing key numbers>"
}}

Severity thresholds (apply strictly):
- Critical: Net margin < -10%, OCF < 0 AND Debt/Equity > 10x, OR NI YoY < -200%
- High:     Net margin < 0%, OR FCF < 0, OR Debt/Equity > 3x, OR NI YoY < -50%
- Medium:   Net margin 0-5%, OR FCF declining, OR Debt/Equity 1-3x
- Low:      All metrics stable and positive

Additional India-specific thresholds: modified audit opinion or auditor resignation = High;
rating downgrade = High; promoter pledge > 25% = High; contingent liabilities > 25% of net worth = High.

Rank by severity (Critical first). Maximum 5 risks. Include ALL risks where the data clearly warrants — do not omit clear warning signals."""


def contradiction_node(state: AgentState) -> dict:
    """
    Detect contradictions between evidence passages.
    Lightweight LLM call — only fires when 3+ evidence passages exist.
    """
    # Collect all evidence text
    all_passages = []
    for item in state.evidence_sentences:
        for m in item.get("matches", [])[:3]:
            all_passages.append(
                f'[{m.get("section", "Report")}] "{m["text"][:180]}"'
            )

    if len(all_passages) < 3:
        return {
            "contradictions": [],
            "messages": state.messages + ["contradiction_node: skipped (<3 passages)"],
        }

    rec     = state.financial_record
    prompt  = _CONTRADICTION_PROMPT.format(
        company    = state.company,
        fy         = fy_label(state.year),
        passages   = "\n".join(f"- {p}" for p in all_passages[:10]),
        revenue    = format_inr(rec.get("revenue")),
        net_income = format_inr(rec.get("net_income")),
        net_margin = rec.get("net_margin_pct", "N/A"),
    )

    contradictions: List[Dict] = []
    try:
        raw    = agent_call(prompt, max_tokens=600)
        result = parse_json(raw)
        if isinstance(result, list):
            contradictions = result[:3]
    except Exception:
        pass

    return {
        "contradictions": contradictions,
        "messages":       state.messages + [
            f"contradiction_node: {len(contradictions)} contradiction(s) detected"
        ],
    }


def risk_node(state: AgentState) -> dict:
    """
    Risk detection agent: debt, margins, cash flow, assets, revenue, governance, regulatory.
    """
    rec  = state.financial_record
    bench = state.peer_benchmarks

    # Build concise evidence block (max 8 passages)
    ev_lines = []
    for item in state.evidence_sentences:
        for m in item.get("matches", [])[:2]:
            ev_lines.append(f'- [{m.get("section", "Report")}] "{m["text"][:180]}"')

    # Peer context for risk (margin / revenue percentile)
    peer_ctx_lines = []
    for fk, info in bench.items():
        if fk in ("net_margin_pct", "free_cash_flow", "total_debt"):
            peer_ctx_lines.append(
                f"{info['label']}: {info['percentile']}th percentile vs peers"
            )

    # YoY values are nested inside trend_flags, not direct on rec
    tf = rec.get("trend_flags", {}) or {}
    prompt = _RISK_PROMPT.format(
        company     = state.company,
        fy          = fy_label(state.year),
        template    = config.template_for(state.company),
        revenue     = format_inr(rec.get("revenue")),
        net_income  = format_inr(rec.get("net_income")),
        net_margin  = rec.get("net_margin_pct",       "n/a"),
        ocf         = format_inr(rec.get("operating_cash_flow")),
        fcf         = format_inr(rec.get("free_cash_flow")),
        debt        = format_inr(rec.get("total_debt")),
        equity      = format_inr(rec.get("total_equity")),
        exceptional = format_inr(rec.get("exceptional_items")),
        contingent  = format_inr(rec.get("contingent_liabilities")),
        pledge      = rec.get("promoter_pledge_pct") if rec.get("promoter_pledge_pct") is not None else "n/a",
        gnpa        = rec.get("gross_npa_pct") if rec.get("gross_npa_pct") is not None else "n/a",
        car         = rec.get("capital_adequacy_ratio_pct") if rec.get("capital_adequacy_ratio_pct") is not None else "n/a",
        signals     = "\n".join(f'- [{sg.get("signal_type")}] {sg.get("description", "")}'
                                for sg in rec.get("india_signals", [])[:8]) or "(none detected)",
        rev_yoy     = tf.get("revenue_yoy_pct",       "N/A"),
        ni_yoy      = tf.get("net_income_yoy_pct",    "N/A"),
        evidence    = "\n".join(ev_lines[:8])      or "(none)",
        events      = "\n".join(
            f'- {ev.get("description","")[:100]}'
            for ev in rec.get("key_events", [])[:4]
        ) or "(none)",
        peer_context= "\n".join(peer_ctx_lines)    or "(not available)",
    )

    risk_flags: List[Dict] = []
    overall_risk = "Medium"
    risk_err = ""
    try:
        raw    = redact_names(agent_call(prompt, max_tokens=900), use_spacy=False)
        result = parse_json(raw)
        if isinstance(result, dict):
            risk_flags   = result.get("risks", [])
            overall_risk = result.get("overall_risk_level", "Medium")
    except Exception as e:
        risk_err = str(e)[:80]

    # ── Python-level fallback: generate risks from hard thresholds when LLM returns empty
    # This ensures clear financial distress is always flagged regardless of LLM behaviour
    if not risk_flags:
        import math

        def _fnum(v):
            try:
                x = float(v)
                return None if math.isnan(x) else x
            except (TypeError, ValueError):
                return None

        nm   = _fnum(rec.get("net_margin_pct"))
        ocf_ = _fnum(rec.get("operating_cash_flow"))
        fcf_ = _fnum(rec.get("free_cash_flow"))
        dbt  = _fnum(rec.get("total_debt"))
        eq   = _fnum(rec.get("total_equity"))
        ni   = _fnum(rec.get("net_income"))
        ni_y = _fnum(tf.get("net_income_yoy_pct"))

        if nm is not None and nm < -10:
            risk_flags.append({
                "category": "margin",
                "title":    "Severely Negative Net Margin",
                "severity": "Critical",
                "evidence": f"Net margin of {nm:.1f}% indicates deep unprofitability; PAT: {format_inr(ni)}.",
                "mitigation_watch": "Monitor return to positive net margin and reduction in losses.",
            })
        elif nm is not None and nm < 0:
            risk_flags.append({
                "category": "margin",
                "title":    "Negative Net Margin",
                "severity": "High",
                "evidence": f"Net margin of {nm:.1f}% — company is unprofitable in this period.",
                "mitigation_watch": "Track operating leverage improvements and cost reduction initiatives.",
            })

        if ocf_ is not None and ocf_ < 0:
            risk_flags.append({
                "category": "cashflow",
                "title":    "Negative Operating Cash Flow",
                "severity": "Critical" if ocf_ < -5000 else "High",
                "evidence": f"Operating cash flow of {format_inr(ocf_)} — operations are consuming, not generating, cash.",
                "mitigation_watch": "Monitor OCF trend; sustained negative OCF requires external financing.",
            })
        elif fcf_ is not None and fcf_ < 0:
            risk_flags.append({
                "category": "cashflow",
                "title":    "Negative Free Cash Flow",
                "severity": "High",
                "evidence": f"Free cash flow of {format_inr(fcf_)} — capex exceeds operating cash generated.",
                "mitigation_watch": "Track capex discipline and OCF recovery.",
            })

        is_lender = config.template_for(state.company) in ("bank", "nbfc", "insurer")
        if not is_lender and dbt is not None and eq is not None and eq != 0:
            de = dbt / abs(eq)
            if de > 10:
                risk_flags.append({
                    "category": "debt",
                    "title":    "Extreme Leverage",
                    "severity": "Critical",
                    "evidence": f"Debt/equity of {de:.1f}x (borrowings {format_inr(dbt)} vs net worth {format_inr(eq)}).",
                    "mitigation_watch": "Monitor debt repayment capacity and refinancing risk.",
                })
            elif de > 3:
                risk_flags.append({
                    "category": "debt",
                    "title":    "High Leverage",
                    "severity": "High",
                    "evidence": f"Debt/Equity ratio of {de:.1f}x — elevated balance sheet risk.",
                    "mitigation_watch": "Watch debt-to-EBITDA and interest coverage ratio.",
                })

        if ni_y is not None and ni_y < -50:
            risk_flags.append({
                "category": "revenue",
                "title":    "Earnings Deterioration",
                "severity": "Critical" if ni_y < -200 else "High",
                "evidence": f"PAT declined {abs(ni_y):.1f}% YoY — a sharp earnings fall.",
                "mitigation_watch": "Monitor revenue trend and cost-cutting effectiveness.",
            })

        for sg in rec.get("india_signals", []):
            st, direction = sg.get("signal_type"), sg.get("direction")
            if st == "auditor_qualification" and direction in ("modified", "resignation"):
                risk_flags.append({"category": "governance", "title": "Auditor qualification / resignation",
                                   "severity": "High", "evidence": sg.get("description", ""),
                                   "mitigation_watch": "Track the auditor's report and Board response next year."})
            elif st == "rating_action" and direction == "downgrade":
                risk_flags.append({"category": "regulatory", "title": "Credit rating downgrade",
                                   "severity": "High", "evidence": sg.get("description", ""),
                                   "mitigation_watch": "Watch outlook revisions and borrowing costs."})

        if risk_flags:
            sev_order = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
            risk_flags.sort(key=lambda r: sev_order.get(r["severity"], 4))
            critical = any(r["severity"] == "Critical" for r in risk_flags)
            high     = any(r["severity"] == "High"     for r in risk_flags)
            overall_risk = "Critical" if critical else ("High" if high else "Medium")

    return {
        "risk_flags": risk_flags,
        "messages":   state.messages + [
            f"risk_node: {len(risk_flags)} risk(s), overall={overall_risk}"
            + (f" [err: {risk_err}]" if risk_err else "")
        ],
    }


def validation_node(state: AgentState) -> dict:
    """
    Pass-through — trigger_node now does analysis+validation+insight in one call.
    No LLM call here (saves API credits).
    """
    passed = bool(state.trigger_explanations)
    return {
        "validation_passed": passed,
        "validation_issues": [] if passed else ["No explanations from trigger_node"],
        "messages":          state.messages + [f"validation_node: pass-through, passed={passed}"],
    }


def insight_node(state: AgentState) -> dict:
    """
    Pass-through — trigger_node already produced final_summary and insight_bullets.
    No LLM call here (saves API credits).
    """
    summary = state.final_summary
    bullets = state.insight_bullets
    report_ready = bool(summary) and len(summary) > 20
    return {
        "report_ready": report_ready,
        "messages":     state.messages + [
            f"insight_node: {len(bullets)} bullets, report_ready={report_ready}"
        ],
    }


# ── Routing ───────────────────────────────────────────────────────────────────

MAX_RETRIES = 2


def route_after_validation(state: AgentState) -> Literal["insight", "trigger", "end"]:
    """
    Passes  → insight
    No changes to explain → end (avoid wasted retries)
    Fails + retries remain → trigger (retry with tighter constraints)
    Fails + no retries → end (mark as insufficient_evidence overall)
    """
    if state.validation_passed:
        return "insight"
    if not state.financial_changes:
        return "end"
    if state.retry_count < MAX_RETRIES:
        return "trigger"
    return "end"


# ── Graph constructor ─────────────────────────────────────────────────────────

def build_graph():
    """
    Compile and return the LangGraph StateGraph.
    Invoke with: graph.invoke({"company": "RELIANCE", "year": 2025})   # FY2024-25
    """
    if not _LANGGRAPH_AVAILABLE:
        raise ImportError("langgraph not installed. Run: pip install langgraph")

    graph = StateGraph(AgentState)

    graph.add_node("ingestion",      ingestion_node)
    graph.add_node("processing",     processing_node)
    graph.add_node("analysis",       analysis_node)
    graph.add_node("contradiction",  contradiction_node)
    graph.add_node("risk",           risk_node)
    graph.add_node("trigger",        trigger_node)
    graph.add_node("validation",     validation_node)
    graph.add_node("insight",        insight_node)

    graph.set_entry_point("ingestion")
    graph.add_edge("ingestion",     "processing")
    graph.add_edge("processing",    "analysis")
    # After evidence gathering: run contradiction + risk detection before LLM explanation
    graph.add_edge("analysis",      "contradiction")
    graph.add_edge("contradiction", "risk")
    graph.add_edge("risk",          "trigger")
    graph.add_edge("trigger",       "validation")

    graph.add_conditional_edges(
        "validation",
        route_after_validation,
        {"insight": "insight", "trigger": "trigger", "end": END},
    )
    graph.add_edge("insight", END)

    return graph.compile()


# ── Design summary ────────────────────────────────────────────────────────────

DESIGN_SUMMARY = """
LangGraph workflow — NIFTY 50 trigger analysis
==============================================

Entry:  (NSE symbol, fiscal end year)  →  trigger explanations + summary + risks

Nodes:
  1. ingestion     — Load the knowledge-base record, India signals, benchmarks and section text. No LLM.
  2. processing    — Check that the critical sections are present. No LLM.
  3. analysis      — Trigger reasons, Sentence-BERT evidence, sector-peer benchmarks. No LLM.
  4. contradiction — Flag inconsistent statements in the evidence. LLM (skipped with < 3 passages).
  5. risk          — Financial, governance and regulatory risks. LLM, with rule-based fallback.
  6. trigger       — Explain each change in ₹ crore with peer and macro context. LLM.
  7. validation    — Pass-through check that explanations exist.
  8. insight       — Mark the report ready.

LLM: Claude when ANTHROPIC_API_KEY is set (Gemini on failure), otherwise Gemini.

Edges:
  ingestion → processing → analysis → contradiction → risk → trigger → validation
  validation → insight   (pass)
  validation → trigger   (fail, retry_count < 2)
  validation → END       (fail, retries exhausted)
  insight    → END
"""


if __name__ == "__main__":
    print(DESIGN_SUMMARY)
