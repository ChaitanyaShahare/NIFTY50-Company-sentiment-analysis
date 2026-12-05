"""
Indian fiscal-year and fiscal-quarter helpers.

Indian companies report for the year 1 April – 31 March.  A fiscal year is
identified throughout the codebase by the calendar year in which it ENDS:
    fy_end = 2025  ⇔  "FY2024-25"  ⇔  "FY25"  ⇔  year ended 31 March 2025

Quarters follow the same year:
    Q1 = Apr–Jun, Q2 = Jul–Sep, Q3 = Oct–Dec, Q4 = Jan–Mar
    Period(2025, 3)  ⇔  key "FY2025Q3"  ⇔  "Q3 FY25"  ⇔  quarter ended 31 December 2024
An annual period has quarter=None and the key "FY2025".
"""
from __future__ import annotations

import re
from datetime import date
from typing import List, NamedTuple, Optional, Tuple

_MONTHS = ("january|february|march|april|may|june|july|august|september|"
           "october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec")


def fy_label(fy_end: int) -> str:
    """2025 → 'FY2024-25'."""
    return f"FY{fy_end - 1}-{str(fy_end)[-2:]}"


def fy_short(fy_end: int) -> str:
    """2025 → 'FY25'."""
    return f"FY{str(fy_end)[-2:]}"


def fy_dates(fy_end: int) -> Tuple[date, date]:
    """(1 April fy_end-1, 31 March fy_end)."""
    return date(fy_end - 1, 4, 1), date(fy_end, 3, 31)


def fy_of(d: date) -> int:
    """Fiscal year (end-year) that contains calendar date `d`."""
    return d.year + 1 if d.month >= 4 else d.year


def _two_to_four(yy: str, ref: Optional[int] = None) -> int:
    y = int(yy)
    return 2000 + y if y < 80 else 1900 + y


# Ordered most-specific first.  Each returns the fiscal END year.
_PATTERNS: List[Tuple[re.Pattern, callable]] = [
    # FY2024-25, FY 2024-25, 2024-25, 2024–2025
    (re.compile(r"(?:FY\s*)?((?:19|20)\d{2})\s*[-–/]\s*((?:19|20)?\d{2})\b", re.I),
     lambda m: (int(m.group(1)) + 1) if (len(m.group(2)) == 2 and
                                         (int(m.group(1)) + 1) % 100 == int(m.group(2))) or
     (len(m.group(2)) == 4 and int(m.group(2)) == int(m.group(1)) + 1) else None),
    # 31.03.2025, 31/03/2025, 31-03-2025
    (re.compile(r"\b31[./-]0?3[./-]((?:19|20)\d{2})\b"),
     lambda m: int(m.group(1))),
    # March 31, 2025 / 31st March, 2025 / 31 March 2025
    (re.compile(r"\b(?:march\s+31(?:st)?,?\s+|31(?:st)?\s+march,?\s+)((?:19|20)\d{2})\b", re.I),
     lambda m: int(m.group(1))),
    # FY2025 / FY 2025
    (re.compile(r"\bFY\s*((?:19|20)\d{2})\b", re.I),
     lambda m: int(m.group(1))),
    # FY25 / FY'25
    (re.compile(r"\bFY\s*'?(\d{2})\b", re.I),
     lambda m: _two_to_four(m.group(1))),
]


def parse_fy(text: str) -> Optional[int]:
    """
    Return the fiscal end-year mentioned in `text`, or None.

    >>> parse_fy("Annual Report 2024-25")       # → 2025
    >>> parse_fy("year ended 31st March, 2024")  # → 2024
    >>> parse_fy("FY25")                          # → 2025
    """
    if not text:
        return None
    for pat, fn in _PATTERNS:
        for m in pat.finditer(text):
            v = fn(m)
            if v:
                return v
    return None


def fy_from_filename(name: str) -> Optional[int]:
    """
    Fiscal year from a source filename.

    Preferred layout: FY2025_annual_report.pdf (end-year).  Also accepts
    'AR_2024-25.pdf', 'FY25.pdf' and, as a last resort, a bare 4-digit year,
    which is treated as the fiscal END year.
    """
    v = parse_fy(name)
    if v:
        return v
    m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", name)
    return int(m.group(1)) if m else None


# Header tokens that identify one column each in an Ind AS statement.
_HEADER_TOKEN_RE = re.compile(
    r"(?:FY\s*)?(?:19|20)\d{2}\s*[-–]\s*\d{2,4}"         # 2024-25
    r"|\b31[./-]0?3[./-](?:19|20)\d{2}\b"                # 31.03.2025
    r"|(?:march\s+31(?:st)?,?\s+|31(?:st)?\s+march,?\s+)(?:19|20)\d{2}"
    r"|\bFY\s*'?\d{2,4}\b"
    r"|(?<![\d,.])(?:19|20)\d{2}(?![\d,.])",             # bare year
    re.I,
)


