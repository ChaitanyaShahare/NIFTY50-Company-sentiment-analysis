"""
Section detector for Indian annual reports.

Splits cleaned annual-report text into named sections using heading regexes.

Section keys
------------
business_overview                Corporate overview / about the company
strategy                         Chairperson / MD & CEO message, strategy, outlook
directors_report                 Board's Report / Directors' Report
mda                              Management Discussion & Analysis
risk_factors                     Risk management / risks and concerns
corporate_governance             Report on Corporate Governance
brsr                             Business Responsibility & Sustainability Report
auditor_report                   Independent Auditor's Report(s), incl. CARO annexure
financial_statements             CONSOLIDATED statements (primary basis)
notes_to_financial_statements    Notes / schedules to the consolidated statements
standalone_financial_statements  Standalone statements
standalone_notes                 Notes / schedules to the standalone statements

Ind AS reports usually present the standalone statements first and the
consolidated statements second, often with generic headings ("Balance Sheet
as at 31st March, 2025") that do not repeat the basis.  The splitter therefore
tracks the most recent basis heading ("Standalone …" / "Consolidated …") and
assigns generic statement and notes headings to that basis.  Standalone and
consolidated content is never merged.
"""
import re
from typing import Dict, List, Optional, Tuple

# ── Patterns ──────────────────────────────────────────────────────────────────
# Each pattern must match the whole (stripped) line.  First match wins.

_APOS = r"[’'`]?"
_BASIS = r"(?P<basis>standalone|stand-alone|consolidated)"

# Basis-specific statement headings → resolved to standalone/consolidated keys
_STATEMENT_HEADINGS = [
    rf"(?i)^(?:audited\s+)?{_BASIS}\s+financial\s+statements?\b.*$",
    rf"(?i)^{_BASIS}\s+(?:balance\s+sheet|statement\s+of\s+profit\s+and\s+loss|"
    rf"profit\s+and\s+loss\s+account|statement\s+of\s+cash\s+flows?|cash\s+flow\s+statement|"
    rf"statement\s+of\s+changes\s+in\s+equity|revenue\s+account)\b.*$",
]
_NOTES_HEADINGS = [
    rf"(?i)^notes\s+(?:to|forming\s+part\s+of)\s+(?:the\s+)?{_BASIS}\s+financial\s+statements?\b.*$",
    rf"(?i)^schedules?\s+(?:to|forming\s+part\s+of)\s+(?:the\s+)?{_BASIS}\s+(?:financial\s+statements?|balance\s+sheet|accounts)\b.*$",
]
# Generic headings with no basis word → inherit the current basis
_GENERIC_STATEMENT = [
    r"(?i)^balance\s+sheet\s+as\s+(?:at|on)\b.*$",
    r"(?i)^statement\s+of\s+profit\s+and\s+loss\b.*$",
    r"(?i)^profit\s+and\s+loss\s+account\s+for\s+the\s+year\b.*$",
    r"(?i)^(?:statement\s+of\s+cash\s+flows?|cash\s+flow\s+statement)\b.*$",
    r"(?i)^statement\s+of\s+changes\s+in\s+equity\b.*$",
    r"(?i)^revenue\s+account\b.*$",                                    # insurers
    r"(?i)^(?:policyholders|shareholders)" + _APOS + r"\s+account\b.*$",  # insurers
    r"(?i)^financial\s+statements\s*$",
]
_GENERIC_NOTES = [
    r"(?i)^notes\s+(?:to|forming\s+part\s+of)\s+(?:the\s+)?(?:financial\s+statements?|accounts)\b.*$",
    r"(?i)^schedules?\s+forming\s+part\s+of\s+the\s+(?:financial\s+statements?|balance\s+sheet|accounts)\b.*$",
    r"(?i)^significant\s+accounting\s+policies\s+and\s+notes\b.*$",
]

