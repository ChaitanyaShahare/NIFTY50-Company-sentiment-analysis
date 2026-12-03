"""
Extraction pipeline.

Flow per report (one NSE symbol × one fiscal year):
  1. Load the ingestion JSON (sections, tables, metadata)
  2. Rule-based Ind AS extraction (consolidated primary, standalone secondary)
  3. PDF-table fallback, then Gemini fallback / gap-fill when too few metrics
  4. Sector KPI pack (regex, no API cost)
  5. India-specific governance & regulatory signals (rules, optional LLM filter)
  6. Qualitative extraction (one Gemini call, cached)
  7. NLP layer (spaCy + FinBERT + Sentence-BERT, cached)
  8. Derived values, validation, missing-value flags
  9. Save CompanyYearRecord JSON and master CSVs
All monetary values are stored in ₹ crore.
"""
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .. import config
from ..common.io import append_csv, read_json, write_csv, write_json
from ..common.fiscal import fy_label
from .financial_extractor import MIN_REGEX_HITS, extract_financials_regex
from .india_signals import extract_india_signals
from .kpi_extractor import apply_kpis_to_record, extract_kpis, get_kpi_units
from .llm_extractor import apply_llm_results, extract_with_llm, fill_gaps_with_llm
from .nlp_extractor import run_nlp_extraction
from .qualitative_extractor import extract_qualitative
from ..ingestion.text_cleaner import repair_glyphs
from .schema import CompanyYearRecord
from .statement_locator import split_pages
from .table_extractor import extract_from_pdf_tables

# ── Paths ─────────────────────────────────────────────────────────────────────
JSON_INPUT_DIR = config.SECTIONS_DIR
TEXT_DIR       = config.TEXT_DIR
OUTPUT_DIR     = config.FINANCIAL_DIR
JSON_OUT_DIR   = config.RECORDS_DIR
CACHE_DIR      = config.CACHE_DIR
FINANCIAL_CSV  = OUTPUT_DIR / "financials.csv"
EVENTS_CSV     = OUTPUT_DIR / "events.csv"
SIGNALS_CSV    = OUTPUT_DIR / "india_signals.csv"
MISSING_CSV    = OUTPUT_DIR / "missing_values.csv"


def _llm_available() -> bool:
    from ..common.llm_guard import gemini_enabled
    return gemini_enabled()


# ── Single-report processing ──────────────────────────────────────────────────

