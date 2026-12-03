"""
Table Enricher
Adds pdfplumber table data to already-processed section JSON files without
re-running the full text extraction / cleaning / section-detection pipeline.

Key optimisation: only extracts tables from pages that belong to the
financial_statements and mda sections (typically 20-50 pages), NOT every
page in the document (which could be 400+). This makes it 10-20x faster.
"""
import json
import logging
import sys
from pathlib import Path
from typing import Dict, List, Optional

import pdfplumber

# Suppress pdfplumber's noisy color/font warnings
logging.getLogger("pdfplumber").setLevel(logging.ERROR)
logging.getLogger("pdfminer").setLevel(logging.ERROR)

from .. import config
from .discovery import annual_report_pdf

REPORTS_DIR = config.REPORTS_DIR
JSON_DIR    = config.SECTIONS_DIR

# Only extract tables from these sections — others (risk management, BRSR, etc.)
# rarely contain the statement tables needed for metric extraction.
TARGET_SECTIONS = {
    "financial_statements", "notes_to_financial_statements",
    "standalone_financial_statements", "standalone_notes", "mda",
}


def _clean_table(raw_table: List) -> List[List[str]]:
    rows = []
    for row in raw_table or []:
        if row is None:
            continue
        cells = [c.strip() if c else "" for c in row]
        if any(c for c in cells):
            rows.append(cells)
    return rows



def enrich_one(json_path: Path, *, verbose: bool = True) -> bool:
    """
    Enrich a single JSON file with table data extracted only from the pages
    belonging to target sections. Returns True on success.
    """
    data = json.loads(json_path.read_text(encoding="utf-8"))
    meta    = data.get("metadata", {})
    company = meta.get("company", "")
    year    = meta.get("year")

    pdf_path = annual_report_pdf(company, year)
    if pdf_path is None:
        if verbose:
            print(f"  [SKIP] {json_path.stem:<35} PDF not found", file=sys.stderr)
        return False

    # Collect the page numbers we actually need to open
    sections = data.get("sections", {})
    pages_needed: Dict[int, List[str]] = {}   # page_num → [section_names]
    for sec_name, sec in sections.items():
        if sec_name not in TARGET_SECTIONS:
            continue
        for pg in sec.get("pages", []):
            pages_needed.setdefault(pg, []).append(sec_name)

    if not pages_needed:
        # No target sections found — write empty tables and move on
        for sec in sections.values():
            sec["tables"] = []
        json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        if verbose:
            print(f"  [SKIP] {json_path.stem:<35} no target section pages")
        return True

    # Extract tables only from the needed pages
    page_tables: Dict[int, List] = {}
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            total_pages = len(pdf.pages)
            for pg in sorted(pages_needed.keys()):
                idx = pg - 1          # pdfplumber is 0-indexed
                if idx < 0 or idx >= total_pages:
                    continue
                tables = []
                for raw in pdf.pages[idx].extract_tables() or []:
                    cleaned = _clean_table(raw)
                    if cleaned:
                        tables.append(cleaned)
                if tables:
                    page_tables[pg] = tables
    except Exception as exc:
        if verbose:
            print(f"  [ERR]  {json_path.stem:<35} {exc}", file=sys.stderr)
        return False

    # Write tables into each section; non-target sections get an empty list
    total_tables = 0
    for sec_name, sec in sections.items():
        sec_tables = []
        if sec_name in TARGET_SECTIONS:
            for pg in sec.get("pages", []):
                for tbl in page_tables.get(pg, []):
                    sec_tables.append({"page": pg, "rows": tbl})
        sec["tables"] = sec_tables
        total_tables += len(sec_tables)

    json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    if verbose:
        n_pages = len(pages_needed)
        print(f"  [OK]   {json_path.stem:<35} {n_pages} pages scanned, {total_tables} tables saved", flush=True)
    return True


def enrich_all(companies: Optional[List[str]] = None) -> None:
    """Enrich all (or selected) JSON files with table data."""
    json_files = sorted(JSON_DIR.glob("*.json"))
    if companies:
        json_files = [
            f for f in json_files
            if any(f.stem.startswith(c) for c in companies)
        ]

    if not json_files:
        print("No JSON files found.", flush=True)
        return

    print(f"\n{'='*60}", flush=True)
    print(f"  Table Enrichment — {len(json_files)} reports", flush=True)
    print(f"  (scanning financial_statements + mda + notes pages only)", flush=True)
    print(f"{'='*60}\n", flush=True)

    ok = fail = 0
    for i, jf in enumerate(json_files, 1):
        print(f"  [{i:>2}/{len(json_files)}] {jf.stem}", end=" ... ", flush=True)
        if enrich_one(jf, verbose=False):
            ok += 1
            print("done", flush=True)
        else:
            fail += 1
            print("SKIP/ERR", flush=True)

    print(f"\n{'='*60}", flush=True)
    print(f"  Done — {ok} enriched, {fail} failed/skipped", flush=True)
    print(f"{'='*60}\n", flush=True)
