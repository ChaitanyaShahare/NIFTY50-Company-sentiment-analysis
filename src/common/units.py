"""
INR units: parsing, conversion and display.

Conventions
-----------
* Every monetary value stored in the knowledge base is in **₹ crore**
  (currency="INR", unit="crores").  Records keep both fields so the unit is
  never implicit.
* 1 lakh  = 1,00,000            = 1e5 rupees
* 1 crore = 100 lakh            = 1e7 rupees
* 1 lakh crore = 1e5 crore      = 1e12 rupees
* Million / billion conversions exist only for filings that state figures
  in those units (some subsidiaries and BRSR tables do).
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

CURRENCY = "INR"
BASE_UNIT = "crores"

# Rupees per unit
UNIT_FACTORS = {
    "rupees": 1.0,
    "thousands": 1e3,
    "lakhs": 1e5,
    "millions": 1e6,
    "crores": 1e7,
    "billions": 1e9,
}

_UNIT_ALIASES = {
    "rupee": "rupees", "rupees": "rupees", "inr": "rupees", "rs": "rupees", "₹": "rupees",
    "thousand": "thousands", "thousands": "thousands", "'000": "thousands", "’000": "thousands", "‘000": "thousands", "000s": "thousands",
    "lakh": "lakhs", "lakhs": "lakhs", "lac": "lakhs", "lacs": "lakhs",
    "million": "millions", "millions": "millions", "mn": "millions", "mio": "millions",
    "crore": "crores", "crores": "crores", "cr": "crores", "crs": "crores",
    "billion": "billions", "billions": "billions", "bn": "billions",
}


def canonical_unit(name: Optional[str]) -> Optional[str]:
    """Map 'Crore', 'cr', 'Lakhs', 'lacs', 'million' … to a key of UNIT_FACTORS."""
    if not name:
        return None
    key = name.strip().lower().rstrip(".")
    return _UNIT_ALIASES.get(key)


def convert(value: Optional[float], from_unit: str, to_unit: str = BASE_UNIT) -> Optional[float]:
    """Convert an INR amount between units (e.g. lakhs → crores)."""
    if value is None:
        return None
    f = canonical_unit(from_unit)
    t = canonical_unit(to_unit)
    if f is None or t is None:
        raise ValueError(f"Unknown unit: {from_unit!r} → {to_unit!r}")
    return value * UNIT_FACTORS[f] / UNIT_FACTORS[t]


def to_crore(value: Optional[float], unit: str) -> Optional[float]:
    return convert(value, unit, "crores")


# ── Unit detection from statement headers ─────────────────────────────────────

# "`" and a stray "C" / "I" are how the ₹ glyph comes out of many PDF fonts;
# the bare letters are only accepted inside a parenthesised header, see below.
_RS = r"(?:₹|`|rs\.?|inr|rupees)"
_UNIT_WORD = r"(crores?|crs?\.?|lakhs?|lacs?|millions?|mn|billions?|bn|thousands?)"
_UNIT_PATTERNS = [
    # "(₹ '000)", "(₹ in '000)", "(Rs. in 000s)" — common in insurers' IRDAI statements
    re.compile(rf"{_RS}\s*(?:in\s*)?(['‘’]000|000s)", re.IGNORECASE),
    # "(₹ in crore)", "(Rs. in lakhs)", "(INR in million)"
    re.compile(rf"{_RS}\s*in\s*{_UNIT_WORD}\b", re.IGNORECASE),
    # "(in ₹ crore)", "(Amount in ₹ Crore)", "(All amounts in Rs. lakhs)"
    re.compile(rf"\bin\s*{_RS}\s*{_UNIT_WORD}\b", re.IGNORECASE),
    # "₹ crore", "Rs. Crores", "INR million"
    re.compile(rf"{_RS}\s*{_UNIT_WORD}\b", re.IGNORECASE),
    # "(in crores)", "(in millions, except per share data)"
    re.compile(rf"\bin\s+{_UNIT_WORD}\b", re.IGNORECASE),
    # "(C in crore)", "(I crore)": ₹ extracted as a letter
    re.compile(rf"\(\s*[CI]\s+(?:in\s+)?{_UNIT_WORD}\s*\)", re.IGNORECASE),
]


def detect_unit(text: str, max_chars: int = 6000) -> Optional[str]:
    """
    Return the canonical unit declared in a statement header, or None.

    Only the first `max_chars` are scanned because the declaration sits at the
    top of each statement; scanning further picks up narrative mentions.
    """
    if not text:
        return None
    sample = text[:max_chars]
    # The earliest declaration wins: on a statement page it is the header,
    # while later matches are often narrative ("a sum of ₹ 2.54 billion").
    best = None
    for pat in _UNIT_PATTERNS:
        m = pat.search(sample)
        if m and (best is None or m.start() < best[0]):
            unit = canonical_unit(m.group(1).rstrip("."))
            if unit:
                best = (m.start(), unit)
    return best[1] if best else None


# ── Number parsing ────────────────────────────────────────────────────────────

_CLEAN_RE = re.compile(r"(₹|rs\.?|inr|`)", re.IGNORECASE)
_NUM_RE = re.compile(r"^\(?\s*[-−–—]?\s*[\d,]*\.?\d+\s*\)?$")


def parse_number(cell: Optional[str]) -> Optional[float]:
    """
    Parse one statement cell into a float.

    Handles Indian digit grouping (1,23,45,678.90), western grouping,
    currency prefixes (₹, Rs., INR), negatives in parentheses "(1,234)" and
    leading minus/dash signs.  Returns None for blanks, dashes ("-", "–")
    and anything that is not a number.
    """
    if cell is None:
        return None
    s = _CLEAN_RE.sub("", str(cell)).strip()
    if s in ("", "-", "–", "—", "−", "nil", "Nil", "NIL"):
        return None
    s = s.replace(" ", "")
    if not _NUM_RE.match(s):
        return None
    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if s and s[0] in "-−–—":
        negative = True
        s = s[1:]
    s = s.replace(",", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if negative else v


# ── Display ───────────────────────────────────────────────────────────────────

def indian_grouping(n: float, decimals: int = 0) -> str:
    """Format with Indian digit grouping: 12345678.9 → '1,23,45,678.9'."""
    neg = n < 0
    n = abs(n)
    s = f"{n:.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    out = whole + (f".{frac}" if frac else "")
    return f"-{out}" if neg else out


def format_inr(value_cr: Optional[float], *, decimals: Optional[int] = None,
               compact: bool = True, na: str = "n/a") -> str:
    """
    Display a ₹ crore amount.

    compact=True switches to "lakh cr" from 1,00,000 crore upwards:
        format_inr(523.4)      → '₹523 cr'
        format_inr(98765.4)    → '₹98,765 cr'
        format_inr(925000)     → '₹9.25 lakh cr'
        format_inr(-1234.6)    → '-₹1,235 cr'
    """
    if value_cr is None:
        return na
    sign = "-" if value_cr < 0 else ""
    v = abs(value_cr)
    if compact and v >= 1e5:
        d = 2 if decimals is None else decimals
        return f"{sign}₹{v / 1e5:,.{d}f} lakh cr"
    d = (0 if v >= 100 else 1) if decimals is None else decimals
    return f"{sign}₹{indian_grouping(v, d)} cr"


def format_axis_crore(value_cr: float) -> str:
    """Short tick label for charts (no currency symbol; axis title carries '₹ crore')."""
    v = abs(value_cr)
    sign = "-" if value_cr < 0 else ""
    if v >= 1e5:
        return f"{sign}{v / 1e5:.1f}L"
    if v >= 1e4:
        return f"{sign}{v / 1e3:.0f}k"
    if v >= 1e3:
        return f"{sign}{v / 1e3:.1f}k"
    return f"{sign}{v:.0f}"


def format_per_share(value: Optional[float], na: str = "n/a") -> str:
    """EPS / DPS are in rupees, not crore."""
    if value is None:
        return na
    return f"{'-' if value < 0 else ''}₹{abs(value):,.2f}"


def format_pct(value: Optional[float], decimals: int = 1, na: str = "n/a",
               signed: bool = False) -> str:
    if value is None:
        return na
    return f"{value:+.{decimals}f}%" if signed else f"{value:.{decimals}f}%"


def pct_growth(cur, base, ndigits: int = 1) -> Optional[float]:
    """Percentage change from `base` to `cur` when `base` is positive, else None."""
    try:
        if cur is None or base is None:
            return None
        b = float(base)
        if b <= 0:
            return None
        return round((float(cur) / b - 1) * 100, ndigits)
    except (TypeError, ValueError):
        return None


def money_fields_to_crore(record, unit: str, fields) -> Tuple[str, str]:
    """
    Rescale the given attributes of `record` from `unit` to crores in place.
    Returns (currency, unit) to store on the record.
    """
    cu = canonical_unit(unit) or BASE_UNIT
    if cu != BASE_UNIT:
        for f in fields:
            v = getattr(record, f, None)
            if v is not None:
                setattr(record, f, round(convert(v, cu, BASE_UNIT), 4))
    return CURRENCY, BASE_UNIT