def process_report(
    json_path: Path,
    *,
    run_qualitative: bool = True,
    run_nlp: bool = True,
    skip_existing: bool = True,
) -> Optional[CompanyYearRecord]:
    slug = json_path.stem
    out_path = JSON_OUT_DIR / f"{slug}.json"
    if skip_existing and out_path.exists():
        return None

    raw = read_json(json_path)
    meta = raw["metadata"]
    company = meta["company"]
    year = int(meta["year"])
    comp = config.get_company(company)
    template = meta.get("statement_template") or (comp.template if comp else "corporate")

    sections: Dict[str, str] = {}
    section_tables: Dict[str, list] = {}
    for k, v in raw.get("sections", {}).items():
        sections[k] = v.get("text", "")
        section_tables[k] = v.get("tables", [])

    record = CompanyYearRecord(
        company=company,
        year=year,
        fy_label=fy_label(year),
        statement_template=template,
        processed_at=datetime.now().isoformat(),
        extraction_method="regex",
    )
    label = f"{company} {record.fy_label}"

    # Full text per page (glyph repair also covers text ingested before it existed)
    txt_path = TEXT_DIR / f"{slug}.txt"
    full_text = txt_path.read_text(encoding="utf-8") if txt_path.exists() else ""
    if full_text:
        offsets = raw.get("page_offsets", [])
        page_texts = [repair_glyphs(t) for t in split_pages(full_text, offsets)]
        sections = {k: repair_glyphs(v) for k, v in sections.items()}
    else:
        page_texts = None

    # ── Step 1: rule-based extraction ────────────────────────────────────────
    has_tables = any(section_tables.values())
    hits = extract_financials_regex(sections, company, year, record,
                                    section_tables=section_tables if has_tables else None,
                                    pages=page_texts)
    print(f"  [{'table+regex' if has_tables else 'regex'}] {label}: {hits} metrics "
          f"({record.basis}, reported in {record.reported_unit})", flush=True)

    # ── Step 1b: PDF table fallback ──────────────────────────────────────────
    if hits < MIN_REGEX_HITS and not has_tables:
        pages = {k: v.get("pages", []) for k, v in raw.get("sections", {}).items()}
        added = extract_from_pdf_tables(company, year, pages, record, sections)
        if added:
            hits += added
            print(f"  [PDF]   {label}: pdfplumber added {added} metrics", flush=True)

    # ── Step 2: Gemini fallback / gap-fill ───────────────────────────────────
    key = "financial_statements" if record.basis == "consolidated" else "standalone_financial_statements"
    fin_text, mda_text = sections.get(key, ""), sections.get("mda", "")
    if _llm_available():
        cache = CACHE_DIR / f"{company}_{year}_financial_llm.json"
        if hits < MIN_REGEX_HITS:
            raw_llm = read_json(cache) if cache.exists() else None
            if raw_llm is None:
                print(f"  [LLM]   {label}: only {hits} rule hits, asking Gemini ...", flush=True)
                raw_llm = extract_with_llm(company, year, record.fy_label, record.basis, template,
                                           fin_text, mda_text)
                if raw_llm:
                    write_json(cache, raw_llm, indent=None)
            if raw_llm:
                n = apply_llm_results(raw_llm, record)
                record.extraction_method = "llm" if hits == 0 else "mixed"
                print(f"  [LLM]   {label}: LLM added {n} metrics", flush=True)
        else:
            record.flag_missing()
            if record.missing_values:
                gaps = fill_gaps_with_llm(company, year, record.fy_label, record.basis, template,
                                          fin_text, mda_text, record.missing_values)
                if gaps and apply_llm_results(gaps, record, fill_only_null=True):
                    record.extraction_method = "mixed"

    # ── Step 3: sector KPIs ──────────────────────────────────────────────────
    kpis = extract_kpis(sections, company, year)
    if kpis:
        record.operational_kpis = {"values": kpis, "units": get_kpi_units(company)}
        apply_kpis_to_record(kpis, record)
        print(f"  [KPI]   {label}: {sum(v is not None for v in kpis.values())}/{len(kpis)} KPIs", flush=True)

    # ── Step 4: derived values (needed by the exceptional-item signal) ───────
    record.compute_derived()

    # ── Step 5: India-specific signals ───────────────────────────────────────
    full_text = repair_glyphs(full_text)
    signals = extract_india_signals(sections, record, full_text=full_text,
                                    page_offsets=raw.get("page_offsets", []),
                                    use_llm=run_qualitative and _llm_available())
    print(f"  [SIG]   {label}: {len(signals)} governance/regulatory signals", flush=True)

    # ── Step 6: qualitative (Gemini) ─────────────────────────────────────────
    if run_qualitative and _llm_available():
        extract_qualitative(sections, company, year, record, cache_dir=CACHE_DIR)

    # ── Step 7: NLP ──────────────────────────────────────────────────────────
    if run_nlp:
        try:
            nlp = run_nlp_extraction(sections, company, year, cache_dir=CACHE_DIR / "nlp")
            record.nlp_entities = nlp.get("entities", {})
            record.nlp_sentiment = nlp.get("sentiment", {})
            record.nlp_evidence = nlp.get("evidence", [])
        except Exception as exc:  # noqa: BLE001 — models are optional
            print(f"  [NLP]   {label}: skipped — {exc}", flush=True)

    # ── Step 8: quality checks ───────────────────────────────────────────────
    record.compute_derived()
    record.flag_missing()
    record.validate()
    return record


# ── Save outputs ──────────────────────────────────────────────────────────────

def save_record(record: CompanyYearRecord) -> Path:
    JSON_OUT_DIR.mkdir(parents=True, exist_ok=True)
    json_path = write_json(JSON_OUT_DIR / f"{record.company}_{record.year}.json", record.to_dict())
    _write_rows(record, append=True)
    return json_path


def _write_rows(record: CompanyYearRecord, append: bool = True) -> None:
    append_csv(FINANCIAL_CSV, record.financial_row())
    for row in record.event_rows():
        append_csv(EVENTS_CSV, row)
    for row in record.signal_rows():
        append_csv(SIGNALS_CSV, row)
    if record.missing_values:
        append_csv(MISSING_CSV, {
            "company": record.company, "year": record.year,
            "missing": "|".join(record.missing_values),
            "flags": "|".join(record.validation_flags),
            "method": record.extraction_method,
        })


def load_record(path: Path) -> CompanyYearRecord:
    return CompanyYearRecord.from_dict(read_json(path))