SECTION_PATTERNS: List[Tuple[str, List[str]]] = [
    ("auditor_report", [
        rf"(?i)^independent\s+auditor{_APOS}s?{_APOS}\s+report\b.*$",
        rf"(?i)^auditor{_APOS}s?{_APOS}\s+report\b.*$",
        rf"(?i)^annexure\s+[\"'“]?[a-z0-9]+[\"'”]?\s+to\s+the\s+independent\s+auditor.*$",
    ]),
    ("brsr", [
        r"(?i)^business\s+responsibility\s+(?:and|&)\s+sustainability\s+report(?:ing)?\b.*$",
        r"(?i)^brsr\b.*$",
        r"(?i)^business\s+responsibility\s+report\s*$",
    ]),
    ("corporate_governance", [
        r"(?i)^(?:report\s+on\s+)?corporate\s+governance(?:\s+report)?\s*$",
    ]),
    ("directors_report", [
        rf"(?i)^(?:the\s+)?board{_APOS}s?{_APOS}\s+report\b.*$",
        rf"(?i)^directors{_APOS}?\s+report\b.*$",
        r"(?i)^report\s+of\s+the\s+(?:board\s+of\s+)?directors\b.*$",
    ]),
    ("mda", [
        rf"(?i)^management{_APOS}s?\s+discussion\s+(?:and|&)\s+analysis\b.*$",
        r"(?i)^md\s*&\s*a(?:\s+report)?\s*$",
    ]),
    ("risk_factors", [
        r"(?i)^(?:enterprise\s+)?risk\s+management(?:\s+framework|\s+report)?\s*$",
        r"(?i)^risks?\s+and\s+concerns?\s*$",
        r"(?i)^(?:opportunities|threats)[,\s]+(?:and\s+)?(?:threats|opportunities)?[,\s]*(?:risks?)?.*$",
        r"(?i)^(?:key|principal)\s+risks?(?:\s+and\s+(?:uncertainties|mitigation))?\s*$",
        r"(?i)^risks?\s+(?:and|&)\s+(?:uncertainties|mitigation)\s*$",
        r"(?i)^risk\s+factors\s*$",
    ]),
    ("business_overview", [
        r"(?i)^(?:corporate|company|business)\s+overview\s*$",
        r"(?i)^(?:about\s+(?:the\s+company|us|our\s+company)|who\s+we\s+are|our\s+business(?:es)?)\s*$",
        r"(?i)^overview\s*$",
    ]),
    ("strategy", [
        rf"(?i)^(?:chair(?:man|person|woman){_APOS}s?|managing\s+director{_APOS}s?|"
        rf"(?:md\s*(?:&|and)\s*)?ceo{_APOS}s?)\s+(?:message|letter|statement|communique)\b.*$",
        r"(?i)^letter\s+to\s+(?:the\s+)?shareholders\s*$",
        r"(?i)^(?:strategic\s+)?outlook\s*$",
        r"(?i)^(?:our\s+)?strategy(?:\s+and\s+outlook)?\s*$",
        r"(?i)^strategic\s+(?:priorities|initiatives?|pillars)\s*$",
        r"(?i)^vision\s+and\s+strategy\s*$",
    ]),
]

_COMPILED: List[Tuple[str, List[re.Pattern]]] = [
    (name, [re.compile(p) for p in patterns]) for name, patterns in SECTION_PATTERNS
]
_STMT_RES = [re.compile(p) for p in _STATEMENT_HEADINGS]
_NOTES_RES = [re.compile(p) for p in _NOTES_HEADINGS]
_GEN_STMT_RES = [re.compile(p) for p in _GENERIC_STATEMENT]
_GEN_NOTES_RES = [re.compile(p) for p in _GENERIC_NOTES]

MAX_HEADING_LEN = 120

BASIS_KEYS = {
    "consolidated": ("financial_statements", "notes_to_financial_statements"),
    "standalone": ("standalone_financial_statements", "standalone_notes"),
}

ALL_SECTIONS = [name for name, _ in SECTION_PATTERNS] + [
    "financial_statements", "notes_to_financial_statements",
    "standalone_financial_statements", "standalone_notes",
]


def _norm_basis(b: str) -> str:
    return "standalone" if b.lower().startswith("stand") else "consolidated"


