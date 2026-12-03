"""
Financial extractor for Ind AS annual reports.

Rule-based extraction of statement line items from the section JSON written by
ingestion, with an LLM fallback (see llm_extractor) when too few core metrics
are found.

Design
------
* Primary basis is CONSOLIDATED ("financial_statements" section).  When a
  company publishes no consolidated statements, the standalone statements are
  used and the record's `basis` says so.  A handful of standalone figures are
  always stored in `record.standalone` for reference.
* Line-item labels follow Schedule III of the Companies Act, 2013:
    - corporate : Division II (Ind AS, non-financial companies)
    - nbfc      : Division III (Ind AS, NBFCs)
    - bank      : Third Schedule to the Banking Regulation Act, 1949
    - insurer   : IRDAI formats (Revenue / Profit and Loss / Balance Sheet)
* Columns: Indian statements present the current year first (left), then the
  previous year.  Column order is still detected from header lines such as
  "Year ended 31.03.2025  Year ended 31.03.2024" or "2024-25  2023-24".
* Numbers: Indian digit grouping (12,34,567.89), negatives in parentheses,
  "-" for nil (stored as 0), "Note" reference columns skipped.
* Units: the declared unit ("₹ in crore", "Rs. lakhs", "₹ '000") is detected
  and every monetary value is converted to ₹ crore.  EPS stays in rupees.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from ..common.fiscal import header_years
from ..common.units import BASE_UNIT, UNIT_FACTORS, canonical_unit, detect_unit
from .schema import MONEY_FIELDS, CompanyYearRecord

# ── LLM fallback trigger ──────────────────────────────────────────────────────
MIN_REGEX_HITS = 5

CORE_METRICS = [
    "revenue", "net_income", "profit_before_tax", "total_assets",
    "total_equity", "operating_cash_flow",
]

# ── Label patterns (case-insensitive; matched against a whole table row / line)
# ^ anchors are applied to the row text after the leading "(i)", "a)" or "I."
# enumerators are removed (see _strip_enumerator).

_FROM_OR_USED = r"(?:\(?used\s+in\)?|from|generated\s+(?:from|by)|provided\s+by|\(used\s+in\)\s*/\s*from|from\s*/\s*\(used\s+in\)|generated\s+from\s*/\s*\(used\s+in\))"

CORPORATE_LABELS: Dict[str, List[str]] = {
    "revenue": [
        r"^(?:total\s+)?revenue\s+from\s+operations\b(?!\s*:)",
        r"^(?:net\s+)?sales\s*/\s*income\s+from\s+operations\b",
        r"^income\s+from\s+operations\b",
    ],
    "other_income": [r"^other\s+income\b"],
    "total_income": [r"^total\s+income\b(?!\s+from)"],
    "cost_of_materials": [r"^cost\s+of\s+(?:raw\s+)?materials?\s+consumed\b"],
    "purchases_stock_in_trade": [r"^purchases?\s+of\s+(?:stock|traded\s+goods)"],
    "changes_in_inventories": [r"^changes?\s+in\s+inventor(?:y|ies)\b"],
    "employee_benefits_expense": [r"^employee\s+benefits?\s+expenses?\b"],
    "interest_expense": [r"^finance\s+costs?\b"],
    "depreciation_amortization": [
        r"^depreciation(?:\s*,\s*depletion)?\s*(?:and|&)\s*amorti[sz]ation(?:\s+expenses?)?\b(?!\s*\))",
        r"^depreciation\s*,?\s*amorti[sz]ation\s+and\s+(?:impairment|depletion)",
    ],
    "profit_before_exceptional": [
        r"^profit\s*(?:/\s*\(loss\))?\s*before\s+(?:share\s+of\s+[\w\s/(),'’-]{0,80}?)?exceptional\s+items?\s*(?:and|&)\s*tax",
    ],
    "exceptional_items": [r"^exceptional\s+items?\b", r"^exceptional\s+(?:income|gain|loss|charge)"],
    "profit_before_tax": [r"^profit\s*(?:/\s*\(loss\))?\s*before\s+tax(?:ation)?\b"],
    "tax_expense": [r"^total\s+(?:income\s+)?tax\s+expenses?\b", r"^total\s+tax\b",
                    r"^(?:income\s+)?tax\s+expenses?\b(?!\s*[:/(])"],
    "net_income": [
        r"^profit\s*(?:/\s*\(loss\))?\s*for\s+the\s+(?:year|period)\b(?!\s+(?:attributable|from))",
        r"^net\s+profit\s*(?:/\s*\(loss\))?\s*(?:after\s+tax|for\s+the\s+(?:year|period))\b(?!\s+attributable)",
        r"^profit\s*(?:/\s*\(loss\))?\s*after\s+tax(?:ation)?\b(?!\s+attributable)",
    ],
    "net_income_owners": [
        r"^(?:-\s*)?owners\s+of\s+the\s+(?:company|parent|holding\s+company)\b",
        r"^(?:-\s*)?equity\s+(?:share)?holders\s+of\s+the\s+(?:parent|company|holding\s+company)\b",
        r"^(?:-\s*)?shareholders\s+of\s+the\s+company\b",
    ],
    "total_comprehensive_income": [
        r"^total\s+comprehensive\s+income\s*(?:/\s*\(loss\))?\s*for\s+the\s+(?:year|period)\b(?!\s+attributable)",
    ],
    "eps_basic": [r"^basic\b", r"^earnings\s+per\s+(?:equity\s+)?share\s*[-–:]?\s*basic\b"],
    "eps_diluted": [r"^diluted\b", r"^earnings\s+per\s+(?:equity\s+)?share\s*[-–:]?\s*diluted\b"],
    "total_assets": [r"^total\s+assets\b"],
    "total_liabilities": [r"^total\s+liabilities\b(?!\s+and)"],
    "total_equity": [r"^total\s+equity\b(?!\s+and)", r"^total\s+(?:share|stock)holders['’]?\s*(?:equity|funds)\b"],
    "equity_share_capital": [r"^equity\s+share\s+capital\b", r"^share\s+capital\b"],
    "other_equity": [r"^other\s+equity\b"],
    "non_controlling_interest": [r"^non[- ]controlling\s+interests?\b(?!.*profit)"],
    "cash_and_equivalents": [r"^cash\s+and\s+cash\s+equivalents\b(?!\s+(?:at|as\s+at|at\s+the))"],
    "borrowings": [r"^borrowings\b", r"^(?:long|short)[- ]term\s+borrowings\b"],
    "operating_cash_flow": [rf"^net\s+cash\s+(?:flows?\s+)?{_FROM_OR_USED}\s+operating\s+activities\b"],
    "investing_cash_flow": [rf"^net\s+cash\s+(?:flows?\s+)?{_FROM_OR_USED}\s+investing\s+activities\b"],
    "financing_cash_flow": [rf"^net\s+cash\s+(?:flows?\s+)?{_FROM_OR_USED}\s+financing\s+activities\b"],
    "capex": [
        r"^(?:payments?\s+for\s+)?(?:purchase|acquisition)s?\s+of\s+property,?\s+plant\s+(?:and|&)\s+equipment",
        r"^(?:payments?\s+for\s+)?(?:purchase|acquisition)s?\s+of\s+(?:fixed|tangible)\s+assets",
        r"^capital\s+expenditure\s+on\s+(?:property|fixed)",
        r"^expenditure\s+on\s+property,?\s+plant",
    ],
    "rd_expense": [r"^research\s+(?:and|&)\s+development\s+(?:expenses?|expenditure)\b"],
}

NBFC_LABELS: Dict[str, List[str]] = {
    **CORPORATE_LABELS,
    "revenue": [r"^total\s+revenue\s+from\s+operations\b", r"^revenue\s+from\s+operations\b(?!\s*:)"],
    "interest_earned": [r"^interest\s+income\b"],
    "impairment_on_financial_instruments": [r"^impairment\s+on\s+financial\s+instruments\b"],
    "borrowings": [
        r"^debt\s+securities\b",
        r"^borrowings\s*\(other\s+than\s+debt\s+securities\)",
        r"^subordinated\s+liabilities\b",
    ],
    "deposits": [r"^deposits\b"],
    "advances": [r"^loans\b"],
}

BANK_LABELS: Dict[str, List[str]] = {
    "interest_earned": [r"^interest\s+earned\b"],
    "other_income": [r"^other\s+income\b"],
    "interest_expended": [r"^interest\s+expended\b"],
    "operating_expenses": [r"^operating\s+expenses\b"],
    "provisions_contingencies": [r"^provisions\s+(?:and|&)\s+contingencies\b"],
    "net_income": [
        r"^net\s+profit\s*(?:/\s*\(loss\))?\s*for\s+the\s+(?:year|period)\b(?!\s+attributable)",
        r"^(?:consolidated\s+)?net\s+profit\s*(?:/\s*\(loss\))?\s*(?:for\s+the\s+year\s+)?attributable\s+to\s+the\s+group\b",
    ],
    "eps_basic": CORPORATE_LABELS["eps_basic"],
    "eps_diluted": CORPORATE_LABELS["eps_diluted"],
    "equity_share_capital": [r"^capital\b"],
    "other_equity": [r"^reserves\s+(?:and|&)\s+surplus\b"],
    "non_controlling_interest": [r"^minority\s+interest\b"],
    "deposits": [r"^deposits\b"],
    "borrowings": [r"^borrowings\b"],
    "advances": [r"^advances\b"],
    "cash_and_equivalents": [r"^cash\s+and\s+balances\s+with\s+(?:the\s+)?reserve\s+bank"],
    "total_assets": [r"^total\s+assets\b", r"^total\b(?!\s+(?:income|expenditure|comprehensive|equity|liabilities))"],
    "operating_cash_flow": CORPORATE_LABELS["operating_cash_flow"],
    "investing_cash_flow": CORPORATE_LABELS["investing_cash_flow"],
    "financing_cash_flow": CORPORATE_LABELS["financing_cash_flow"],
}

INSURER_LABELS: Dict[str, List[str]] = {
    "gross_written_premium": [r"^(?:gross\s+)?premiums?\s+(?:earned\s*)?(?:[-–—]\s*)?gross\b", r"^gross\s+premium\s+income\b"],
    "net_premium": [r"^premiums?\s+earned\s*(?:[-–—]\s*)?\(?net\)?\b", r"^net\s+premium(?:\s+income)?\b"],
    "net_income": [
        r"^profit\s*(?:/\s*\(loss\))?\s*after\s+tax\b",
        r"^profit\s*(?:/\s*\(loss\))?\s*for\s+the\s+(?:year|period)\b(?!\s+attributable)",
    ],
    "profit_before_tax": [r"^profit\s*(?:/\s*\(loss\))?\s*before\s+tax\b"],
    "eps_basic": CORPORATE_LABELS["eps_basic"],
    "eps_diluted": CORPORATE_LABELS["eps_diluted"],
    "equity_share_capital": [r"^share\s+capital\b"],
    "other_equity": [r"^reserves\s+(?:and|&)\s+surplus\b"],
    "borrowings": [r"^borrowings\b"],
    "total_assets": [r"^total\s+assets\b", r"^total\b(?!\s+(?:income|expenditure|comprehensive|equity|\(a\)|\(b\)))"],
    "operating_cash_flow": CORPORATE_LABELS["operating_cash_flow"],
    "investing_cash_flow": CORPORATE_LABELS["investing_cash_flow"],
    "financing_cash_flow": CORPORATE_LABELS["financing_cash_flow"],
}

TEMPLATE_LABELS = {
    "corporate": CORPORATE_LABELS,
    "nbfc": NBFC_LABELS,
    "bank": BANK_LABELS,
    "insurer": INSURER_LABELS,
}

# Backwards-compatible name
METRIC_LABELS = CORPORATE_LABELS


def labels_for(template: str) -> Dict[str, List[str]]:
    return TEMPLATE_LABELS.get(template, CORPORATE_LABELS)


# ── Line normalisation & number parsing ───────────────────────────────────────

_ENUM_RE = re.compile(r"^\s*(?:\(?[ivxlc]{1,5}\)|\(?[a-z]\)|[ivxlc]{1,5}\.|[A-Z]\.|\d{1,2}\.(?!\d)|[-–•●▪]\s)\s*", re.I)
_NOTE_REF_RE = re.compile(
    r"\(\s*(?:refer\s+)?note\s*(?:no\.?\s*)?[\d.]+(?:\s*\([a-z]+\))?(?:\s*(?:and|&|,)\s*[\d.]+)*\s*\)"
    r"|\bnote\s*(?:no\.?\s*)?\d+(?:\.\d+)*(?:\s*\([a-z]+\))?", re.I)
_FY_TOKEN_RE = re.compile(
    r"(?:FY\s*)?(?:19|20)\d{2}\s*[-–]\s*\d{2,4}\b"
    r"|\b\d{1,2}[./-]\d{1,2}[./-](?:19|20)?\d{2}\b"
    r"|\b(?:march|april|december|june|september)\s+\d{1,2}(?:st|nd|rd|th)?,?\s+(?:19|20)\d{2}"
    r"|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:march|april|december|june|september),?\s+(?:19|20)\d{2}", re.I)
_CURRENCY_RE = re.compile(r"₹|\brs\.?(?=\s|\d|$)|\binr\b|`", re.I)
_UNIT_PAREN_RE = re.compile(r"\(\s*(?:in\s+)?(?:crores?|lakhs?|millions?|'000|’000)\s*\)", re.I)

_NUM_TOKEN_RE = re.compile(
    r"\(\s*(?P<par>[\d,]*\.?\d+)\s*\)"                       # (1,234.5) → negative
    r"|(?<![\w.,])(?P<neg>[-−–—])\s?(?P<negv>[\d,]*\.?\d+)"  # -1,234 / −1,234 → negative
    r"|(?<![\w.,])(?P<pos>\d[\d,]*(?:\.\d+)?)(?![\w])"       # 1,23,456.7
    r"|(?<!\S)(?P<nil>[-–—])(?!\S)"                           # lone dash = nil → 0
)


# Schedule III P&L lines are often numbered with bare roman numerals or capital
# letters and no punctuation: "I Revenue from operations", "XV Profit for the year".
_BARE_ENUM_RE = re.compile(r"^\s*(?:[IVX]{1,5}|[A-H])\s+(?=[A-Z(])")


def _strip_enumerator(text: str) -> str:
    text = _BARE_ENUM_RE.sub("", text, count=1)
    return _ENUM_RE.sub("", text, count=1)


# Schedule III formula references after a label: "(III-IV+V)", "(VII - VIII)", "(X+XIV)"
_FORMULA_REF_RE = re.compile(r"\(\s*[IVXA-H]{1,5}(?:\s*[-+–]\s*[IVXA-H]{1,5})+\s*\)")


_SPLIT_DIGIT_RE = re.compile(r"(?<=\d,\d\d) (?=\d\b)|(?<=\d,\d) (?=\d\d\b)")


def _clean_line(text: str) -> str:
    t = _FORMULA_REF_RE.sub(" ", text)
    t = _NOTE_REF_RE.sub(" ", t)
    t = _FY_TOKEN_RE.sub(" ", t)
    t = _UNIT_PAREN_RE.sub(" ", t)
    t = _CURRENCY_RE.sub(" ", t)
    # A digit pushed out of its group by the PDF: "1,82,37 2" -> "1,82,372"
    t = _SPLIT_DIGIT_RE.sub("", t)
    return re.sub(r"\(\s*\)", " ", t)


def _is_year_token(raw: str) -> bool:
    return len(raw) == 4 and raw.isdigit() and 1990 <= int(raw) <= 2100


def _numbers(text: str) -> List[float]:
    """All numeric tokens in a cleaned line, in column order."""
    out: List[float] = []
    for m in _NUM_TOKEN_RE.finditer(_clean_line(text)):
        if m.group("nil"):
            out.append(0.0)
            continue
        raw = m.group("par") or m.group("negv") or m.group("pos")
        if raw is None:
            continue
        compact = raw.replace(",", "")
        if m.group("pos") and "," not in raw and _is_year_token(compact):
            continue
        try:
            v = float(compact)
        except ValueError:
            continue
        out.append(-v if (m.group("par") or m.group("neg")) else v)
    return out


def _skip_note_column(vals: List[float]) -> List[float]:
    """
    Drop a leading Note-number column: a small value (< 100) followed by a
    value at least 50× larger.  "Revenue from operations 24 2,45,678 2,10,111".
    """
    if len(vals) >= 2 and vals[0] != 0 and 0 < abs(vals[0]) < 100 and abs(vals[1]) >= abs(vals[0]) * 50:
        return vals[1:]
    # Several note references: "Total tax expense 49, 50 & 35,543.6 27,720.3"
    k = 0
    while k < len(vals) - 1 and float(vals[k]).is_integer() and 0 < vals[k] < 100:
        k += 1
    if 2 <= k < len(vals) and abs(vals[k]) >= max(vals[:k]) * 50:
        return vals[k:]
    return vals


def _first_number(text: str) -> Optional[float]:
    vals = _skip_note_column(_numbers(text))
    return vals[0] if vals else None


def _pick(vals: List[float], current_year_is_last: bool) -> Optional[float]:
    vals = _skip_note_column(vals)
    if not vals:
        return None
    return vals[-1] if current_year_is_last else vals[0]


# ── Statement slicing ─────────────────────────────────────────────────────────

_HEAD = r"(?im)^\s*(?:consolidated\s+|standalone\s+)?"
_BS_RE = re.compile(_HEAD + r"balance\s+sheet\b")
_PL_RE = re.compile(_HEAD + r"(?:statement\s+of\s+profit\s+and\s+loss|profit\s+and\s+loss\s+account|revenue\s+account)\b")
_CF_RE = re.compile(_HEAD + r"(?:statement\s+of\s+cash\s+flows?|cash\s+flow\s+statement)\b")
_SOCE_RE = re.compile(_HEAD + r"statement\s+of\s+changes\s+in\s+equity\b")


def _slices(text: str) -> Dict[str, str]:
    """Split a statements section into balance sheet / P&L / cash flow text."""
    marks = []
    for key, rx in (("bs", _BS_RE), ("pl", _PL_RE), ("cf", _CF_RE), ("soce", _SOCE_RE)):
        # Use the LAST heading occurrence that is followed by substantial text:
        # earlier hits are often index pages or running headers.
        hits = [m.start() for m in rx.finditer(text)]
        if hits:
            marks.append((hits[0], key))
    marks.sort()
    out = {"all": text}
    for i, (pos, key) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        out.setdefault(key, text[pos:end])
    for k in ("bs", "pl", "cf"):
        out.setdefault(k, text)
    return out


# ── Searches ──────────────────────────────────────────────────────────────────

def _compile(patterns: List[str]) -> List[re.Pattern]:
    # Whitespace between label words is optional: some PDF pages lose every
    # space ("Profitaftertax 19,332.36").
    return [re.compile(p.replace(r"\s+", r"\s*"), re.IGNORECASE) for p in patterns]


# Words split by the PDF: "PROFIT FOR THE Y EAR", "T he".
_SPLIT_CAPS_RE = re.compile(r"\b([A-Z]) (?=[A-Z]{2,}\b)")
_SPLIT_THE_RE = re.compile(r"\bT he\b")


_CAPS_GAP_RE = re.compile(r"(?<=[A-Z]) (?=[A-Z])")


def _normalise_label_text(line: str) -> str:
    letters = [c for c in line if c.isalpha()]
    if len(letters) >= 6 and sum(c.isupper() for c in letters) / len(letters) > 0.9:
        # ALL-CAPS line with words split anywhere ("PROFIT FOR TH E Y EAR"):
        # drop the gaps; label patterns allow optional whitespace.
        return _CAPS_GAP_RE.sub("", line)
    line = _SPLIT_CAPS_RE.sub(r"\1", line)
    return _SPLIT_THE_RE.sub("The", line)


def _search_text(text: str, patterns: List[str], *, min_value: Optional[float] = None,
                 take_absolute: bool = False, current_year_is_last: bool = False,
                 all_matches: bool = False, midline: bool = False):
    """
    Return (value, pattern) for the first line matching the highest-priority
    pattern that yields a usable number.  Patterns are tried in list order, so
    "Profit for the year" wins over an earlier "Profit after tax" line (which
    is before the share of associates / joint ventures).  With
    all_matches=True, return every match of every pattern in line order.
    """
    lines = [_strip_enumerator(_normalise_label_text(ln.strip())) for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and len(ln) <= 220]
    if midline:
        # Label may follow other text on the line (two-page spreads merged).
        patterns = [r"(?:^|(?<=[\s)]))" + p[1:] if p.startswith("^") else p for p in patterns]
    compiled = _compile(patterns)

    def value(line: str, m: re.Match) -> Optional[float]:
        val = _pick(_numbers(line[m.end():]), current_year_is_last)
        if val is None or (min_value is not None and abs(val) < min_value and val != 0):
            return None
        return abs(val) if take_absolute else val

    if all_matches:
        found = []
        for line in lines:
            for pat in compiled:
                m = pat.search(line)
                if m:
                    v = value(line, m)
                    if v is not None:
                        found.append((v, pat.pattern))
                    break
        return found
    for pat in compiled:
        for line in lines:
            m = pat.search(line)
            if m:
                v = value(line, m)
                if v is not None:
                    return v, pat.pattern
    return None


def _search_tables(tables: List[Dict], patterns: List[str], *, min_value: Optional[float] = None,
                   take_absolute: bool = False, current_year_is_last: bool = False):
    """
    Search pdfplumber rows ({"page", "rows": [[cell, ...]]}) for a label, trying
    patterns in priority order.  Rows with 1-8 value cells are preferred over
    very wide cross-entity tables.
    """
    rows = []
    for tbl in tables or []:
        for row in tbl.get("rows", []):
            cells = [c for c in (row or []) if c is not None]
            if not cells:
                continue
            label = _strip_enumerator((cells[0] or "").strip())
            if label and len(label) <= 220:
                rows.append((label, cells))
    for pat in _compile(patterns):
        wide = None
        for label, cells in rows:
            m = pat.search(label)
            if not m:
                continue
            vals = _numbers(label[m.end():] + " " + " ".join(c for c in cells[1:] if c))
            val = _pick(vals, current_year_is_last)
            if val is None or (min_value is not None and abs(val) < min_value and val != 0):
                continue
            if take_absolute:
                val = abs(val)
            if len(vals) <= 8:
                return val, pat.pattern
            if wide is None:
                wide = (val, pat.pattern)
        if wide is not None:
            return wide
    return None


# ── Column order and unit detection ───────────────────────────────────────────

def detect_year_column_position(text: str, report_year: int) -> str:
    """
    'first' when the report's fiscal year is the leftmost column, 'last' when
    rightmost, 'unknown' when no header line was found.  Header lines are lines
    that carry two or more fiscal-year tokens and few other numbers.
    """
    for line in text.split("\n")[:4000]:
        if len(line) > 160:
            continue
        years = header_years(line)
        if len(years) < 2 or report_year not in years:
            continue
        # Reject data rows that merely contain dates
        other = _numbers(_FY_TOKEN_RE.sub(" ", line))
        if len(other) > len(years):
            continue
        idx = years.index(report_year)
        return "last" if idx == len(years) - 1 and idx != 0 else "first"
    return "unknown"


def detect_unit_from_text(text: str) -> Optional[str]:
    """Declared statement unit ('crores', 'lakhs', 'millions', 'thousands') or None."""
    return detect_unit(text, max_chars=20000)


# ── Main extraction ───────────────────────────────────────────────────────────

# Labels too generic to accept mid-line ("Owners of the Company", "Basic",
# "Capital"): on a merged two-page spread they pick up the wrong row.
_NO_MIDLINE = {"net_income_owners", "eps_basic", "eps_diluted", "equity_share_capital",
               "non_controlling_interest", "other_equity"}

_STANDALONE_KEEP = ["revenue", "net_income", "profit_before_tax", "total_assets",
                    "total_equity", "total_debt", "interest_earned", "net_premium"]


def _extract_basis(text: str, tables: List[Dict], notes_text: str, template: str,
                   year: int, located: Optional[Dict[str, str]] = None
                   ) -> Tuple[Dict[str, float], Dict[str, Tuple[str, str]], Optional[str]]:
    """
    Extract every label for one basis.  Returns (values in REPORTED unit,
    {metric: (source, method)}, reported_unit).

    located : {"pl", "bs", "cf", "ra": page text} from statement_locator.  When
              given, line items are read only from those pages and `text` is
              the concatenation of them.
    """
    labels = labels_for(template)
    unit = detect_unit_from_text(text) or detect_unit_from_text(notes_text) or BASE_UNIT
    per_crore = UNIT_FACTORS[BASE_UNIT] / UNIT_FACTORS[canonical_unit(unit) or BASE_UNIT]
    big = 50 * per_crore      # filters page numbers / note refs for large items
    col_last = detect_year_column_position(text[:60000], year) == "last"
    if located:
        pl = "\n".join(located.get(k, "") for k in ("pl", "ra") if located.get(k))
        sl = {"all": text, "pl": pl or text, "bs": located.get("bs") or text, "cf": located.get("cf") or text}
    else:
        sl = _slices(text)

    where = {   # which statement slice each metric lives in
        "bs": {"total_assets", "total_liabilities", "total_equity", "equity_share_capital",
               "other_equity", "non_controlling_interest", "cash_and_equivalents",
               "deposits", "advances"},
        "cf": {"operating_cash_flow", "investing_cash_flow", "financing_cash_flow", "capex"},
    }
    mins = {"revenue": big, "total_assets": big, "total_equity": big, "interest_earned": big,
            "net_premium": big, "gross_written_premium": big, "deposits": big, "advances": big}
    absolute = {"capex", "depreciation_amortization", "interest_expense", "employee_benefits_expense",
                "tax_expense", "interest_expended", "operating_expenses", "cost_of_materials",
                "purchases_stock_in_trade"}

    values: Dict[str, float] = {}
    sources: Dict[str, Tuple[str, str]] = {}
    for metric, pats in labels.items():
        if metric == "borrowings":
            continue
        slice_key = "bs" if metric in where["bs"] else "cf" if metric in where["cf"] else "pl"
        kw = dict(min_value=mins.get(metric), take_absolute=metric in absolute,
                  current_year_is_last=col_last)
        if located:
            # Located statement pages: their text is the most reliable source.
            # Tables come last (pdfplumber mangles two-page spreads), and a
            # mid-line label is accepted for spreads ("... 3,636,560 Profit for
            # the year 122,874 83,052").
            res = _search_text(sl[slice_key], pats, **kw)
            method = "regex"
            if res is None and metric not in _NO_MIDLINE:
                res = _search_text(sl[slice_key], pats, midline=True, **kw)
            if res is None:
                res, method = _search_tables(tables, pats, **kw), "table"
        else:
            res = _search_tables(tables, pats, **kw)
            method = "table"
            if res is None:
                res = _search_text(sl[slice_key], pats, **kw) or _search_text(sl["all"], pats, **kw)
                method = "regex"
        if res is None and metric in ("eps_basic", "eps_diluted", "total_equity"):
            res = _search_text(notes_text, pats, **kw)
            method = "regex-notes"
        if res is not None:
            values[metric] = res[0]
            sources[metric] = (slice_key, method)

    # Borrowings: Schedule III lists non-current first, then current.
    if "borrowings" in labels:
        hits = _search_text(sl["bs"], labels["borrowings"], take_absolute=True,
                            current_year_is_last=col_last, all_matches=True) or []
        if template in ("nbfc", "bank", "insurer"):
            if hits:
                values["total_debt"] = sum(v for v, _ in hits)
                sources["total_debt"] = ("bs", "regex-sum")
        else:
            if len(hits) >= 1:
                values["long_term_debt"] = hits[0][0]
                sources["long_term_debt"] = ("bs", "regex")
            if len(hits) >= 2:
                values["short_term_debt"] = hits[1][0]
                sources["short_term_debt"] = ("bs", "regex")

    _sanity(values, sources)

    # Bank/insurer equity = capital + reserves (no "Total equity" line)
    if template in ("bank", "insurer") and "total_equity" not in values:
        if "equity_share_capital" in values and "other_equity" in values:
            values["total_equity"] = values["equity_share_capital"] + values["other_equity"]
            sources["total_equity"] = ("bs", "derived")

    # Cost of revenue = materials + purchases + change in inventories (corporate)
    if "cost_of_materials" in values or "purchases_stock_in_trade" in values:
        values["cost_of_revenue"] = (values.pop("cost_of_materials", 0.0)
                                     + values.pop("purchases_stock_in_trade", 0.0)
                                     + values.pop("changes_in_inventories", 0.0))
        sources["cost_of_revenue"] = ("pl", "derived")
    else:
        values.pop("changes_in_inventories", None)

    return values, sources, canonical_unit(unit) or BASE_UNIT


_NONZERO = {"revenue", "total_income", "total_assets", "total_equity", "interest_earned", "tax_expense",
            "net_premium", "gross_written_premium", "net_income", "net_income_owners"}


def _sanity(values: Dict[str, float], sources: Dict) -> None:
    """
    Drop values that cannot be right for a large listed company, so a gap is
    reported (and can be filled) instead of a wrong number being stored.
    """
    for k in list(values):
        if k in _NONZERO and values[k] == 0:
            values.pop(k)
            sources.pop(k, None)
    ni, own = values.get("net_income"), values.get("net_income_owners")
    if ni is not None and own is not None:
        # Owners' share has the same sign as group profit and is not much larger
        if (ni > 0 > own) or (ni < 0 < own) or abs(own) > abs(ni) * 1.5 + 1:
            values.pop("net_income_owners")
            sources.pop("net_income_owners", None)
    tax, pbt = values.get("tax_expense"), values.get("profit_before_tax")
    if tax is not None and pbt is not None and abs(pbt) > 0 and abs(tax) < abs(pbt) * 0.01:
        # a note number ("Tax expense 29") rather than the charge
        values.pop("tax_expense")
        sources.pop("tax_expense", None)
    ta, te = values.get("total_assets"), values.get("total_equity")
    if ta is not None and te is not None and te > ta:
        values.pop("total_equity")
        sources.pop("total_equity", None)
    rev, ti = values.get("revenue"), values.get("total_income")
    if rev is not None and ti is not None and rev > ti * 1.01:
        values.pop("total_income")
        sources.pop("total_income", None)


def _to_crore(values: Dict[str, float], unit: str) -> Dict[str, float]:
    factor = UNIT_FACTORS[unit] / UNIT_FACTORS[BASE_UNIT]
    out = {}
    for k, v in values.items():
        out[k] = round(v * factor, 4) if k in MONEY_FIELDS else v
    return out


def extract_financials_regex(
    sections: Dict[str, str],
    company: str,
    year: int,
    record: CompanyYearRecord,
    section_tables: Optional[Dict[str, List]] = None,
    pages: Optional[List[str]] = None,
) -> int:
    """
    Rule-based extraction into `record` (values stored in ₹ crore).

    pages          : full report text split by page (optional).  When given,
                     statement_locator finds the primary statement pages and
                     line items are read from those pages only; otherwise the
                     rough ingestion sections are searched.

    sections       : {section_name: text} from the ingestion JSON
    section_tables : {section_name: [{"page", "rows"}]} (optional)
    Returns the number of metrics extracted on the primary basis.
    """
    section_tables = section_tables or {}
    template = record.statement_template or "corporate"

    located = None
    if pages:
        from .statement_locator import locate
        found = locate(pages)
        located = {b: sp for b, sp in found.items() if sp.usable}
        if not located:
            # Single-entity reports often don't say "standalone" in page heads;
            # take whatever basis the statements were found under.
            located = {b: sp for b, sp in found.items() if sp.found("pl")}

    def _tables_on(section: str, sp) -> List[Dict]:
        """pdfplumber tables restricted to the located pages (1-based page numbers)."""
        wanted = {i + 1 for i in sp.page_text}
        return [t for t in section_tables.get(section, []) if t.get("page") in wanted]

    cons_text = sections.get("financial_statements", "")
    sa_text = sections.get("standalone_financial_statements", "")
    if located:
        # Consolidated is primary whenever it exists; a company without
        # subsidiaries publishes standalone statements only.
        has_consolidated = "consolidated" in located
        record.basis = "consolidated" if has_consolidated else "standalone"
        sp = located[record.basis]
        primary = ("financial_statements" if has_consolidated else "standalone_financial_statements",
                   "notes_to_financial_statements" if has_consolidated else "standalone_notes")
        text = sp.combined
        tables = _tables_on(primary[0], sp) + _tables_on(
            "standalone_financial_statements" if has_consolidated else "financial_statements", sp)
        values, sources, unit = _extract_basis(text, tables, sections.get(primary[1], ""), template, year,
                                               located=sp.text)
        sources = {k: (f"p{min(sp.pages.get(src, [0])) + 1}:{src}", m) for k, (src, m) in sources.items()}
    else:
        has_consolidated = len(cons_text) >= 2000 or (bool(cons_text) and len(sa_text) < 2000)
        if has_consolidated:
            primary = ("financial_statements", "notes_to_financial_statements")
            record.basis = "consolidated"
        else:
            primary = ("standalone_financial_statements", "standalone_notes")
            record.basis = "standalone"
        text = sections.get(primary[0], "")
        values, sources, unit = _extract_basis(
            text, section_tables.get(primary[0], []), sections.get(primary[1], ""), template, year)
    record.reported_unit = unit
    values = _to_crore(values, unit)

    hits = 0
    for metric, val in values.items():
        if hasattr(record, metric):
            setattr(record, metric, round(val, 4))
            src, method = sources.get(metric, ("pl", "regex"))
            record.set_source(metric, f"{primary[0]}:{src}", method,
                              "medium" if method.startswith("derived") else "high")
            hits += 1
    record.currency, record.unit = "INR", BASE_UNIT

    # Secondary basis: keep a few standalone figures for reference
    sa_vals = None
    if located and has_consolidated and "standalone" in located:
        sp = located["standalone"]
        sa_vals, _, sa_unit = _extract_basis(
            sp.combined, _tables_on("standalone_financial_statements", sp) + _tables_on("financial_statements", sp),
            sections.get("standalone_notes", ""), template, year, located=sp.text)
    elif not located and has_consolidated and len(sa_text) >= 2000:
        sa_vals, _, sa_unit = _extract_basis(
            sa_text, section_tables.get("standalone_financial_statements", []),
            sections.get("standalone_notes", ""), template, year)
    if sa_vals is not None:
        sa_vals = _to_crore(sa_vals, sa_unit)
        if "long_term_debt" in sa_vals or "short_term_debt" in sa_vals:
            sa_vals.setdefault("total_debt", sa_vals.get("long_term_debt", 0) + sa_vals.get("short_term_debt", 0))
        record.standalone = {k: round(v, 2) for k, v in sa_vals.items() if k in _STANDALONE_KEEP}

    return hits
