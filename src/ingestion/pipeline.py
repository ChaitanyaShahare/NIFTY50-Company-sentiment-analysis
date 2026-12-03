"""
Ingestion pipeline.

Orchestrates PDF parsing → cleaning → section detection → output saving for
every annual report under data/reports/<SYMBOL>/.

Expected layout (written by scripts/run/run_download.py, or placed manually):
    data/reports/RELIANCE/FY2025_annual_report.pdf     (FY2024-25)
    data/reports/RELIANCE/FY2025_brsr.pdf              (optional, if separate)
Any PDF whose filename carries a fiscal year (e.g. "AR_2024-25.pdf") is also
accepted; files whose names contain "brsr" or "results" are treated as
companion documents rather than annual reports.
"""
import re
import sys
import concurrent.futures
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Optional, Tuple

REPORT_TIMEOUT = 900  # seconds; Indian integrated reports often run to 400+ pages

from .pdf_parser import extract_pages
from .text_cleaner import clean_document
from .section_detector import split_into_sections, split_into_sections_with_overrides, section_summary
from .llm_section_detector import detect_sections_with_llm
from .. import config
from ..common.fiscal import fy_from_filename, fy_label
from ..common.io import append_csv, read_json, write_json
from .discovery import companion_brsr, find_annual_reports

# Minimum number of real sections before the LLM fallback is triggered.
# "preamble" doesn't count — we need at least this many named sections.
LLM_FALLBACK_THRESHOLD = 2

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
REPORTS_DIR  = config.REPORTS_DIR
OUTPUT_DIR   = config.EXTRACTED_DIR
TEXT_DIR     = config.TEXT_DIR
JSON_DIR     = config.SECTIONS_DIR
CSV_DIR      = config.CSV_DIR



# ---------------------------------------------------------------------------
# Metadata helpers
# ---------------------------------------------------------------------------

def get_metadata(pdf_path: Path) -> Dict:
    """company = NSE symbol (folder name); year = fiscal END year (2025 = FY2024-25)."""
    symbol = pdf_path.parent.name
    fy_end = fy_from_filename(pdf_path.stem)
    comp = config.get_company(symbol)
    try:
        source = str(pdf_path.resolve().relative_to(config.ROOT_DIR))
    except ValueError:
        source = pdf_path.name
    return {
        "company": symbol,
        "company_name": comp.name if comp else symbol,
        "year": fy_end,
        "fy_label": fy_label(fy_end) if fy_end else None,
        "statement_template": comp.template if comp else "corporate",
        "report_name": pdf_path.name,
        "source_path": source,
        "processed_at": datetime.now().isoformat(),
    }


# ---------------------------------------------------------------------------
# Single-report processing
# ---------------------------------------------------------------------------