def header_years(line: str) -> List[int]:
    """
    Fiscal end-years in the order they appear on a column-header line.
    'Year ended 31.03.2025  Year ended 31.03.2024' → [2025, 2024]
    """
    out: List[int] = []
    for m in _HEADER_TOKEN_RE.finditer(line):
        tok = m.group(0)
        v = parse_fy(tok)
        if v is None:
            try:
                v = int(tok)
            except ValueError:
                continue
        if 1990 <= v <= 2100:
            out.append(v)
    return out


# ═══════════════════════════════════════════════════════════════════════════════
# Quarters and periods
# ═══════════════════════════════════════════════════════════════════════════════

class Period(NamedTuple):
    """A fiscal year (quarter=None) or one fiscal quarter (1-4)."""
    fy_end: int
    quarter: Optional[int] = None

    @property
    def key(self) -> str:
        return period_key(self.fy_end, self.quarter)

    @property
    def is_quarter(self) -> bool:
        return self.quarter is not None

    @property
    def period_type(self) -> str:
        return "quarter" if self.quarter else "annual"

    @property
    def label(self) -> str:
        """'Q3 FY2024-25' or 'FY2024-25'."""
        return f"Q{self.quarter} {fy_label(self.fy_end)}" if self.quarter else fy_label(self.fy_end)

    def __str__(self) -> str:
        return self.key


# Calendar month in which each fiscal quarter ends, and its last day
_Q_END = {1: (6, 30), 2: (9, 30), 3: (12, 31), 4: (3, 31)}
_MONTH_Q = {6: 1, 9: 2, 12: 3, 3: 4}
_MONTH_NUM = {m: i for i, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
     ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
     ("oct", "october"), ("nov", "november"), ("dec", "december")], start=1) for m in names}


def quarter_of(d: date) -> Period:
    """Fiscal quarter containing calendar date `d`: 5 Nov 2024 → Period(2025, 3)."""
    q = ((d.month - 4) % 12) // 3 + 1
    return Period(fy_of(d), q)


def quarter_dates(fy_end: int, quarter: int) -> Tuple[date, date]:
    """(first day, last day) of a fiscal quarter: (2025, 3) → (1 Oct 2024, 31 Dec 2024)."""
    if quarter not in (1, 2, 3, 4):
        raise ValueError(f"quarter must be 1-4, got {quarter!r}")
    end_month, end_day = _Q_END[quarter]
    end_year = fy_end if quarter == 4 else fy_end - 1
    start_month = end_month - 2
    return date(end_year, start_month, 1), date(end_year, end_month, end_day)


def period_key(fy_end: int, quarter: Optional[int] = None) -> str:
    """(2025, 3) → 'FY2025Q3';  (2025, None) → 'FY2025'."""
    return f"FY{fy_end}Q{quarter}" if quarter else f"FY{fy_end}"


def prev_quarter(p: Period) -> Period:
    return Period(p.fy_end - 1, 4) if p.quarter == 1 else Period(p.fy_end, p.quarter - 1)


def next_quarter(p: Period) -> Period:
    return Period(p.fy_end + 1, 1) if p.quarter == 4 else Period(p.fy_end, p.quarter + 1)


def same_quarter_last_year(p: Period) -> Period:
    return Period(p.fy_end - 1, p.quarter)


def quarters_between(start: Period, end: Period) -> List[Period]:
    """Every quarter from `start` to `end` inclusive, in order."""
    out, p = [], start
    while (p.fy_end, p.quarter) <= (end.fy_end, end.quarter):
        out.append(p)
        p = Period(p.fy_end + 1, 1) if p.quarter == 4 else Period(p.fy_end, p.quarter + 1)
    return out


def _yy(v: str) -> int:
    return int(v) if len(v) == 4 else _two_to_four(v)


def _fy_token(tok: str) -> Optional[int]:
    """'25' / '2025' / '2024-25' → fiscal end year."""
    tok = tok.strip()
    m = re.fullmatch(r"((?:19|20)\d{2})\s*[-–/]\s*((?:19|20)?\d{2})", tok)
    if m:
        return parse_fy(tok)
    if re.fullmatch(r"\d{2}|\d{4}", tok):
        return _yy(tok)
    return None


_FY_TOK = r"((?:19|20)\d{2}\s*[-–/]\s*(?:19|20)?\d{2}|(?:19|20)\d{2}|\d{2})(?!\d)"
# Year-to-date / half-year columns are not a single quarter
_YTD_RE = re.compile(r"\b(?:nine|six|9|6)\s*months?\b|\bhalf[- ]year\b|\b(?:9M|H1|H2)\b|year[- ]to[- ]date|\bYTD\b", re.I)