def classify_heading(line: str, current_basis: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """
    Classify one line.  Returns (section_name | None, basis | None).

    `basis` is returned when the line itself declares one, so the caller can
    update its state.  Generic statement headings use `current_basis`
    (default: consolidated — the primary basis).
    """
    stripped = line.strip()
    if not stripped or len(stripped) > MAX_HEADING_LEN:
        return None, None

    for rx in _STMT_RES:
        m = rx.match(stripped)
        if m:
            b = _norm_basis(m.group("basis"))
            return BASIS_KEYS[b][0], b
    for rx in _NOTES_RES:
        m = rx.match(stripped)
        if m:
            b = _norm_basis(m.group("basis"))
            return BASIS_KEYS[b][1], b

    for name, pats in _COMPILED:
        for pat in pats:
            if pat.match(stripped):
                return name, None

    basis = current_basis or "consolidated"
    if any(rx.match(stripped) for rx in _GEN_STMT_RES):
        return BASIS_KEYS[basis][0], None
    if any(rx.match(stripped) for rx in _GEN_NOTES_RES):
        return BASIS_KEYS[basis][1], None
    return None, None


def _match_line(line: str) -> Optional[str]:
    """Backwards-compatible single-line matcher (basis defaults to consolidated)."""
    return classify_heading(line)[0]


def _split(pages: List[Dict], override_map: Optional[Dict[str, str]] = None) -> Dict[str, Dict]:
    override_map = override_map or {}
    current_name = "preamble"
    current_heading = ""
    current_basis: Optional[str] = None
    current_lines: List[str] = []
    current_pages: List[int] = []
    sections: Dict[str, Dict] = {}

    def _flush():
        text = "\n".join(current_lines).strip()
        if not (text or current_name == "preamble"):
            return
        if current_name in sections:
            existing = sections[current_name]
            if existing["char_count"] < 400:
                # Earlier hit was a table-of-contents entry — replace it
                sections[current_name] = {
                    "text": text,
                    "heading": current_heading or existing["heading"],
                    "pages": list(current_pages),
                    "char_count": len(text),
                }
            else:
                # Same section resumed later in the report (e.g. second auditor's report)
                existing["text"] += "\n" + text
                existing["char_count"] = len(existing["text"])
                existing["pages"] = sorted(set(existing["pages"]) | set(current_pages))
        else:
            sections[current_name] = {
                "text": text,
                "heading": current_heading,
                "pages": list(current_pages),
                "char_count": len(text),
            }

    for page in pages:
        pnum = page["page_num"]
        for line in page["text"].split("\n"):
            stripped = line.strip()
            detected = override_map.get(stripped.lower()) if stripped else None
            basis = None
            if not detected:
                detected, basis = classify_heading(line, current_basis)
            if basis:
                current_basis = basis
            if detected and detected != current_name:
                _flush()
                current_name = detected
                current_heading = stripped
                current_lines = [line]
                current_pages = [pnum]
            else:
                current_lines.append(line)
                if pnum not in current_pages:
                    current_pages.append(pnum)
    _flush()
    return sections


def split_into_sections(pages: List[Dict]) -> Dict[str, Dict]:
    """
    Split cleaned page dicts ({"page_num", "text"}) into named sections.

    Returns {section_name: {text, pages, char_count, heading}}.
    """
    return _split(pages)


def split_into_sections_with_overrides(pages: List[Dict], overrides: Dict[str, str]) -> Dict[str, Dict]:
    """
    Like split_into_sections, but exact (case-insensitive) heading strings
    returned by the LLM section detector take priority over the regexes.
    `overrides` maps section_name → heading text.
    """
    override_map = {v.strip().lower(): k for k, v in overrides.items() if v}
    return _split(pages, override_map)


def section_summary(sections: Dict[str, Dict]) -> str:
    """One-line summary of detected sections, sorted by first page."""
    entries = []
    for name, sec in sections.items():
        if name == "preamble" or not sec.get("pages"):
            continue
        pg = sec["pages"]
        page_range = f"p{pg[0]}" if len(pg) == 1 else f"p{pg[0]}-{pg[-1]}"
        entries.append((pg[0], name, page_range))
    entries.sort()
    return ", ".join(f"{name}({pr})" for _, name, pr in entries) if entries else "no sections detected"