def process_report(pdf_path: Path) -> Dict:
    """
    Run the ingestion pipeline on one PDF.

    Returns a result dict with:
        metadata        : company / year / path info
        total_pages     : raw page count
        cleaned_pages   : pages remaining after cleaning
        sections        : dict of named section dicts
        full_text       : complete cleaned text (all pages joined)
    """
    meta = get_metadata(pdf_path)

    # Stage 1 — extract
    pages = extract_pages(str(pdf_path))

    # Stage 2 — clean
    cleaned = clean_document(pages)

    # Stage 3 — section detection (regex-based, then LLM fallback if needed)
    sections = split_into_sections(cleaned)
    real_sections = [k for k in sections if k != "preamble"]
    if len(real_sections) < LLM_FALLBACK_THRESHOLD:
        company = meta["company"]
        year    = meta["year"]
        print(f"  [LLM] Fewer than {LLM_FALLBACK_THRESHOLD} sections in {company} {year} "
              f"— trying Gemini fallback ...", flush=True)
        overrides = detect_sections_with_llm(cleaned, company, year)
        if overrides:
            sections = split_into_sections_with_overrides(cleaned, overrides)
            print(f"  [LLM] Gemini found overrides: {list(overrides.keys())}", flush=True)

    # Separately published BRSR: it is the full filing, so it replaces whatever
    # the annual report carries (often only a summary or a link to it).
    brsr_pdf = companion_brsr(pdf_path, meta["year"])
    if brsr_pdf:
        brsr_pages = clean_document(extract_pages(str(brsr_pdf)))
        text = "\n".join(p["text"] for p in brsr_pages)
        sections["brsr"] = {
            "text": text, "heading": f"BRSR ({brsr_pdf.name})",
            "pages": [], "char_count": len(text),
        }

    # Build page_num → tables lookup from cleaned pages
    page_tables: Dict[int, list] = {
        p["page_num"]: p.get("tables", []) for p in cleaned
    }

    # Attach tables to each section based on page membership
    for sec in sections.values():
        sec_tables = []
        for pg in sec.get("pages", []):
            for tbl in page_tables.get(pg, []):
                sec_tables.append({"page": pg, "rows": tbl})
        sec["tables"] = sec_tables

    # Assemble full cleaned text and record per-page offsets
    parts = []
    page_offsets = []
    cursor = 0
    for p in cleaned:
        page_offsets.append({"page_num": p["page_num"], "offset": cursor})
        parts.append(p["text"])
        cursor += len(p["text"]) + 2  # +2 for the "\n\n" separator
    full_text = "\n\n".join(parts)

    return {
        "metadata": meta,
        "total_pages": len(pages),
        "cleaned_pages": len(cleaned),
        "sections": sections,
        "full_text": full_text,
        "page_offsets": page_offsets,
    }


# ---------------------------------------------------------------------------
# Output saving
# ---------------------------------------------------------------------------

def save_outputs(result: Dict) -> Tuple[Path, Path]:
    """Save cleaned text + structured JSON; append rows to CSV manifests."""
    company = result["metadata"]["company"]
    year    = result["metadata"]["year"]
    slug    = f"{company}_{year}"

    TEXT_DIR.mkdir(parents=True, exist_ok=True)
    JSON_DIR.mkdir(parents=True, exist_ok=True)
    CSV_DIR.mkdir(parents=True, exist_ok=True)

    # --- Full cleaned text ---
    text_path = TEXT_DIR / f"{slug}.txt"
    text_path.write_text(result["full_text"], encoding="utf-8")

    # --- Structured JSON ---
    json_data = {
        "metadata": result["metadata"],
        "total_pages": result["total_pages"],
        "cleaned_pages": result["cleaned_pages"],
        "page_offsets": result.get("page_offsets", []),
        "sections": {
            name: {
                "heading":    sec["heading"],
                "pages":      sec["pages"],
                "char_count": sec["char_count"],
                "text":       sec["text"],
                "tables":     sec.get("tables", []),
            }
            for name, sec in result["sections"].items()
        },
    }
    json_path = write_json(JSON_DIR / f"{slug}.json", json_data)

    append_csv(CSV_DIR / "manifest.csv",
               _manifest_row(company, year, json_data, text_path, json_path, len(result["full_text"])))
    for row in _section_rows(company, year, result["sections"]):
        append_csv(CSV_DIR / "sections.csv", row)

    return text_path, json_path


def _manifest_row(company: str, year, data: Dict, text_path: Path, json_path: Path,
                  full_text_chars: int) -> Dict:
    return {
        "company":         company,
        "year":            year,
        "total_pages":     data.get("total_pages", ""),
        "cleaned_pages":   data.get("cleaned_pages", ""),
        "sections_found":  "|".join(k for k in data.get("sections", {}) if k != "preamble"),
        "full_text_chars": full_text_chars,
        "text_file":       str(text_path),
        "json_file":       str(json_path),
        "processed_at":    data.get("metadata", {}).get("processed_at", ""),
    }


def _section_rows(company: str, year, sections: Dict) -> List[Dict]:
    return [{
        "company":    company,
        "year":       year,
        "section":    name,
        "heading":    sec.get("heading", ""),
        "page_start": sec["pages"][0] if sec.get("pages") else "",
        "page_end":   sec["pages"][-1] if sec.get("pages") else "",
        "char_count": sec.get("char_count", 0),
    } for name, sec in sections.items() if name != "preamble"]


