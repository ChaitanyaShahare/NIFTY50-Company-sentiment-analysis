"""
Drop-folder intake for one company's quarterly documents.

    inbox/<SYMBOL>/
        1_earnings_call/                    earnings-call transcript(s)
        2_press_release_and_presentation/   results press release, investor presentation
        3_quarterly_results/                quarterly financial results filing
        _processed/<FYyyyyQn>/              originals, moved here after a successful run

Files can also be dropped straight into inbox/<SYMBOL>/; they are then sorted
by their file name ("transcript", "press release", "presentation", "results").
Accepted formats: PDF and plain text.

`collect` works out each file's document type and the quarter it covers, and
`file_documents` copies them into the standard layout
(data/reports/<SYMBOL>/FY2027Q2_earnings_call.pdf, ...), where the rest of the
pipeline finds them.
"""
from __future__ import annotations

import hashlib
import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .. import config
from ..common.fiscal import Period, parse_period

GROUP_DIRS = {
    "1_earnings_call": "earnings_call",
    "2_press_release_and_presentation": None,      # press release or presentation: decided per file
    "3_quarterly_results": "quarterly_results",
}
PROCESSED = "_processed"
EXTENSIONS = (".pdf", ".txt")

DOC_LABEL = {
    "earnings_call": "Earnings-call transcript",
    "press_release": "Results press release",
    "investor_presentation": "Investor presentation",
    "quarterly_results": "Quarterly financial results",
}

_NAME_RULES = [
    ("earnings_call", re.compile(r"transcript|earnings[ _-]?call|con(?:ference)?[ _-]?call|concall", re.I)),
    ("investor_presentation", re.compile(r"presentation|investor[ _-]?deck|\bppt\b|factsheet|fact[ _-]?sheet", re.I)),
    ("press_release", re.compile(r"press[ _-]?release|media[ _-]?release|press|release|announcement", re.I)),
    ("quarterly_results", re.compile(r"result|financial|statement|outcome|reg[ _-]?33|limited[ _-]?review|"
                                     r"consolidated|standalone|\bcfs\b|\bsfs\b", re.I)),
]

# Quarter mentions in the first pages: "quarter ended 31 December 2025", "Q3 FY26", "three months ended ..."
_QUARTER_MENTION_RE = re.compile(
    r"(?:quarter|three months)\s+ended\s+[^\n]{0,30}?(?:19|20)\d{2}"
    r"|\bQ[1-4]\s*[-_ ]?\s*(?:FY\s*)?'?\d{2}(?:\d{2})?(?:\s*[-–/]\s*(?:19|20)?\d{2})?"
    r"|\bFY\s*'?\d{2}(?:\d{2})?(?:\s*[-–/]\s*(?:19|20)?\d{2})?\s*[-_ ]?\s*Q[1-4]\b"
    r"|\b[1-4]Q\s*FY\s*'?\d{2,4}",
    re.I)


@dataclass
class DroppedFile:
    path: Path
    doc_type: Optional[str]
    detected: Optional[Period] = None           # quarter found in the document's own text
    pages: int = 0
    chars: int = 0
    note: str = ""
    mentioned: set = field(default_factory=set)  # every quarter the text mentions (fact sheets list several)
    skipped: bool = False                       # belongs to another quarter: left in the inbox


