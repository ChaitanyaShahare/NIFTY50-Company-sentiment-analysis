"""
LLM financial extractor (Gemini fallback).

Called when rule-based extraction finds too few metrics, or to gap-fill a few
missing core metrics.  Prompts are written for Ind AS statements of Indian
listed companies and ask the model to report the unit actually declared in
the statement, so the value can be converted to ₹ crore explicitly.
"""
from typing import Dict, List, Optional

from ..common.llm import gemini, parse_json
from ..common.units import BASE_UNIT, canonical_unit, convert
from .schema import MONEY_FIELDS, PER_SHARE_FIELDS

_FIELDS_BY_TEMPLATE: Dict[str, List[str]] = {
    "corporate": [
        "revenue", "other_income", "total_income", "employee_benefits_expense", "interest_expense",
        "depreciation_amortization", "profit_before_exceptional", "exceptional_items",
        "profit_before_tax", "tax_expense", "net_income", "net_income_owners", "eps_diluted",
        "total_assets", "total_equity", "equity_share_capital", "other_equity",
        "cash_and_equivalents", "short_term_debt", "long_term_debt",
        "operating_cash_flow", "investing_cash_flow", "financing_cash_flow", "capex",
    ],
    "nbfc": [
        "revenue", "interest_earned", "interest_expense", "impairment_on_financial_instruments",
        "profit_before_tax", "tax_expense", "net_income", "eps_diluted",
        "total_assets", "total_equity", "total_debt", "advances", "operating_cash_flow",
    ],
    "bank": [
        "interest_earned", "other_income", "interest_expended", "operating_expenses",
        "provisions_contingencies", "net_income", "eps_diluted", "total_assets",
        "equity_share_capital", "other_equity", "deposits", "advances", "total_debt",
    ],
    "insurer": [
        "gross_written_premium", "net_premium", "profit_before_tax", "net_income",
        "eps_diluted", "total_assets", "equity_share_capital", "other_equity",
    ],
}

_LABEL_HINTS = {
    "revenue": "Revenue from operations",
    "interest_expense": "Finance costs",
    "depreciation_amortization": "Depreciation and amortisation expense",
    "profit_before_exceptional": "Profit before exceptional items and tax",
    "exceptional_items": "Exceptional items (negative if a charge)",
    "net_income": "Profit for the year / Net profit for the year (PAT)",
    "net_income_owners": "Profit attributable to owners of the parent",
    "short_term_debt": "Current borrowings",
    "long_term_debt": "Non-current borrowings",
    "total_debt": "Total borrowings (incl. debt securities and subordinated liabilities)",
    "capex": "Purchase of property, plant and equipment (positive number)",
    "interest_earned": "Interest earned / Interest income",
    "interest_expended": "Interest expended",
    "provisions_contingencies": "Provisions and contingencies",
    "advances": "Advances (banks) / Loans (NBFCs)",
    "net_premium": "Premium earned (net)",
    "eps_diluted": "Diluted EPS in rupees per share",
}

_PROMPT = """\
You extract figures from the financial statements of an Indian listed company prepared under Ind AS
(banks: Third Schedule to the Banking Regulation Act; insurers: IRDAI formats).

Company (NSE symbol): {company}
Fiscal year: {fy} (April–March)
Statement basis: {basis}

--- FINANCIAL STATEMENTS ---
{fin_text}

--- MANAGEMENT DISCUSSION & ANALYSIS (context) ---
{mda_text}

Rules:
* Use the CURRENT fiscal year column (normally the first/leftmost figures column; ignore "Note" numbers).
* Report numbers exactly in the unit the statement declares (e.g. "₹ in crore", "₹ in lakhs", "₹ '000").
* Negative numbers in parentheses must be returned as negative.
* Use null when a value is not explicitly stated. Do not compute values.

Return ONLY valid JSON with these keys:
{keys}
  "declared_unit": "<crores|lakhs|millions|thousands|rupees>",
  "confidence": "<high|medium|low>",
  "notes": "<caveats or empty string>"
}}"""


def _keys_block(fields: List[str]) -> str:
    lines = ["{"]
    for f in fields:
        hint = _LABEL_HINTS.get(f, f.replace("_", " "))
        lines.append(f'  "{f}": <number or null>,   // {hint}')
    return "\n".join(lines)


def extract_with_llm(company: str, year: int, fy: str, basis: str, template: str,
                     fin_text: str, mda_text: str,
                     fields: Optional[List[str]] = None) -> Optional[Dict]:
    """Ask Gemini for the template's metrics (or `fields`). Returns raw dict or None."""
    fields = fields or _FIELDS_BY_TEMPLATE.get(template, _FIELDS_BY_TEMPLATE["corporate"])
    prompt = _PROMPT.format(company=company, fy=fy, basis=basis,
                            fin_text=fin_text[:12000], mda_text=mda_text[:1500],
                            keys=_keys_block(fields))
    try:
        return parse_json(gemini(prompt, max_tokens=1500, json_mode=True, cache=True,
                                 label=f"{company} {fy}"))
    except Exception as exc:  # noqa: BLE001
        print(f"  [Gemini] Financial extraction failed for {company} {year}: {exc}", flush=True)
        return None


def fill_gaps_with_llm(company: str, year: int, fy: str, basis: str, template: str,
                       fin_text: str, mda_text: str, missing_fields: list) -> Optional[Dict]:
    """Ask Gemini only for the listed missing fields."""
    if not missing_fields:
        return None
    return extract_with_llm(company, year, fy, basis, template, fin_text, mda_text, fields=list(missing_fields))


def apply_llm_results(raw: Dict, record, fill_only_null: bool = False) -> int:
    """
    Write LLM values into `record`, converting monetary fields from the
    declared unit to ₹ crore.  Returns the number of fields written.
    """
    unit = canonical_unit(str(raw.get("declared_unit") or "")) or record.reported_unit or BASE_UNIT
    confidence = raw.get("confidence", "medium")
    hits = 0
    for field, val in raw.items():
        if field in ("declared_unit", "confidence", "notes") or not hasattr(record, field):
            continue
        if field not in MONEY_FIELDS and field not in PER_SHARE_FIELDS:
            continue
        if fill_only_null and getattr(record, field, None) is not None:
            continue
        if val is None:
            continue
        try:
            v = float(val)
        except (TypeError, ValueError):
            continue
        if field in MONEY_FIELDS:
            v = convert(v, unit, BASE_UNIT)
            if field == "capex":
                v = abs(v)
        setattr(record, field, round(v, 4))
        record.set_source(field, "financial_statements", "llm", confidence)
        hits += 1
    if not record.reported_unit:
        record.reported_unit = unit
    return hits