# ---------------------------------------------------------------------------
# CSV rebuild — regenerates clean CSVs from existing JSON files
# ---------------------------------------------------------------------------

def rebuild_csvs() -> None:
    """
    Rebuild manifest.csv and sections.csv from scratch using the existing
    JSON outputs.  Fixes duplicate rows that accumulate from repeated runs.
    """
    json_files = sorted(JSON_DIR.glob("*.json"))
    if not json_files:
        print("No JSON files found to rebuild from.")
        return

    CSV_DIR.mkdir(parents=True, exist_ok=True)
    manifest_path = CSV_DIR / "manifest.csv"
    sections_path = CSV_DIR / "sections.csv"

    # Truncate both files
    manifest_path.unlink(missing_ok=True)
    sections_path.unlink(missing_ok=True)

    print(f"\nRebuilding CSVs from {len(json_files)} JSON files ...")
    for jf in json_files:
        data = read_json(jf)
        company, year = data["metadata"]["company"], data["metadata"]["year"]
        text_file = TEXT_DIR / f"{company}_{year}.txt"
        chars = len(text_file.read_text(encoding="utf-8")) if text_file.exists() else 0
        append_csv(manifest_path, _manifest_row(company, year, data, text_file, jf, chars))
        for row in _section_rows(company, year, data.get("sections", {})):
            append_csv(sections_path, row)

    print(f"  manifest.csv  -> {manifest_path}")
    print(f"  sections.csv  -> {sections_path}\n")


# ---------------------------------------------------------------------------
# Redetect-only runner (no PDF re-parsing)
# ---------------------------------------------------------------------------

