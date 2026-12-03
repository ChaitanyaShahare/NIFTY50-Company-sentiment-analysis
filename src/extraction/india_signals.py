"""
India-specific governance and regulatory signals.

Rule-based detection over the annual-report sections, with an optional LLM
pass that removes boilerplate matches.  Every signal carries a verbatim
evidence quote (personal names redacted) and, where possible, the page.

Signals
-------
sebi_action             SEBI orders, show-cause notices, adjudication, settlements, warnings
promoter_pledge         Promoter shares pledged / encumbered (%)
related_party           Material related-party transactions (Ind AS 24, Form AOC-2, Reg 23 LODR)
contingent_liability    Contingent liabilities not provided for (₹ crore)
tax_dispute             GST / income-tax / customs / excise demands and disputes
insolvency_proceeding   IBC / NCLT / NCLAT insolvency proceedings
scheme_of_arrangement   NCLT-sanctioned mergers, demergers, amalgamations
rating_action           CRISIL / ICRA / CARE / India Ratings / others: upgrades, downgrades, outlook
auditor_qualification   Qualified / adverse / disclaimer opinions, emphasis of matter, going concern,
                        auditor resignation
board_kmp_change        Board / KMP appointments and cessations — BY ROLE ONLY
exceptional_item        Exceptional items and impairments
restatement             Restatement of prior-period figures (Ind AS 8)
"""
from __future__ import annotations

import json
import os
import re
from typing import Dict, Iterable, List, Optional, Tuple

from ..common.redact import describe_kmp_change, redact_names, roles_in
from ..common.units import BASE_UNIT, UNIT_FACTORS, canonical_unit, convert, parse_number
from .schema import CompanyYearRecord, IndiaSignal

MAX_PER_TYPE = 4
MAX_SENTENCE = 600

# ── Section scopes ────────────────────────────────────────────────────────────
_NOTES = ("notes_to_financial_statements", "standalone_notes")
_GOV = ("directors_report", "corporate_governance")
SCOPES: Dict[str, Tuple[str, ...]] = {
    "sebi_action": _GOV + _NOTES + ("mda", "auditor_report"),
    "promoter_pledge": _GOV + ("brsr", "preamble"),
    "related_party": _GOV + _NOTES,
    "contingent_liability": _NOTES,
    "tax_dispute": _NOTES + _GOV + ("mda", "auditor_report"),
    "insolvency_proceeding": _GOV + _NOTES + ("mda",),
    "scheme_of_arrangement": _GOV + _NOTES + ("mda", "business_overview"),
    "rating_action": _GOV + ("mda", "business_overview"),
    "auditor_qualification": ("auditor_report",) + _GOV,
    "board_kmp_change": _GOV,
    "exceptional_item": _NOTES + ("mda",),
    "restatement": _NOTES + ("auditor_report",),
}