@dataclass
class Intake:
    symbol: str
    files: List[DroppedFile] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)

    @property
    def usable(self) -> List[DroppedFile]:
        return [f for f in self.files if f.doc_type and not f.skipped]

    def detected_period(self) -> Optional[Period]:
        """The quarter most of the documents say they cover."""
        votes = Counter(f.detected for f in self.usable if f.detected)
        return votes.most_common(1)[0][0] if votes else None

    def resolve(self) -> None:
        """
        Re-date a document that is the only one for its (older) quarter but also
        mentions a newer quarter other documents cover: a fact sheet or deck with
        trailing quarters whose most-mentioned quarter is a past one.
        """
        count = Counter(f.detected for f in self.usable if f.detected)
        for f in self.usable:
            if not f.detected or count[f.detected] > 1:
                continue
            newer = [q for q in count if q != f.detected and tuple(q) > tuple(f.detected) and q in f.mentioned]
            if newer:
                q = max(newer, key=tuple)
                f.note = (f.note + "; " if f.note else "") + \
                    f"mentions several quarters ({f.detected.label} most often); taken as {q.label}"
                count[f.detected] -= 1
                count[q] += 1
                f.detected = q

    def quarters(self) -> List[Period]:
        """Quarters the usable documents cover, oldest first (documents without a quarter go with the latest)."""
        return sorted({f.detected for f in self.usable if f.detected}, key=tuple)

    def subset(self, period: Period, latest: bool) -> "Intake":
        """A copy holding only the documents for `period` (plus undated ones when it is the latest quarter)."""
        files = [DroppedFile(**{**f.__dict__, "mentioned": set(f.mentioned)}) for f in self.usable
                 if f.detected == period or (latest and not f.detected)]
        return Intake(self.symbol, files, [])

    def select(self, period: Period) -> List[DroppedFile]:
        """
        Keep only documents for `period`.  A document whose main quarter differs
        but which also mentions `period` (a fact sheet with trailing quarters) is
        kept; one that does not mention it at all is skipped.  Returns the skipped.
        """
        out = []
        for f in self.usable:
            if not f.detected or f.detected == period:
                continue
            # Only a document whose main quarter is OLDER (trailing history in a fact sheet) is re-dated;
            # a newer one merely compares with `period` (QoQ) and belongs to its own quarter.
            if period in f.mentioned and tuple(f.detected) < tuple(period):
                f.note = (f.note + "; " if f.note else "") + \
                    f"mentions several quarters ({f.detected.label} most often); taken as {period.label}"
                f.detected = period
            else:
                f.skipped = True
                out.append(f)
        return out


def inbox_dir(symbol: str, root: Optional[Path] = None) -> Path:
    return Path(root or config.INBOX_DIR) / symbol.replace("&", "and")


def init_inbox(symbol: str, root: Optional[Path] = None) -> Path:
    d = inbox_dir(symbol, root)
    for g in GROUP_DIRS:
        (d / g).mkdir(parents=True, exist_ok=True)
    return d


# ── Reading ───────────────────────────────────────────────────────────────────

def read_pages(path: Path) -> List[str]:
    """Text per page (PDF) or the whole file as one page (text)."""
    if path.suffix.lower() == ".txt":
        return [path.read_text(encoding="utf-8", errors="replace")]
    from ..ingestion.pdf_parser import extract_pages
    return [p.get("text") or "" for p in extract_pages(str(path))]


def detect_quarter(text: str) -> Optional[Period]:
    """
    The quarter a document covers, from the quarters its first pages mention.

    A heading form near the top ("Quarter and Year ended 31 March 2026", "Q4 & Full
    Year FY 2026", "6M FY27", "Quarter II FY 2026-27", "second quarter of FY2027")
    decides it: decks repeat comparison quarters more often than their own.
    Otherwise the quarters mentioned are counted, the first one named in the title
    area counting three extra times.  On a tie, a quarter written
    as "quarter ended <date>" is one that has ended, so the latest of those wins
    (a note listing several quarters' exchange rates); otherwise the first-named
    wins, since calls also name the coming quarters.
    """
    headings = _heading_quarters(text[:_HEADING_CHARS])
    if headings:
        return Counter(headings).most_common(1)[0][0]
    head = text[:20000]
    votes, ended = Counter(), set()
    for m in _QUARTER_MENTION_RE.finditer(head):
        p = parse_period(m.group(0))
        if p and p.is_quarter:
            if not votes and m.start() < _TITLE_CHARS:
                votes[p] += 3
            votes[p] += 1
            if re.match(r"(?:quarter|three months)\s+ended", m.group(0), re.I):
                ended.add(p)
    if votes:
        best = max(votes.values())
        tied = [p for p, n in votes.items() if n == best]   # in order of first mention
        tied_ended = [p for p in tied if p in ended]
        return max(tied_ended) if tied_ended else tied[0]
    # Fallback: statements whose column headers are split over lines ("Three months | ended | September 30, 2026").
    # Use the most-mentioned quarter-end date; a 31 March date counts only if the text also says "three months".
    dates = Counter(m.group(0).lower() for m in _QEND_DATE_RE.finditer(text[:60000]))
    three = bool(re.search(r"three[- ]months?|quarter", text[:60000], re.I))
    for d, _ in dates.most_common():
        if "mar" in d and not three:
            continue
        per = parse_period(("quarter ended " if three else "") + d)
        if per and per.is_quarter:
            return per
    return None