def redetect_sections(companies: Optional[List[str]] = None) -> None:
    """
    Re-run section detection only on already-processed reports.

    Reads the existing .txt + .json outputs (no PDF access), re-runs
    split_into_sections on the cleaned text, and writes updated JSON +
    sections.csv.  Much faster than a full re-process — use this to
    iterate on section patterns without waiting for PDF extraction.
    """
    json_files = sorted(JSON_DIR.glob("*.json"))
    if companies:
        json_files = [
            f for f in json_files
            if any(f.stem.startswith(c) for c in companies)
        ]

    if not json_files:
        print("No JSON files found to redetect.")
        return

    print(f"\n{'='*60}")
    print(f"  Redetect sections — {len(json_files)} reports")
    print(f"{'='*60}\n")

    # Rebuild sections.csv from scratch for affected companies
    sections_path = CSV_DIR / "sections.csv"

    updated = 0
    for json_path in json_files:
        slug = json_path.stem
        txt_path = TEXT_DIR / f"{slug}.txt"
        if not txt_path.exists():
            print(f"  [SKIP] {slug:<35} no .txt file")
            continue

        try:
            existing = read_json(json_path)
            full_text = txt_path.read_text(encoding="utf-8")

            page_offsets = existing.get("page_offsets")
            if page_offsets:
                # Exact reconstruction using stored character offsets
                recon_pages = []
                for i, po in enumerate(page_offsets):
                    start = po["offset"]
                    end   = page_offsets[i + 1]["offset"] if i + 1 < len(page_offsets) else len(full_text)
                    recon_pages.append({"page_num": po["page_num"], "text": full_text[start:end]})
            else:
                # Fallback: divide at LINE boundaries so headings are never split.
                # Page numbers are approximate but all lines stay intact.
                total_pages = existing.get("cleaned_pages") or existing.get("total_pages") or 1
                all_lines = full_text.split("\n")
                lines_per_page = max(1, len(all_lines) // total_pages)
                recon_pages = []
                for i in range(total_pages):
                    start = i * lines_per_page
                    end   = start + lines_per_page if i < total_pages - 1 else len(all_lines)
                    recon_pages.append({"page_num": i + 1, "text": "\n".join(all_lines[start:end])})

            sections = split_into_sections(recon_pages)

            # LLM fallback if too few sections detected
            real_sections = [k for k in sections if k != "preamble"]
            if len(real_sections) < LLM_FALLBACK_THRESHOLD:
                m = re.match(r"^(.+?)_(\d{4})$", slug)
                llm_company = m.group(1) if m else slug
                llm_year    = int(m.group(2)) if m else 0
                print(f"  [LLM] Trying Gemini for {slug} ...", flush=True)
                overrides = detect_sections_with_llm(recon_pages, llm_company, llm_year)
                if overrides:
                    sections = split_into_sections_with_overrides(recon_pages, overrides)
                    print(f"  [LLM] Overrides applied: {list(overrides.keys())}", flush=True)

            # Update JSON in place
            existing["sections"] = {
                name: {
                    "heading":    sec["heading"],
                    "pages":      sec["pages"],
                    "char_count": sec["char_count"],
                    "text":       sec["text"],
                }
                for name, sec in sections.items()
            }
            write_json(json_path, existing)

            # Append section rows
            m = re.match(r"^(.+?)_(\d{4})$", slug)
            company = m.group(1) if m else slug
            year    = int(m.group(2)) if m else 0

            for row in _section_rows(company, year, sections):
                append_csv(sections_path, row)

            sec_info = section_summary(sections)
            print(f"  [OK] {slug:<35} {sec_info}")
            updated += 1

        except Exception as exc:
            print(f"  [ERR] {slug:<35} {exc}", file=sys.stderr)

    print(f"\n{'='*60}")
    print(f"  Done — {updated} redetected")
    print(f"{'='*60}\n")


# ---------------------------------------------------------------------------
# Pipeline runner
# ---------------------------------------------------------------------------

def run_pipeline(
    companies: Optional[List[str]] = None,
    skip_existing: bool = False,
) -> Tuple[List[Dict], List[Dict]]:
    """
    Run the ingestion pipeline over all matched PDFs.

    Args:
        companies     : if given, only process these NSE symbols (folder names).
        skip_existing : if True, skip reports whose JSON output already exists.

    Returns:
        (results, errors) — lists of metadata dicts and error dicts.
    """
    all_pdfs = find_annual_reports(companies)

    if not all_pdfs:
        print(f"No annual-report PDFs found under {REPORTS_DIR}. Run scripts/run/run_download.py "
              "or place PDFs as <SYMBOL>/FY<yyyy>_annual_report.pdf.")
        return [], []

    print(f"\n{'='*60}")
    print(f"  Ingestion — {len(all_pdfs)} reports to process")
    print(f"{'='*60}\n")

    results: List[Dict] = []
    errors: List[Dict] = []
    skipped = 0

    for pdf_path in all_pdfs:
        company = pdf_path.parent.name
        fy_end = fy_from_filename(pdf_path.stem)
        year = fy_end or "????"
        label = f"{company} {fy_label(fy_end) if fy_end else year}"
        slug  = f"{company}_{year}"

        if skip_existing and (JSON_DIR / f"{slug}.json").exists():
            print(f"  [SKIP] {label:<30} already processed")
            skipped += 1
            continue

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                future = ex.submit(process_report, pdf_path)
                try:
                    result = future.result(timeout=REPORT_TIMEOUT)
                except concurrent.futures.TimeoutError:
                    future.cancel()
                    raise TimeoutError(
                        f"timed out after {REPORT_TIMEOUT}s — PDF may be corrupt or too complex"
                    )

            text_path, json_path = save_outputs(result)

            sec_info = section_summary(result["sections"])
            print(
                f"  [OK] {label:<30} "
                f"{result['cleaned_pages']:>3} pages  |  {sec_info}"
            )
            results.append(result["metadata"])

        except Exception as exc:
            print(f"  [ERR] {label:<30} {exc}", file=sys.stderr)
            errors.append({"path": str(pdf_path), "error": str(exc)})

    print(f"\n{'='*60}")
    print(f"  Done — {len(results)} processed, {len(errors)} failed, {skipped} skipped")
    if errors:
        print("\n  Failed reports:")
        for e in errors:
            print(f"    {e['path']}  ->  {e['error']}")
    print(f"{'='*60}\n")
    print(f"  Outputs saved to: {OUTPUT_DIR}")
    print(f"    text/       — cleaned full text (.txt)")
    print(f"    sections/   — section-split structured data (.json)")
    print(f"    csv/        — manifest.csv + sections.csv\n")

    return results, errors