# Explicit quarter forms; each returns Period or None
_Q_PATTERNS = [
    # FY2025Q3 (our key), FY25Q3, FY25 Q3, FY2024-25 Q3
    re.compile(r"\bFY\s*'?" + _FY_TOK + r"\s*[-_ ]?\s*Q([1-4])\b", re.I),
    # Q3 FY25, Q3FY2025, Q3 FY 2024-25, Q3 2024-25, Q3'25
    re.compile(r"\bQ([1-4])\s*[-_ ]?\s*(?:FY\s*)?'?" + _FY_TOK, re.I),
    # 3QFY25
    re.compile(r"\b([1-4])Q\s*FY\s*'?" + _FY_TOK, re.I),
]
# Quarter-end dates
_DATE_NUM_RE = re.compile(r"\b(30|31)[./-](0?[369]|12)[./-]((?:19|20)\d{2})\b")
_DATE_DMY_RE = re.compile(r"\b(30|31)(?:st|th)?\s+(june|september|sept|december|march|jun|sep|dec|mar)\.?,?\s+((?:19|20)\d{2})\b", re.I)
_DATE_MDY_RE = re.compile(r"\b(june|september|sept|december|march|jun|sep|dec|mar)\.?\s+(30|31)(?:st|th)?,?\s+((?:19|20)\d{2})\b", re.I)
# "Dec-24 quarter", "December 2024 quarter", "quarter ended Dec 2024"
_MON_YR_RE = re.compile(r"\b(june|september|sept|december|march|jun|sep|dec|mar)\.?\s*[-'’ ]\s*((?:19|20)?\d{2})\b", re.I)
_QUARTER_WORD_RE = re.compile(r"\bquarter|\bthree\s+months|\b3\s*months|\bQ[1-4]\b", re.I)


def _period_from_month(month: int, year: int, quarter_context: bool) -> Optional[Period]:
    q = _MONTH_Q.get(month)
    if q is None:
        return None
    if q == 4 and not quarter_context:
        return Period(year)                     # "31 March 2025" alone means the fiscal year
    return Period(fy_of(date(year, month, 1)), q)


def parse_period(text: str) -> Optional[Period]:
    """
    Fiscal period mentioned in `text`, or None.

    Quarter forms: "Q3 FY25", "Q3FY2025", "FY2025Q3", "3QFY25", "Q3 2024-25",
    "quarter ended 31 December 2024", "31.12.2024", "December 31, 2024",
    "Dec-24 quarter".  A March date is the fiscal year unless the text says
    quarter / three months.  Year-to-date columns ("Nine months ended …",
    "Half year ended …") return None.  Annual forms fall back to parse_fy:
    "FY2024-25" → Period(2025).
    """
    if not text:
        return None
    for rx in _Q_PATTERNS:
        m = rx.search(text)
        if m:
            a, b = m.group(1), m.group(2)
            q, fy = (int(b), _fy_token(a)) if rx is _Q_PATTERNS[0] else (int(a), _fy_token(b))
            if fy:
                return Period(fy, q)
    if _YTD_RE.search(text):
        return None
    qctx = bool(_QUARTER_WORD_RE.search(text))
    m = _DATE_NUM_RE.search(text)
    if m:
        return _period_from_month(int(m.group(2)), int(m.group(3)), qctx)
    for rx, mon_i, yr_i in ((_DATE_DMY_RE, 2, 3), (_DATE_MDY_RE, 1, 3)):
        m = rx.search(text)
        if m:
            return _period_from_month(_MONTH_NUM[m.group(mon_i).lower()], int(m.group(yr_i)), qctx)
    if qctx:
        m = _MON_YR_RE.search(text)
        if m:
            return _period_from_month(_MONTH_NUM[m.group(1).lower()], _yy(m.group(2)), True)
    fy = parse_fy(text)
    return Period(fy) if fy else None


def period_from_filename(name: str) -> Optional[Period]:
    """
    Period from a source filename: 'FY2025Q3_earnings_call' → Period(2025, 3);
    'FY2025_annual_report' → Period(2025).  Anything without an explicit
    quarter is treated as annual, as fy_from_filename does.
    """
    m = re.search(r"FY((?:19|20)\d{2})Q([1-4])(?![0-9])", name, re.I)
    if m:
        return Period(int(m.group(1)), int(m.group(2)))
    p = parse_period(name.replace("_", " "))
    if p and p.is_quarter:
        return p
    fy = fy_from_filename(name)
    return Period(fy) if fy else None


def parse_period_key(key: str) -> Period:
    """'FY2025Q3' → Period(2025, 3); 'FY2025' → Period(2025).  Raises ValueError otherwise."""
    m = re.fullmatch(r"FY((?:19|20)\d{2})(?:Q([1-4]))?", key.strip(), re.I)
    if not m:
        raise ValueError(f"Not a period key: {key!r}")
    return Period(int(m.group(1)), int(m.group(2)) if m.group(2) else None)


def parse_quarter_input(text: Optional[str]) -> Optional[Period]:
    """Parse CLI quarter input such as 'FY2027Q2' or 'Q2 FY27'; return None if not a valid quarter."""
    if not text:
        return None
    try:
        p = parse_period_key(text.upper().replace(" ", ""))
    except ValueError:
        p = parse_period(text)
    return p if p and p.is_quarter else None