_TITLE_CHARS = 1500     # a quarter named this early is the document's title
_HEADING_CHARS = 4000   # heading forms count only here, not in notes further down
_ORDINAL_Q = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4,
              "i": 1, "ii": 2, "iii": 3, "iv": 4}
_MONTHS_Q = {"3": 1, "6": 2, "9": 3, "12": 4}
_FY = r"FY\s*'?((?:19|20)\d{2}\s*[-–/]\s*(?:19|20)?\d{2}|(?:19|20)\d{2}|\d{2})(?!\d)"
# "Quarter and Nine Months / Year / Financial Year / Half Year ended <date>"
_Q_AND_YTD_RE = re.compile(r"quarter\s+and\s+(?:nine\s+months|half[- ]year|(?:financial\s+)?year)\s+ended\s+"
                           r"([^\n]{0,30}?(?:19|20)\d{2})", re.I)
# "Q4 & Full Year FY 2026"
_Q_AND_FULL_YEAR_RE = re.compile(r"\bQ([1-4])\s*(?:&|and)\s*(?:full|financial)\s+year\s+" + _FY, re.I)
# "3M FY27" / "6M FY27" / "9M FY26" / "12M FY26" (cumulative to the end of that quarter)
_MONTHS_FY_RE = re.compile(r"\b(3|6|9|12)M\s*" + _FY, re.I)
# "second quarter of FY2027", "Q2 of fiscal 2027"
_ORDINAL_FY_RE = re.compile(r"\b(first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter\s+(?:of\s+)?(?:the\s+)?"
                            r"(?:fiscal\s+(?:year\s+)?)?" + _FY.replace("FY\\s*", "(?:FY\\s*)?"), re.I)

# "Quarter II FY 2026-27"
_ROMAN_Q_RE = re.compile(r"\bQuarter\s+(I{1,3}|IV)\s+" + _FY, re.I)


def _heading_quarters(text: str) -> List[Period]:
    out = []
    for m in _Q_AND_YTD_RE.finditer(text):
        p = parse_period("quarter ended " + m.group(1))
        if p and p.is_quarter:
            out.append(p)
    for rx, q_of in ((_Q_AND_FULL_YEAR_RE, int), (_MONTHS_FY_RE, _MONTHS_Q.get),
                     (_ORDINAL_FY_RE, lambda s: _ORDINAL_Q[s.lower()]),
                     (_ROMAN_Q_RE, lambda s: _ORDINAL_Q[s.lower()])):
        for m in rx.finditer(text):
            p = parse_period(f"Q{q_of(m.group(1))} FY{m.group(2).replace(' ', '')}")
            if p and p.is_quarter:
                out.append(p)
    return out


def quarters_mentioned(text: str) -> set:
    out = set()
    for m in _QUARTER_MENTION_RE.finditer(text[:60000]):
        p = parse_period(m.group(0))
        if p and p.is_quarter:
            out.add(p)
    return out


_QEND_DATE_RE = re.compile(
    r"\b(?:june|september|december|march)\s+30,?\s+(?:19|20)\d{2}|\b(?:june|september|december|march)\s+31,?\s+(?:19|20)\d{2}"
    r"|\b3[01](?:st|th)?\s+(?:june|september|december|march),?\s+(?:19|20)\d{2}", re.I)


def _type_from_name(name: str) -> Optional[str]:
    n = name.replace("_", " ")
    for dt, rx in _NAME_RULES:
        if rx.search(n):
            return dt
    return None


def _press_or_presentation(name: str, pages: List[str]) -> str:
    by_name = _type_from_name(name)
    if by_name in ("press_release", "investor_presentation"):
        return by_name
    # Slides carry little text per page; a press release is a few dense pages
    per_page = sum(len(p) for p in pages) / max(len(pages), 1)
    return "investor_presentation" if len(pages) >= 8 and per_page < 1500 else "press_release"


