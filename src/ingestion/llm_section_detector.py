"""
LLM section detector (fallback).

Uses Gemini to identify section headings when the regex detector finds fewer
than the minimum number of sections.  Candidate heading lines (short,
standalone) are sent to the model, which maps them to the standard section
keys used for Indian annual reports.  This handles unusual heading styles,
designed "integrated report" layouts and run-together text.
"""

import re
from typing import Dict, List, Optional

from ..common.llm import gemini, parse_json


# ── Section name vocabulary ───────────────────────────────────────────────────

_SECTION_DESCRIPTIONS = {
    "business_overview":               "Corporate Overview / About the Company / Who We Are",
    "strategy":                        "Chairperson's or MD & CEO's Message / Strategy / Outlook",
    "directors_report":                "Board's Report / Directors' Report",
    "mda":                             "Management Discussion & Analysis",
    "risk_factors":                    "Risk Management / Risks and Concerns / Opportunities and Threats",
    "corporate_governance":            "Report on Corporate Governance",
    "brsr":                            "Business Responsibility & Sustainability Report (BRSR)",
    "auditor_report":                  "Independent Auditor's Report (first occurrence)",
    "standalone_financial_statements": "Standalone Financial Statements / Standalone Balance Sheet",
    "standalone_notes":                "Notes to the Standalone Financial Statements",
    "financial_statements":            "Consolidated Financial Statements / Consolidated Balance Sheet",
    "notes_to_financial_statements":   "Notes to the Consolidated Financial Statements",
}


# ── Candidate heading extraction ─────────────────────────────────────────────

_NOISE_RE = re.compile(r"^\d{1,4}$|^[.\-_=*|]{3,}$|^[Pp]age\s+\d+")


def extract_candidate_headings(pages: List[Dict]) -> List[str]:
    """
    Return short standalone lines that look like section headings.

    Criteria:
      - ≤ 80 characters, non-empty
      - Not a pure number / rule / dotted-TOC line
      - Surrounded by at least one blank line (standalone heading style)
    Deduplicates while preserving order.
    """
    seen: set = set()
    candidates: List[str] = []

    for page in pages:
        lines = page["text"].split("\n")
        for idx, raw in enumerate(lines):
            line = raw.strip()
            if not line or len(line) > 80:
                continue
            if _NOISE_RE.match(line):
                continue
            if re.search(r"\.{3,}\s*\d+\s*$", line):   # TOC dotted lines
                continue
            prev_blank = (idx == 0) or (not lines[idx - 1].strip())
            next_blank = (idx == len(lines) - 1) or (not lines[idx + 1].strip())
            if not (prev_blank or next_blank):
                continue
            if line not in seen:
                seen.add(line)
                candidates.append(line)

    return candidates


# ── Gemini prompt ─────────────────────────────────────────────────────────────

_PROMPT = """\
You are analysing the annual report of an Indian listed company, {company}, for fiscal year {year}
(Indian fiscal year April–March; statements prepared under Ind AS).

Below are short standalone lines extracted from the document (potential section headings).

Identify which lines are the PRIMARY headings for these sections.
Each section should have AT MOST ONE heading (the body heading, not a table-of-contents entry).

Sections to identify:
{descriptions}

Lines (one per row):
{candidates}

Return ONLY a valid JSON object whose keys are exactly the section names listed above,
each mapped to the exact heading line, or null if the section is not found.

Return ONLY the JSON. No explanation."""


def _build_prompt(company: str, year, candidates: List[str]) -> str:
    descriptions = "\n".join(f"  - {k}: {v}" for k, v in _SECTION_DESCRIPTIONS.items())
    candidate_block = "\n".join(f"  {c}" for c in candidates[:150])
    return _PROMPT.format(
        company=company,
        year=year,
        descriptions=descriptions,
        candidates=candidate_block,
    )


# ── API call with retry ───────────────────────────────────────────────────────

# ── Main entry point ──────────────────────────────────────────────────────────

def detect_sections_with_llm(
    pages: List[Dict],
    company: str,
    year,
) -> Optional[Dict[str, str]]:
    """
    Ask Gemini to identify section headings in `pages`.

    Returns a dict mapping section_name → heading_line (only non-null entries),
    or None on failure.

    The returned heading strings are passed to split_into_sections_with_overrides()
    which matches them as exact case-insensitive strings.
    """
    candidates = extract_candidate_headings(pages)
    if not candidates:
        return None

    prompt = _build_prompt(company, year, candidates)

    try:
        mapping = parse_json(gemini(prompt, json_mode=True, cache=True, label=f"{company} sections"))
        return {k: v for k, v in mapping.items() if v and isinstance(v, str)}

    except Exception as exc:
        print(f"  [LLM] Gemini section detection failed: {exc}", flush=True)
        return None
