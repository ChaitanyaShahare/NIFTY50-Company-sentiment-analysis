"""
PDF Parser
Extracts raw text page-by-page from annual report PDFs.

Primary extractor: pdfplumber (handles most PDFs well).
Fallback extractor: PyMuPDF (fitz) — used when pdfplumber produces CID-encoded
garbage (PDFs with custom font encodings, common in designed integrated reports).
CID encoding appears as many "(cid:NN)" sequences in the output.
"""
import re
import pdfplumber
from pathlib import Path
from typing import List, Dict

_CID_RE = re.compile(r"\(cid:\d+\)")
_CID_THRESHOLD = 0.15   # if >15% of chars are CID codes, fall back to PyMuPDF


def _is_cid_encoded(pages: List[Dict]) -> bool:
    """Return True if extracted text is mostly CID-encoded garbage."""
    sample = " ".join(p["text"] for p in pages[:20])
    if not sample:
        return False
    cid_count = len(_CID_RE.findall(sample))
    # Each "(cid:NN)" is ~9 chars; if they make up >15% of text, it's garbage
    return (cid_count * 9) / len(sample) > _CID_THRESHOLD


def _clean_table(raw_table: List) -> List[List[str]]:
    """Normalise a raw pdfplumber table into clean string rows."""
    rows = []
    for row in raw_table or []:
        if row is None:
            continue
        cells = [c.strip() if c else "" for c in row]
        if any(c for c in cells):   # skip fully empty rows
            rows.append(cells)
    return rows


def _extract_with_pdfplumber(pdf_path: str) -> List[Dict]:
    pages = []
    with pdfplumber.open(pdf_path) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            text = page.extract_text(x_tolerance=3, y_tolerance=3) or ""

            # Table extraction — each page may contain multiple tables
            tables: List[List[List[str]]] = []
            for raw in page.extract_tables() or []:
                cleaned = _clean_table(raw)
                if cleaned:
                    tables.append(cleaned)

            pages.append({
                "page_num": page_num,
                "text": text,
                "char_count": len(text),
                "tables": tables,
            })
    return pages


def _extract_with_pymupdf(pdf_path: str) -> List[Dict]:
    try:
        import fitz
    except ImportError:
        raise ImportError(
            "PyMuPDF is required as a fallback parser. "
            "Run: pip install pymupdf"
        )
    pages = []
    doc = fitz.open(pdf_path)
    for page_num, page in enumerate(doc, start=1):
        text = page.get_text() or ""
        pages.append({
            "page_num": page_num,
            "text": text,
            "char_count": len(text),
            "tables": [],   # PyMuPDF fallback: no table extraction
        })
    doc.close()
    return pages


def extract_pages(pdf_path: str) -> List[Dict]:
    """
    Extract text from each page of a PDF.

    Tries pdfplumber first. If the output is CID-encoded garbage (custom font
    encoding), automatically retries with PyMuPDF.

    Returns a list of dicts:
        page_num   : 1-based page number
        text       : extracted text (empty string if blank page)
        char_count : length of extracted text
    """
    pages = _extract_with_pdfplumber(pdf_path)

    if _is_cid_encoded(pages):
        print(
            f"  [parser] CID encoding detected in {Path(pdf_path).name} "
            f"— retrying with PyMuPDF",
            flush=True,
        )
        pages = _extract_with_pymupdf(pdf_path)

    return pages