# ── Patterns ──────────────────────────────────────────────────────────────────
_I = re.IGNORECASE
RX = {
    "sebi": re.compile(r"\bSEBI\b|securities\s+and\s+exchange\s+board\s+of\s+india", _I),
    "sebi_action": re.compile(r"show[- ]cause|adjudicat|penalt|settlement\s+(?:order|application)|"
                              r"administrative\s+warning|warning\s+letter|interim\s+order|final\s+order|"
                              r"\border\s+(?:dated|passed)|direction[s]?\s+(?:issued|under)", _I),
    "pledge": re.compile(r"pledg|encumb", _I),
    "promoter": re.compile(r"promoter", _I),
    "pledge_nil": re.compile(r"\b(?:nil|none|no\s+(?:shares?|pledge|encumbrance)|not\s+(?:been\s+)?(?:pledged|encumbered))\b", _I),
    "rpt": re.compile(r"related[- ]part(?:y|ies)", _I),
    "rpt_material": re.compile(r"material\s+(?:related|transaction|modification)|omnibus|AOC[- ]?2|"
                               r"not\s+(?:on\s+an?\s+)?arm[’']?s[- ]length|regulation\s+23", _I),
    "contingent": re.compile(r"contingent\s+liabilit", _I),
    "tax": re.compile(r"\bGST\b|goods\s+and\s+services\s+tax|income[- ]tax|\bDGGI\b|service\s+tax|"
                      r"\bexcise\b|\bcustoms\b|\bVAT\b|transfer\s+pricing", _I),
    "tax_dispute": re.compile(r"demand|show[- ]cause|dispute|assessment\s+order|search\s+and\s+seizure|"
                              r"\bappeal|tribunal|CESTAT|ITAT|commissioner\s*\(appeals\)|high\s+court|supreme\s+court", _I),
    "ibc": re.compile(r"insolvency\s+(?:and|&)\s+bankruptcy|\bIBC\b|corporate\s+insolvency\s+resolution|"
                      r"\bCIRP\b|resolution\s+professional|\bNCLAT\b|liquidation\s+proceedings", _I),
    "nclt": re.compile(r"\bNCLT\b|national\s+company\s+law\s+tribunal", _I),
    "scheme": re.compile(r"scheme\s+of\s+(?:arrangement|amalgamation|merger|demerger)|\bdemerger\b|"
                         r"\bamalgamation\b|composite\s+scheme", _I),
    "agency": re.compile(r"\b(CRISIL|ICRA|CARE(?:\s*(?:Ratings|Edge))?|India\s+Ratings|Ind-?Ra|Acuit[eé]|"
                         r"Brickwork|Infomerics|Moody['’]?s|S&P(?:\s+Global)?|Fitch)\b", _I),
    "rating_word": re.compile(r"\brat(?:ing|ed)\b|outlook|\bAAA\b|\bAA[+-]?\b|\bA1\+", _I),
    "upgrade": re.compile(r"upgrad", _I),
    "downgrade": re.compile(r"downgrad|placed\s+on\s+(?:rating\s+)?watch\s+with\s+negative|credit\s+watch\s+negative", _I),
    "outlook_pos": re.compile(r"outlook\s+(?:revised\s+|changed\s+)?(?:to\s+|from\s+\w+\s+to\s+)?['\"“]?positive", _I),
    "outlook_neg": re.compile(r"outlook\s+(?:revised\s+|changed\s+)?(?:to\s+|from\s+\w+\s+to\s+)?['\"“]?negative", _I),
    "reaffirm": re.compile(r"reaffirm|re-affirm|retained|maintained", _I),
    "aud_mod": re.compile(r"basis\s+for\s+qualified\s+opinion|\bqualified\s+opinion\b|adverse\s+opinion|"
                          r"disclaimer\s+of\s+opinion|material\s+uncertainty\s+related\s+to\s+going\s+concern", _I),
    "aud_eom": re.compile(r"emphasis\s+of\s+matter", _I),
    "aud_unmod": re.compile(r"(?:opinion|report)\s+is\s+not\s+modified|unmodified\s+opinion|not\s+qualified\s+in\s+respect", _I),
    "aud_resign": re.compile(r"(?:statutory\s+)?auditors?\b.{0,60}\bresign|resignation\s+of\s+(?:the\s+)?(?:statutory\s+)?auditor", _I),
    "kmp_action": re.compile(r"\b(?:re-?appoint\w*|appoint\w*|resign\w*|cessation|ceased|retire\w*|"
                             r"stepped\s+down|demise|inducted|elevated)\b", _I),
    "kmp_role": re.compile(r"director|chief\s+(?:executive|financial)\s+officer|\bCEO\b|\bCFO\b|"
                           r"company\s+secretary|key\s+managerial\s+personnel|\bKMP\b|chair(?:man|person)", _I),
    "exceptional": re.compile(r"exceptional\s+items?|impairment", _I),
    "restate": re.compile(r"\brestat(?:ed|ement)\b", _I),
    "restate_ctx": re.compile(r"prior\s+period|Ind\s*AS\s*8|previous\s+year|comparative|error", _I),
}

_AMOUNT_RE = re.compile(
    r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)\s*(lakh\s+crores?|crores?|cr\.?|lakhs?|lacs?|million|mn|billion|bn)?\b", _I)
_PCT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


# ── Helpers ───────────────────────────────────────────────────────────────────

# Abbreviations that end with "." but do not end a sentence ("Mr. X", "Rs. 10", "w.e.f. 1 May").
_NO_BREAK = re.compile(r"\b(?:Mr|Mrs|Ms|Mx|Dr|Prof|Shri|Smt|Sri|Kum|Rs|No|Nos|Ltd|Pvt|Co|Sr|Jr|St|"
                       r"viz|i\.e|e\.g|w\.e\.f|vs|Hon|Adv|CA|CS)\.$", re.I)


def _sentences(text: str) -> List[str]:
    flat = re.sub(r"\s+", " ", text or "")
    pieces = re.split(r"(?<=[.;:])\s+(?=[A-Z(₹])", flat)
    parts: List[str] = []
    for piece in pieces:
        if parts and _NO_BREAK.search(parts[-1]):
            parts[-1] = f"{parts[-1]} {piece}"
        else:
            parts.append(piece)
    return [p.strip() for p in parts if 30 <= len(p.strip()) <= MAX_SENTENCE]


