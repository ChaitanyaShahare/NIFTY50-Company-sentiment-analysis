"""
Generic Ind AS 108 segment-revenue extractor.

Ind AS 108 requires a "Segment information" (operating segments) note in the
consolidated financial statements.  Most NIFTY 50 companies present it as a
table whose first block is "Segment revenue" (or "Revenue") with one row per
segment, followed by inter-segment eliminations, a total, and "Segment
results".  This module finds that block in each processed report, reads the
current-year column, converts it to ₹ crore and writes:

    data/output/segment_data.json
    {"TCS": {"unit": "crores", "segments": {"2025": {"Banking, Financial Services and Insurance": 1.2e5, ...}}}}

    python reports/extract_segments.py [--company TCS ...]

Segment names and boundaries are company-defined and can change between years;
the parser keeps them as printed.  Bank segments (Treasury, Corporate/Wholesale,
Retail, Other banking) follow the same layout and are handled the same way.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.common.fiscal import header_years  # noqa: E402
from src.common.units import convert, detect_unit, parse_number  # noqa: E402

OUT_FILE = config.OUTPUT_DIR / "segment_data.json"

_NOTE_RE = re.compile(r"(segment\s+(information|reporting)|operating\s+segments?|ind\s*as\s*108)", re.I)
_REV_RE = re.compile(r"^\s*(?:\(?[a-z0-9]{1,3}[.)]\s*)?(segment\s+revenue|revenue\s+from\s+operations|"
                     r"gross\s+revenue|segment\s+income|revenue)\b", re.I)
_STOP_RE = re.compile(r"^\s*(?:\(?[a-z0-9]{1,3}[.)]\s*)?(less\s*:?\s*inter|inter[\s-]*segment|"
                      r"total|net\s+(?:sales|revenue|income)\s+from|segment\s+results?|"
                      r"results?\b|segment\s+assets|unallocable)", re.I)
# a number column: not glued to letters, so "(O2C)" or "Jio 5G" stay part of the segment name
_NUM_TOKEN = re.compile(r"(?<![A-Za-z0-9])\(?-?\d[\d,]*(?:\.\d+)?\)?(?![A-Za-z])|(?<!\w)[-–—](?!\w)")
_NOTE_COL = re.compile(r"^\d{1,2}(\.\d)?$")

MIN_SEGMENTS, MAX_SEGMENTS = 2, 12
WINDOW = 160


def _split_row(line: str):
    """('Segment name', [numbers]) for a table row, or None."""
    tokens = list(_NUM_TOKEN.finditer(line))
    if not tokens:
        return None
    first = tokens[0].start()
    name = line[:first].strip(" .:-–—\t")
    if len(name) < 3 or not re.search(r"[A-Za-z]{3}", name):
        return None
    nums = [parse_number(t.group()) for t in tokens]
    nums = [n for n in nums if n is not None]
    # drop a leading note-number column ("5", "12.1")
    if len(nums) >= 3 and _NOTE_COL.match(tokens[0].group().strip()):
        nums = nums[1:]
    return (re.sub(r"\s{2,}", " ", name), nums) if nums else None


def _year_col(lines: List[str], start: int, year: int) -> int:
    for ln in lines[max(0, start - 8):start + 2]:
        yrs = header_years(ln)
        if len(yrs) >= 2 and year in yrs:
            return yrs.index(year)
    return 0


def extract_segments(text: str, year: int) -> Dict[str, float]:
    """Segment revenue (₹ crore) for `year` from consolidated notes text, or {}."""
    lines = text.splitlines()
    for m_idx, ln in enumerate(lines):
        if not _NOTE_RE.search(ln):
            continue
        window = lines[m_idx:m_idx + WINDOW]
        unit = detect_unit("\n".join(lines[max(0, m_idx - 40):m_idx + 40])) or "crores"
        for r_idx, row in enumerate(window):
            if not _REV_RE.match(row):
                continue
            col = _year_col(window, r_idx, year)
            segs: Dict[str, float] = {}
            for nxt in window[r_idx + 1:r_idx + 1 + MAX_SEGMENTS * 2]:
                if _STOP_RE.match(nxt):
                    break
                parsed = _split_row(nxt)
                if not parsed:
                    continue
                name, nums = parsed
                if col < len(nums) and nums[col] is not None and nums[col] > 0:
                    segs[name] = round(convert(nums[col], unit, "crores"), 2)
            if MIN_SEGMENTS <= len(segs) <= MAX_SEGMENTS:
                return segs
    return {}


def _report_text(symbol: str, year: int) -> Optional[str]:
    p = config.SECTIONS_DIR / f"{symbol}_{year}.json"
    if p.exists():
        raw = json.loads(p.read_text(encoding="utf-8"))
        secs = raw.get("sections", {})
        text = "\n".join(secs.get(k, {}).get("text", "") for k in
                         ("notes_to_financial_statements", "financial_statements"))
        if text.strip():
            return text
    t = config.TEXT_DIR / f"{symbol}_{year}.txt"
    return t.read_text(encoding="utf-8") if t.exists() else None


def run(symbols: Optional[List[str]] = None) -> dict:
    lo, hi = config.DEFAULT_FY_RANGE
    out: dict = {}
    for sym in symbols or config.all_symbols():
        segs = {}
        for year in range(lo, hi + 1):
            text = _report_text(sym, year)
            if text:
                found = extract_segments(text, year)
                if found:
                    segs[str(year)] = found
        status = "OK" if segs else "--"
        print(f"  [{status}] {sym:<12} {len(segs)} fiscal year(s) with segment revenue")
        if segs:
            out[sym] = {"unit": "crores", "segments": segs}
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved -> {OUT_FILE}")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--company", action="append", dest="companies")
    args = ap.parse_args()
    syms = [config.resolve_company(c).symbol for c in args.companies] if args.companies else None
    run(syms)