def rebuild_csvs() -> None:
    """Rebuild the master CSVs from the record JSON files (removes duplicates)."""
    files = sorted(JSON_OUT_DIR.glob("*.json"))
    if not files:
        print("No financial records found to rebuild from.")
        return
    for p in (FINANCIAL_CSV, EVENTS_CSV, SIGNALS_CSV, MISSING_CSV):
        p.unlink(missing_ok=True)
    for f in files:
        _write_rows(load_record(f))
    print(f"Rebuilt CSVs from {len(files)} records in {OUTPUT_DIR}")


def generate_company_csvs() -> None:
    """Write data/financial/by_company/<SYMBOL>_financials.csv and _events.csv."""
    files = sorted(JSON_OUT_DIR.glob("*.json"))
    if not files:
        print("No financial records found.")
        return
    fin_rows: dict = defaultdict(list)
    ev_rows: dict = defaultdict(list)
    for f in files:
        rec = load_record(f)
        fin_rows[rec.company].append(rec.financial_row())
        ev_rows[rec.company].extend(rec.event_rows() + [
            {"company": r["company"], "year": r["year"], "event_type": r["signal_type"],
             "description": r["description"], "section": r["section"], "sentiment": "",
             "financial_links": ""} for r in rec.signal_rows()])
    out_dir = OUTPUT_DIR / "by_company"
    out_dir.mkdir(parents=True, exist_ok=True)
    for company, rows in sorted(fin_rows.items()):
        safe = company.replace("&", "and")
        write_csv(out_dir / f"{safe}_financials.csv", rows, sort_key=lambda r: r["year"])
        evs = ev_rows.get(company, [])
        if evs:
            write_csv(out_dir / f"{safe}_events.csv", evs, sort_key=lambda r: r["year"])
        print(f"  {company:<12} {len(rows)} years, {len(evs)} events/signals")
    print(f"\n  Saved to: {out_dir}\n")


# ── Runners ───────────────────────────────────────────────────────────────────

def _select(companies: Optional[List[str]], years: Optional[List[int]]) -> List[Path]:
    files = sorted(JSON_INPUT_DIR.glob("*.json"))
    out = []
    for f in files:
        sym, _, yr = f.stem.rpartition("_")
        if companies and sym not in companies:
            continue
        if years and (not yr.isdigit() or int(yr) not in years):
            continue
        out.append(f)
    return out


def run_extraction(
    companies: Optional[List[str]] = None,
    years: Optional[List[int]] = None,
    skip_existing: bool = True,
    run_qualitative: bool = True,
    run_nlp: bool = True,
) -> Tuple[List[CompanyYearRecord], List[Dict]]:
    """Run extraction over the ingestion JSON files (optionally filtered)."""
    files = _select(companies, years)
    if not files:
        print("No ingestion JSON files found. Run scripts/run/run_ingestion.py first.")
        return [], []

    print(f"\n{'=' * 60}")
    print(f"  Extraction — {len(files)} reports")
    print(f"  LLM steps: {'enabled' if _llm_available() and run_qualitative else 'disabled'}")
    print(f"  NLP (spaCy+FinBERT+SBERT): {'enabled' if run_nlp else 'disabled'}")
    print(f"{'=' * 60}\n")

    results, errors, skipped = [], [], 0
    for jp in files:
        try:
            rec = process_report(jp, run_qualitative=run_qualitative, run_nlp=run_nlp,
                                 skip_existing=skip_existing)
            if rec is None:
                skipped += 1
                continue
            save_record(rec)
            from ..common.units import format_inr
            print(f"  [OK]  {jp.stem:<22} revenue={format_inr(rec.revenue)}  PAT={format_inr(rec.net_income)}"
                  f"  method={rec.extraction_method}  missing={len(rec.missing_values)}")
            results.append(rec)
        except Exception as exc:  # noqa: BLE001
            print(f"  [ERR] {jp.stem:<22} {exc}", file=sys.stderr)
            errors.append({"slug": jp.stem, "error": str(exc)})

    print(f"\n  Done — {len(results)} extracted, {len(errors)} failed, {skipped} skipped")
    print(f"  Outputs: {OUTPUT_DIR}\n")
    return results, errors


def run_sample(company: str = "RELIANCE", years: Optional[List[int]] = None,
               run_qualitative: bool = True, skip_existing: bool = True,
               run_nlp: bool = True) -> List[CompanyYearRecord]:
    """Process one company (default: the latest configured fiscal years)."""
    years = years or list(range(config.DEFAULT_FY_RANGE[0], config.DEFAULT_FY_RANGE[1] + 1))
    results, _ = run_extraction([company], years, skip_existing=skip_existing,
                                run_qualitative=run_qualitative, run_nlp=run_nlp)
    return results