def amount_in_crore(sentence: str) -> Optional[float]:
    """Largest ₹ amount stated in a sentence, converted to crore (None if no unit)."""
    best = None
    for m in _AMOUNT_RE.finditer(sentence):
        unit_raw = (m.group(2) or "").lower().strip(".")
        if not unit_raw:
            continue
        v = parse_number(m.group(1))
        if v is None:
            continue
        if unit_raw.startswith("lakh cr"):
            cr = v * 1e5
        else:
            unit = canonical_unit(unit_raw.split()[0])
            if unit is None:
                continue
            cr = convert(v, unit, BASE_UNIT)
        best = cr if best is None or cr > best else best
    return round(best, 2) if best is not None else None


def _locate_page(snippet: str, full_text: str, page_offsets: List[Dict]) -> Optional[int]:
    if not full_text or not page_offsets:
        return None
    key = re.sub(r"\s+", " ", snippet[:80]).strip()
    flat_idx = None
    # Search with flexible whitespace
    pattern = re.escape(key[:60]).replace(r"\ ", r"\s+")
    m = re.search(pattern, full_text)
    if m:
        flat_idx = m.start()
    if flat_idx is None:
        return None
    page = None
    for po in page_offsets:
        if po["offset"] <= flat_idx:
            page = po["page_num"]
        else:
            break
    return page


def _iter_scope(sections: Dict[str, str], scope: Iterable[str]):
    for name in scope:
        text = sections.get(name, "")
        if text:
            for s in _sentences(text):
                yield name, s


# ── Detectors ─────────────────────────────────────────────────────────────────

def _sebi(sections):
    for sec, s in _iter_scope(sections, SCOPES["sebi_action"]):
        if RX["sebi"].search(s) and RX["sebi_action"].search(s):
            amt = amount_in_crore(s)
            yield IndiaSignal("sebi_action", "SEBI regulatory action or proceeding disclosed",
                              s, sec, amount_cr=amt, agency="SEBI",
                              severity="high" if amt or re.search(r"penalt|order", s, _I) else "medium")


def _pledge(sections):
    for sec, s in _iter_scope(sections, SCOPES["promoter_pledge"]):
        if RX["pledge"].search(s) and RX["promoter"].search(s):
            if RX["pledge_nil"].search(s):
                yield IndiaSignal("promoter_pledge", "No promoter shares pledged or encumbered",
                                  s, sec, value_pct=0.0, severity="low")
                continue
            pct = _PCT_RE.search(s)
            val = float(pct.group(1)) if pct else None
            yield IndiaSignal("promoter_pledge",
                              f"Promoter shareholding pledged/encumbered"
                              + (f": {val:.2f}%" if val is not None else ""),
                              s, sec, value_pct=val,
                              severity="high" if (val or 0) >= 25 else "medium")


def _rpt(sections):
    for sec, s in _iter_scope(sections, SCOPES["related_party"]):
        if RX["rpt"].search(s) and RX["rpt_material"].search(s):
            not_arm = re.search(r"not\s+(?:on\s+an?\s+)?arm[’']?s[- ]length", s, _I)
            # "all transactions were at arm's length" is boilerplate — keep only material approvals
            if re.search(r"all\s+(?:related\s+party\s+)?transactions.{0,80}arm[’']?s[- ]length", s, _I) and not not_arm:
                continue
            yield IndiaSignal("related_party", "Material related-party transaction(s) disclosed",
                              s, sec, amount_cr=amount_in_crore(s),
                              severity="high" if not_arm else "medium")


def _contingent(sections, reported_unit: str):
    for sec in SCOPES["contingent_liability"]:
        text = sections.get(sec, "")
        if not text:
            continue
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if not RX["contingent"].search(line):
                continue
            if len(line) > 200:
                # Prose note: "Contingent liabilities ... ₹ 4,520 crore (previous year ₹ 3,610 crore)"
                sent = next((s for s in _sentences(line) if RX["contingent"].search(s)), line[:MAX_SENTENCE])
                first = _AMOUNT_RE.search(sent)
                amt = amount_in_crore(first.group(0)) if first else None
                yield IndiaSignal("contingent_liability",
                                  "Contingent liabilities not provided for"
                                  + (f" (₹{amt:,.0f} cr)" if amt else ""), sent, sec, amount_cr=amt)
                break
            total = None
            for nxt in lines[i + 1:i + 40]:
                if re.match(r"\s*total\b", nxt, _I):
                    nums = [parse_number(t) for t in re.findall(r"\(?[\d,]+\.?\d*\)?", nxt)]
                    nums = [n for n in nums if n is not None]
                    if nums:
                        unit = canonical_unit(reported_unit) or BASE_UNIT
                        total = round(abs(nums[0]) * UNIT_FACTORS[unit] / UNIT_FACTORS[BASE_UNIT], 2)
                    break
            evidence = " ".join(l.strip() for l in lines[i:i + 3])
            yield IndiaSignal("contingent_liability",
                              "Contingent liabilities not provided for"
                              + (f" (total ₹{total:,.0f} cr)" if total else ""),
                              evidence[:MAX_SENTENCE], sec, amount_cr=total)
            break


