"""
PDF table fallback.

Text extraction flattens statement tables into strings, which can merge the
"Note" column, current-year and previous-year figures.  When the section JSON
carries no table data and rule-based extraction found too few metrics, this
module re-opens the source PDF, runs pdfplumber's extract_tables() on the
pages of the primary statements section, and re-runs the same Ind AS label
search over the structured rows.  Only metrics that are still empty are filled.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List, Optional

from .. import config
from ..ingestion.discovery import annual_report_pdf
from . import financial_extractor as fx

logging.getLogger("pdfminer").setLevel(logging.ERROR)

MAX_PAGES = 40



def extract_tables_from_pages(pdf_path: str, page_numbers: List[int]) -> List[Dict]:
    """[{"page": n, "rows": [[cell, ...], ...]}] for the given 1-based pages."""
    import pdfplumber

    out: List[Dict] = []
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for pnum in page_numbers:
                if 1 <= pnum <= len(pdf.pages):
                    for tbl in pdf.pages[pnum - 1].extract_tables() or []:
                        rows = [[(c or "").strip() for c in row] for row in tbl if row]
                        if rows:
                            out.append({"page": pnum, "rows": rows})
    except Exception as exc:  # noqa: BLE001
        print(f"  [PDF] table extraction failed for {pdf_path}: {exc}", flush=True)
    return out


def extract_from_pdf_tables(company: str, year: int, section_pages: Dict[str, List[int]],
                            record, sections: Optional[Dict[str, str]] = None) -> int:
    """Fill still-empty metrics on `record` from PDF tables. Returns metrics filled."""
    pdf_path = annual_report_pdf(company, year)
    if not pdf_path:
        return 0
    key = "financial_statements" if record.basis == "consolidated" else "standalone_financial_statements"
    pages = section_pages.get(key, [])[:MAX_PAGES]
    if not pages:
        return 0
    tables = extract_tables_from_pages(str(pdf_path), pages)
    if not tables:
        return 0

    text = (sections or {}).get(key, "")
    values, _, unit = fx._extract_basis(text, tables, "", record.statement_template, year)
    values = fx._to_crore(values, unit)
    hits = 0
    for metric, val in values.items():
        if hasattr(record, metric) and getattr(record, metric) is None:
            setattr(record, metric, round(val, 4))
            record.set_source(metric, f"{key}:pdf-table", "table", "medium")
            hits += 1
    return hits