def collect(symbol: str, root: Optional[Path] = None) -> Intake:
    """Find and classify the files waiting in inbox/<SYMBOL>/ (not those already processed)."""
    d = inbox_dir(symbol, root)
    out = Intake(symbol)
    if not d.exists():
        out.problems.append(f"No drop folder: {d}. Create it with --init.")
        return out
    for path in sorted(d.rglob("*")):
        if not path.is_file() or PROCESSED in path.relative_to(d).parts or path.name.lower() == "readme.md":
            continue
        if path.suffix.lower() not in EXTENSIONS:
            out.problems.append(f"Skipped {path.relative_to(d)}: only PDF and .txt files are read.")
            continue
        try:
            pages = read_pages(path)
        except Exception as exc:  # noqa: BLE001
            out.problems.append(f"Could not read {path.relative_to(d)}: {exc}")
            continue
        text = "\n".join(pages)
        group = path.relative_to(d).parts[0] if len(path.relative_to(d).parts) > 1 else None
        if group in GROUP_DIRS:
            dt = GROUP_DIRS[group] or _press_or_presentation(path.stem, pages)
        else:
            dt = _type_from_name(path.stem)
            if dt == "press_release":
                dt = _press_or_presentation(path.stem, pages)
        # A quarter in the file name ("Q2 2026-27 Fact Sheet", "..._Q2FY27_...") beats the text, which for
        # fact sheets and presentations also lists earlier quarters
        by_name = parse_period(path.stem.replace("_", " "))
        f = DroppedFile(path, dt, by_name if by_name and by_name.is_quarter else detect_quarter(text),
                        len(pages), len(text.strip()), mentioned=quarters_mentioned(text))
        if f.detected:
            f.mentioned.add(f.detected)
        if not dt:
            f.note = "type unknown: put it in one of the numbered subfolders, or name it e.g. '..._transcript.pdf'"
        elif f.chars < 200:
            f.note = "almost no text (scanned image?); it will add little to the analysis"
        out.files.append(f)
    if not out.files:
        out.problems.append(f"No documents in {d}. Drop PDFs into its subfolders first.")
    return out


# ── Filing into the standard layout ───────────────────────────────────────────

def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def file_documents(intake: Intake, period: Period, reports_dir: Optional[Path] = None) -> Dict[str, List[Path]]:
    """
    Copy each usable file to data/reports/<SYMBOL>/<period>_<doc_type><ext>.
    A second file of the same type becomes <period>_part2_<doc_type><ext>.
    Returns {doc_type: [paths]}.
    """
    dest_dir = Path(reports_dir or config.REPORTS_DIR) / intake.symbol
    dest_dir.mkdir(parents=True, exist_ok=True)
    out: Dict[str, List[Path]] = {}
    # Consolidated statements first: they are the primary basis, and long filings get clipped from the middle
    consol = re.compile(r"consolidated|\bcfs\b", re.I)
    for f in sorted(intake.usable, key=lambda f: not consol.search(f.path.stem.replace("_", " "))):
        n = len(out.get(f.doc_type, []))
        stem = f"{period.key}_{f.doc_type}" if n == 0 else f"{period.key}_part{n + 1}_{f.doc_type}"
        dest = dest_dir / f"{stem}{f.path.suffix.lower()}"
        if not (dest.exists() and _sha(dest) == _sha(f.path)):
            shutil.copy2(f.path, dest)
        out.setdefault(f.doc_type, []).append(dest)
    return out


def filed_documents(symbol: str, period: Period, reports_dir: Optional[Path] = None) -> Dict[str, List[Path]]:
    """Documents already filed for a company-quarter (e.g. from an earlier run or the downloader)."""
    from ..ingestion.discovery import find_quarterly_documents, doc_type_of
    out: Dict[str, List[Path]] = {}
    for p in find_quarterly_documents([symbol], period, reports_dir=reports_dir):
        out.setdefault(doc_type_of(p), []).append(p)
    return out


def archive(intake: Intake, period: Period, root: Optional[Path] = None) -> Path:
    """Move the processed originals to inbox/<SYMBOL>/_processed/<period>/ so the folder is ready next quarter."""
    dest = inbox_dir(intake.symbol, root) / PROCESSED / period.key
    for f in intake.usable:
        rel = f.path.relative_to(inbox_dir(intake.symbol, root))
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.unlink()
        shutil.move(str(f.path), target)
    return dest