def _tax(sections):
    for sec, s in _iter_scope(sections, SCOPES["tax_dispute"]):
        if RX["tax"].search(s) and RX["tax_dispute"].search(s):
            amt = amount_in_crore(s)
            if amt is None and not re.search(r"show[- ]cause|demand", s, _I):
                continue
            kind = RX["tax"].search(s).group(0)
            yield IndiaSignal("tax_dispute", f"{kind.upper() if len(kind) <= 4 else kind.title()} dispute / demand",
                              s, sec, amount_cr=amt,
                              severity="high" if (amt or 0) >= 1000 else "medium")


def _ibc_and_schemes(sections):
    for sec, s in _iter_scope(sections, SCOPES["insolvency_proceeding"] + ("business_overview",)):
        if RX["scheme"].search(s) and (RX["nclt"].search(s) or re.search(r"sanction|approv|effective", s, _I)):
            yield IndiaSignal("scheme_of_arrangement", "Scheme of arrangement / merger / demerger",
                              s, sec, agency="NCLT" if RX["nclt"].search(s) else "", severity="medium")
        elif RX["ibc"].search(s):
            yield IndiaSignal("insolvency_proceeding", "Insolvency (IBC) proceeding disclosed",
                              s, sec, amount_cr=amount_in_crore(s),
                              agency="NCLT" if RX["nclt"].search(s) else "", severity="high")


def _rating(sections):
    for sec, s in _iter_scope(sections, SCOPES["rating_action"]):
        ag = RX["agency"].search(s)
        if not ag or not RX["rating_word"].search(s):
            continue
        if RX["downgrade"].search(s) or RX["outlook_neg"].search(s):
            direction, sev = "downgrade", "high"
        elif RX["upgrade"].search(s) or RX["outlook_pos"].search(s):
            direction, sev = "upgrade", "low"
        elif RX["reaffirm"].search(s):
            direction, sev = "reaffirmed", "low"
        else:
            continue
        yield IndiaSignal("rating_action", f"Credit rating {direction} ({ag.group(1)})",
                          s, sec, direction=direction, agency=ag.group(1), severity=sev)


def _auditor(sections):
    for sec, s in _iter_scope(sections, SCOPES["auditor_qualification"]):
        if RX["aud_unmod"].search(s):
            continue
        if sec == "auditor_report" and RX["aud_mod"].search(s):
            yield IndiaSignal("auditor_qualification", "Modified audit opinion / going-concern uncertainty",
                              s, sec, severity="high", direction="modified")
        elif sec == "auditor_report" and RX["aud_eom"].search(s):
            yield IndiaSignal("auditor_qualification", "Emphasis of matter in auditor's report",
                              s, sec, severity="medium", direction="emphasis_of_matter")
        elif RX["aud_resign"].search(s):
            yield IndiaSignal("auditor_qualification", "Statutory auditor resignation",
                              s, sec, severity="high", direction="resignation")


def _kmp(sections):
    for sec, s in _iter_scope(sections, SCOPES["board_kmp_change"]):
        if not (RX["kmp_action"].search(s) and RX["kmp_role"].search(s)):
            continue
        # Skip policy text ("the Nomination and Remuneration Committee recommends appointments ...")
        if re.search(r"policy|criteria|committee\s+(?:recommends|identifies)|familiari[sz]ation", s, _I):
            continue
        if not re.search(r"w\.?e\.?f\.?|with\s+effect\s+from|effective|during\s+the\s+year|on\s+\d|"
                         r"(?:january|february|march|april|may|june|july|august|september|october|november|december)",
                         s, _I):
            continue
        yield IndiaSignal("board_kmp_change", describe_kmp_change(s), redact_names(s), sec,
                          direction="cessation" if re.search(r"resign|cessation|ceased|retire|stepped|demise", s, _I)
                          else "appointment",
                          severity="medium" if any(r in ("Chief Executive Officer", "Chief Financial Officer",
                                                         "Managing Director & CEO", "Managing Director")
                                                   for r in roles_in(s)) else "low")


