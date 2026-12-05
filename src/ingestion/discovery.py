"""
Find source documents under data/reports/<SYMBOL>/.

File names carry the period and document type:

    FY2025_annual_report.pdf             annual report, FY2024-25
    FY2025_brsr.pdf                      separately published BRSR
    FY2025Q3_earnings_call.pdf           Q3 FY2024-25 (Oct–Dec 2024)
    FY2025Q3_press_release.pdf
    FY2025Q3_investor_presentation.pdf
    FY2025Q3_quarterly_results.pdf

Hand-placed files with other names ("AR_2024-25.pdf") still work for annual
reports.  Quarterly documents and annual companions (BRSR, results) are never
treated as annual reports.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional

from .. import config
from ..common.fiscal import Period, period_from_filename

ANNUAL_DOC_TYPES = ("annual_report", "brsr", "results")
QUARTERLY_DOC_TYPES = ("earnings_call", "press_release", "investor_presentation", "quarterly_results")
# Machine-readable quarterly results (NSE XBRL); stored under data/quarterly/xbrl/, not read as text
DATA_DOC_TYPES = ("results_xbrl",)
DOC_TYPES = ANNUAL_DOC_TYPES + QUARTERLY_DOC_TYPES + DATA_DOC_TYPES

# Annual companions published separately from the annual report
_COMPANION_RE = re.compile(r"brsr|results|sustainab", re.I)
# Words that mark a quarterly document even without a FY…Q… key in the name
_QUARTERLY_WORDS_RE = re.compile(
    r"earnings[ _-]?call|con(?:ference)?[ _-]?call|transcript|press[ _-]?release|investor[ _-]?presentation"
    r"|quarterly|\bQ[1-4]\b|Q[1-4](?=FY)", re.I)


def _reports_dir(reports_dir: Optional[Path]) -> Path:
    return Path(reports_dir) if reports_dir else config.REPORTS_DIR


def doc_type_of(path: Path) -> Optional[str]:
    """The doc_type suffix of a standard file name ('FY2025Q3_earnings_call' → 'earnings_call')."""
    stem = path.stem.lower()
    for dt in sorted(DOC_TYPES, key=len, reverse=True):
        if stem.endswith(dt):
            return dt
    return None


def is_quarterly(path: Path) -> bool:
    p = period_from_filename(path.stem)
    return bool((p and p.is_quarter) or doc_type_of(path) in QUARTERLY_DOC_TYPES
                or _QUARTERLY_WORDS_RE.search(path.stem.replace("_", " ")))


def is_annual_report(path: Path) -> bool:
    """An annual report PDF: has a fiscal year, and is neither a companion nor a quarterly document."""
    if path.suffix.lower() != ".pdf" or _COMPANION_RE.search(path.stem) or is_quarterly(path):
        return False
    p = period_from_filename(path.stem)
    return p is not None and not p.is_quarter


def find_annual_reports(companies: Optional[List[str]] = None,
                        reports_dir: Optional[Path] = None) -> List[Path]:
    """All annual-report PDFs, optionally for some NSE symbols only."""
    return [p for p in sorted(_reports_dir(reports_dir).glob("*/*.pdf"))
            if is_annual_report(p) and (not companies or p.parent.name in companies)]


def annual_report_pdf(company: str, fy_end: int, reports_dir: Optional[Path] = None) -> Optional[Path]:
    """The annual report for one company-year (standard name first, then any matching file)."""
    folder = _reports_dir(reports_dir) / company
    preferred = folder / f"FY{fy_end}_annual_report.pdf"
    if preferred.exists():
        return preferred
    for p in sorted(folder.glob("*.pdf")) if folder.exists() else []:
        if is_annual_report(p) and period_from_filename(p.stem) == Period(fy_end):
            return p
    return None


def companion_brsr(annual_report: Path, fy_end: Optional[int]) -> Optional[Path]:
    """A separately published BRSR for the same company and fiscal year, if present."""
    if fy_end is None:
        return None
    for p in sorted(annual_report.parent.glob("*.pdf")):
        if (re.search(r"brsr|sustainab", p.stem, re.I) and not is_quarterly(p)
                and period_from_filename(p.stem) == Period(fy_end)):
            return p
    return None


def find_quarterly_documents(companies: Optional[List[str]] = None, period: Optional[Period] = None,
                             doc_types: Optional[List[str]] = None,
                             reports_dir: Optional[Path] = None) -> List[Path]:
    """Quarterly documents (standard names), filtered by symbol, period and doc type."""
    out = []
    for p in sorted(_reports_dir(reports_dir).glob("*/*")):
        if p.suffix.lower() not in (".pdf", ".xml", ".xbrl", ".html", ".htm", ".txt"):
            continue
        per, dt = period_from_filename(p.stem), doc_type_of(p)
        if not (per and per.is_quarter and dt in QUARTERLY_DOC_TYPES):
            continue
        if companies and p.parent.name not in companies:
            continue
        if period and per != period:
            continue
        if doc_types and dt not in doc_types:
            continue
        out.append(p)
    return out
