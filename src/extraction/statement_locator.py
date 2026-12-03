"""
Locate the primary financial statement pages in an annual report.

Indian annual reports run to 300-700 pages and repeat key line items many times
(highlights, ten-year summaries, MD&A, segment notes).  Section detection gives
only rough page ranges, so searching a "financial statements" section for the
first "Revenue from operations" line often hits a summary table instead of the
statement itself.

This module scores every page for being a balance sheet, statement of profit
and loss (or a bank's / insurer's profit and loss account), cash flow statement
or insurer revenue account, on a consolidated or standalone basis, and returns
the best-scoring pages.  The extractor then reads line items from those pages.

Layouts handled: statements split across two pages; two-page spreads rendered
as one page (left and right columns merged line by line); headings whose
letters are split by the PDF ("BAL ANCE SHEET").
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

_NUM = r"\(?-?\d[\d,]*\.?\d*\)?"
KINDS = ("pl", "bs", "cf", "ra")

# Statement headings, matched in the first lines of a page with all whitespace
# removed.
_HEADINGS = {
    "pl": re.compile(r"statementof(?:consolidated)?profit(?:and|&)loss|profit(?:and|&)lossaccount"
                     r"|statementof(?:consolidated)?income", re.I),
    "bs": re.compile(r"balancesheet", re.I),
    "cf": re.compile(r"cashflows?(?:statement)?", re.I),
    "ra": re.compile(r"revenueaccount|policyholders['’]?account", re.I),
}

# Line items that a genuine statement page carries (label followed by a number).
_ANCHORS = {
    "pl": [r"revenue\s+from\s+operations", r"total\s+income", r"other\s+income", r"finance\s+costs?",
           r"depreciation", r"profit\s*(?:/\s*\(loss\))?\s*before\s+(?:exceptional|tax)",
           r"(?:total\s+)?tax\s+expenses?|current\s+tax",
           r"profit\s*(?:/\s*\(loss\))?\s*for\s+the\s+(?:year|period)",
           r"earnings\s+per\s+(?:equity\s+)?share|\bbasic\b", r"interest\s+earned", r"interest\s+expended",
           r"operating\s+expenses", r"provisions\s+(?:and|&)\s+contingencies", r"net\s+profit",
           r"employee\s+benefits?\s+expenses?", r"total\s+expenses", r"interest\s+income",
           r"impairment\s+on\s+financial\s+instruments", r"premiums?\s+earned",
           r"profit\s*(?:/\s*\(loss\))?\s*after\s+tax", r"amount\s+transferred\s+from\s+policyholders?",
           r"income\s+from\s+investments", r"contribution\s+to\s+policyholders?"],
    "bs": [r"total\s+assets", r"equity\s+share\s+capital|share\s+capital|(?<![\w ])capital\b",
           r"other\s+equity|reserves\s+(?:and|&)\s+surplus", r"total\s+equity", r"borrowings",
           r"property,?\s+plant", r"trade\s+(?:receivables|payables)", r"total\s+liabilities",
           r"deposits", r"advances", r"investments", r"current\s+assets",
           r"cash\s+and\s+(?:cash\s+equivalents|balances)", r"non[- ]current", r"policyholders['’]?\s+funds?"],
    "cf": [r"operating\s+activities", r"investing\s+activities", r"financing\s+activities",
           r"cash\s+and\s+cash\s+equivalents", r"income\s+taxes?\s+paid", r"adjustments?\s+for",
           r"net\s+(?:increase|decrease)", r"working\s+capital", r"profit\s+before\s+tax",
           r"depreciation", r"trade\s+(?:receivables|payables)", r"dividends?\s+(?:paid|received)",
           r"(?:interest|finance\s+costs?)\s+paid"],
    # IRDAI revenue (policyholders') account
    "ra": [r"premiums?\s+earned", r"first\s+year\s+premiums?", r"renewal\s+premiums?", r"single\s+premiums?",
           r"reinsurance\s+ceded", r"income\s+from\s+investments", r"commissions?", r"benefits\s+paid",
           r"surplus", r"change\s+in\s+valuation\s+of\s+liability", r"operating\s+expenses\s+related"],
}
# A label may start a line or sit mid-line: two-page spreads are merged line by
# line, so the right-hand statement's labels follow the left one's numbers.
_ANCHOR_RE = {k: [re.compile(r"(?:^|[\s\d)])(?:\(?[ivxa-h]{1,4}[.)]\s*|-\s*)?(?:" + p + r").{0,80}?" + _NUM,
                             re.I | re.M)
                  for p in v] for k, v in _ANCHORS.items()}

_CONS_RE = re.compile(r"\bconsolidated\b", re.I)
_STANDALONE_RE = re.compile(r"\bstandalone\b", re.I)
# Page heads that look like statements but are not the primary ones
_NOT_PRIMARY_RE = re.compile(
    r"notes?\s+(?:to|forming\s+part\s+of)\s+the|significant\s+accounting\s+policies"
    r"|ten[- ]year|five[- ]year|financial\s+highlights|at\s+a\s+glance|key\s+(?:financial\s+)?(?:highlights|metrics)"
    r"|salient\s+features|form\s+aoc|segment\s+information|quarterly|summary\s+of|schedules?\s+forming",
    re.I)
_DIGITS_RE = re.compile(r"\d[\d,]*\.?\d*")


@dataclass
class StatementPages:
    basis: str                                                   # 'consolidated' | 'standalone'
    pages: Dict[str, List[int]] = field(default_factory=dict)    # kind -> page indices (0-based)
    text: Dict[str, str] = field(default_factory=dict)           # kind -> text
    page_text: Dict[int, str] = field(default_factory=dict, repr=False)

    @property
    def combined(self) -> str:
        """All located pages once each, in page order (BS and P&L may share a page)."""
        return "\n".join(self.page_text[i] for i in sorted(self.page_text))

    def found(self, kind: str) -> bool:
        return bool(self.text.get(kind))

    @property
    def usable(self) -> bool:
        """A complete set of primary statements (P&L, balance sheet and cash flow)."""
        return self.found("pl") and self.found("bs") and self.found("cf")


def split_pages(full_text: str, page_offsets: List[dict]) -> List[str]:
    """Rebuild per-page text from the cleaned full text and its page offsets."""
    if not page_offsets:
        return [full_text]
    starts = [int(p["offset"]) for p in page_offsets]
    ends = starts[1:] + [len(full_text)]
    return [full_text[s:e] for s, e in zip(starts, ends)]


def _head(page: str, n: int = 15) -> str:
    return "\n".join(page.strip().splitlines()[:n])


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _has_heading(head: str, kind: str) -> bool:
    """
    True when a head line is a statement title, not prose that mentions one.
    Title lines are short ("Consolidated Balance Sheet", or two titles side by
    side on a two-page spread) and the title starts near the line start.
    """
    for line in head.splitlines():
        sq = _squash(line)
        m = _HEADINGS[kind].search(sq)
        if m and len(sq) <= 100 and m.start() <= 50:
            return True
    return False


def _page_basis(page: str) -> Optional[str]:
    head = _head(page, 20)
    if _STANDALONE_RE.search(head):
        return "standalone"
    if _CONS_RE.search(head):
        return "consolidated"
    return None


def _score(page: str, kind: str) -> int:
    """Higher means more likely the primary statement of this kind; 0 = not a candidate."""
    head = _head(page)
    heading = _has_heading(head, kind)
    anchors = sum(1 for rx in _ANCHOR_RE[kind] if rx.search(page))
    if anchors < (2 if heading else 4):
        return 0
    score = anchors + (8 if heading else 0)
    if _NOT_PRIMARY_RE.search(head):
        score -= 10
    # Statements are number-dense; MD&A prose that discusses them is not.
    lines = [ln for ln in page.splitlines() if ln.strip()]
    if lines and sum(1 for ln in lines if len(_DIGITS_RE.findall(ln)) >= 2) / len(lines) < 0.3:
        score -= 8
    if not heading:
        # Statements carry two comparative columns, not 5-10 years of history.
        # (Only applied without a heading: a two-page spread legitimately shows
        # four or more numbers per merged line.)
        long_rows = sum(1 for ln in page.splitlines() if len(_DIGITS_RE.findall(ln)) >= 6)
        if long_rows >= 4:
            score -= 6
    return score


def locate(pages: List[str]) -> Dict[str, StatementPages]:
    """
    Return {'consolidated': StatementPages, 'standalone': StatementPages}.

    A page whose head names neither basis inherits the basis of the nearest
    preceding page that did (statements are printed as a block per basis).
    Within a basis, the strongest balance sheet or P&L page anchors the block
    and the other statements are taken from pages close to it.
    """
    basis_at: List[Optional[str]] = []
    current: Optional[str] = None
    for p in pages:
        b = _page_basis(p)
        if b:
            current = b
        basis_at.append(b or current)

    scores = {k: [_score(p, k) for p in pages] for k in KINDS}

    # Candidate pages per (kind, basis), computed once
    cand: Dict[tuple, List[int]] = {}
    for k in KINDS:
        for i, s in enumerate(scores[k]):
            if s >= 8:
                cand.setdefault((k, basis_at[i] or "standalone"), []).append(i)

    def best(kind: str, basis: str, window: Optional[range] = None) -> Optional[int]:
        cands = [(scores[kind][i], -i, i) for i in cand.get((kind, basis), [])
                 if window is None or i in window]
        return max(cands)[2] if cands else None

    out = {b: StatementPages(basis=b) for b in ("consolidated", "standalone")}
    def win(i: int) -> range:
        return range(max(0, i - 8), i + 12)

    for b in out:
        # Anchor: the earliest balance sheet / P&L page whose neighbourhood holds
        # the most statement kinds.  Reports also print subsidiaries' summary
        # statements (often BS + P&L only, later in the book) and these can
        # score as high as the group's own.
        anchor = None
        for i in range(len(pages)):
            if (basis_at[i] or "standalone") != b or max(scores["bs"][i], scores["pl"][i]) < 8:
                continue
            kinds = sum(1 for k in ("bs", "pl", "cf") if best(k, b, win(i)) is not None)
            if anchor is None or kinds > anchor[0]:
                anchor = (kinds, i)
        window = win(anchor[1]) if anchor else None
        for kind in KINDS:
            i = best(kind, b, window)
            if i is None:
                continue
            # A statement continued over two pages: the continuation page can
            # score higher, so start from the previous page when that page is a
            # candidate too (its heading may be garbled: "Co n s o lid ated").
            if (i > 0 and scores[kind][i - 1] >= 8
                    and not any(_has_heading(_head(pages[i - 1]), k) for k in KINDS if k != kind)
                    and (basis_at[i - 1] or "standalone") == b):
                i -= 1
            idx = [i]
            # Statements often continue on the next page
            if i + 1 < len(pages):
                nxt = pages[i + 1]
                cont = sum(1 for rx in _ANCHOR_RE[kind] if rx.search(nxt))
                # Continuation: same statement ("Balance Sheet (contd.)"), not the
                # start of another one.
                other = any(_has_heading(_head(nxt), k) for k in KINDS if k != kind)
                if cont >= 2 and not other and not _NOT_PRIMARY_RE.search(_head(nxt)):
                    idx.append(i + 1)
            out[b].pages[kind] = idx
            out[b].text[kind] = "\n".join(pages[j] for j in idx)
            for j in idx:
                out[b].page_text[j] = pages[j]
    return out