def _exceptional(sections, record: CompanyYearRecord):
    exc = record.exceptional_items
    pbt = record.profit_before_tax
    if exc is None or exc == 0:
        return
    share = abs(exc) / abs(pbt) * 100 if pbt else None
    evidence = ""
    sec_found = "financial_statements"
    for sec, s in _iter_scope(sections, SCOPES["exceptional_item"]):
        if RX["exceptional"].search(s):
            evidence, sec_found = s, sec
            break
    yield IndiaSignal("exceptional_item",
                      f"Exceptional items of ₹{exc:,.0f} cr"
                      + (f" ({share:.0f}% of PBT)" if share is not None else ""),
                      evidence or "Exceptional items line in the statement of profit and loss.",
                      sec_found, amount_cr=round(exc, 2), value_pct=round(share, 1) if share else None,
                      direction="charge" if exc < 0 else "gain",
                      severity="high" if (share or 0) >= 10 else "medium")


def _restatement(sections):
    for sec, s in _iter_scope(sections, SCOPES["restatement"]):
        if RX["restate"].search(s) and RX["restate_ctx"].search(s):
            if re.search(r"regroup|reclassif", s, _I) and not re.search(r"error|Ind\s*AS\s*8", s, _I):
                continue
            yield IndiaSignal("restatement", "Prior-period figures restated", s, sec, severity="medium")


# ── LLM refinement (optional) ─────────────────────────────────────────────────

_REFINE_PROMPT = """\
You review candidate governance/regulatory disclosures detected by keyword rules in an Indian
company's annual report. For each numbered candidate, decide whether it reports an ACTUAL event or
status for this company in the year (keep) or is generic boilerplate / policy text (drop).
Return ONLY JSON: {{"keep": [list of candidate numbers]}}.

{items}"""


def refine_with_llm(signals: List[IndiaSignal]) -> List[IndiaSignal]:
    """Drop boilerplate candidates with one Gemini call; returns input unchanged on any failure."""
    from ..common.llm_guard import gemini_enabled
    if not signals or not gemini_enabled():
        return signals
    try:
        from ..common.llm import gemini, parse_json
        items = "\n".join(f"{i}. [{s.signal_type}] {s.evidence[:400]}" for i, s in enumerate(signals))
        data = parse_json(gemini(_REFINE_PROMPT.format(items=items), json_mode=True, cache=True),
                          default=None)
        keep = set(int(i) for i in (data or {}).get("keep", []))
        return [s for i, s in enumerate(signals) if i in keep] if keep else signals
    except Exception as exc:  # noqa: BLE001
        print(f"  [signals] LLM refinement skipped: {exc}", flush=True)
        return signals


# ── Entry point ───────────────────────────────────────────────────────────────

def extract_india_signals(sections: Dict[str, str], record: CompanyYearRecord,
                          full_text: str = "", page_offsets: Optional[List[Dict]] = None,
                          use_llm: bool = False) -> List[IndiaSignal]:
    """Detect all signals, attach pages, redact names, and store them on `record`."""
    raw: List[IndiaSignal] = []
    for gen in (_sebi(sections), _pledge(sections), _rpt(sections),
                _contingent(sections, record.reported_unit or BASE_UNIT), _tax(sections),
                _ibc_and_schemes(sections), _rating(sections), _auditor(sections), _kmp(sections),
                _exceptional(sections, record), _restatement(sections)):
        raw.extend(gen)

    # De-duplicate and cap per type
    seen, per_type, out = set(), {}, []
    for s in raw:
        key = (s.signal_type, s.evidence[:120])
        if key in seen or per_type.get(s.signal_type, 0) >= MAX_PER_TYPE:
            continue
        seen.add(key)
        per_type[s.signal_type] = per_type.get(s.signal_type, 0) + 1
        s.evidence = redact_names(s.evidence)
        s.description = redact_names(s.description)
        s.page = _locate_page(s.evidence, full_text, page_offsets or [])
        out.append(s)

    if use_llm:
        out = refine_with_llm(out)

    pledges = [s.value_pct for s in out if s.signal_type == "promoter_pledge" and s.value_pct is not None]
    if pledges:
        record.promoter_pledge_pct = max(pledges)
    cl = [s.amount_cr for s in out if s.signal_type == "contingent_liability" and s.amount_cr]
    if cl and record.contingent_liabilities is None:
        record.contingent_liabilities = cl[0]
    record.india_signals = out
    return out


def signals_to_json(signals: List[IndiaSignal]) -> str:
    from dataclasses import asdict
    return json.dumps([asdict(s) for s in signals], ensure_ascii=False)
