"""
Ingestion: annual-report PDFs -> cleaned text + section-split JSON.

Input   data/reports/<SYMBOL>/FY<yyyy>_annual_report.pdf  (+ optional FY<yyyy>_brsr.pdf)
Output  data/extracted/text/, data/extracted/sections/, data/extracted/csv/

    python scripts/run/run_ingestion.py                    # all PDFs, skip already processed
    python scripts/run/run_ingestion.py TCS INFY           # specific NSE symbols
    python scripts/run/run_ingestion.py --reprocess        # re-run everything
    python scripts/run/run_ingestion.py --redetect [SYM]   # re-run section detection only
    python scripts/run/run_ingestion.py --add-tables [SYM] # add pdfplumber tables to section JSONs
    python scripts/run/run_ingestion.py --rebuild-csv      # rebuild the manifest CSVs
"""
import sys

import _bootstrap

_bootstrap.setup()

from src.ingestion.pipeline import rebuild_csvs, redetect_sections, run_pipeline
from src.ingestion.table_enricher import enrich_all

if __name__ == "__main__":
    args = sys.argv[1:]
    companies = [a.upper() for a in args if not a.startswith("--")] or None
    if "--rebuild-csv" in args:
        rebuild_csvs()
    elif "--redetect" in args:
        redetect_sections(companies)
    elif "--add-tables" in args:
        enrich_all(companies)
    else:
        run_pipeline(companies, skip_existing="--reprocess" not in args)
