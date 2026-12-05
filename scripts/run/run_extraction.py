"""
Extraction: section JSONs -> structured Ind AS records (₹ crore) + India signals.

Per report: statement tables and regex (consolidated first, standalone kept
separately) -> Gemini gap-fill if key fields are missing -> sector KPIs ->
derived ratios -> governance & regulatory signals -> qualitative summaries ->
NLP (spaCy / FinBERT / SBERT) -> validation.

Output  data/financial/records/<SYMBOL>_<fy_end>.json, financials.csv, events.csv,
        india_signals.csv, missing_values.csv, by_company/

    python scripts/run/run_extraction.py                       # all, skip done
    python scripts/run/run_extraction.py TCS HDFCBANK          # specific symbols
    python scripts/run/run_extraction.py --sample [SYM] [2025] # one company (default RELIANCE)
    python scripts/run/run_extraction.py --reprocess TCS       # force re-extract
    python scripts/run/run_extraction.py --no-qualitative      # skip LLM summaries
    python scripts/run/run_extraction.py --no-nlp              # skip spaCy/FinBERT/SBERT
    python scripts/run/run_extraction.py --rebuild-csv         # rebuild CSVs from records/
    python scripts/run/run_extraction.py --company-csvs        # per-company CSVs
"""
import sys

import _bootstrap

_bootstrap.setup()

from src.extraction.pipeline import generate_company_csvs, rebuild_csvs, run_extraction, run_sample

if __name__ == "__main__":
    args = sys.argv[1:]
    extra = [a for a in args if not a.startswith("--")]
    qual = "--no-qualitative" not in args
    if "--rebuild-csv" in args:
        rebuild_csvs()
    elif "--company-csvs" in args:
        generate_company_csvs()
    elif "--sample" in args:
        syms = [a.upper() for a in extra if not a.isdigit()]
        years = [int(a) for a in extra if a.isdigit()] or None
        run_sample(syms[0] if syms else "RELIANCE", years, run_qualitative=qual,
                   skip_existing="--reprocess" not in args, run_nlp="--no-nlp" not in args)
    else:
        run_extraction(companies=[a.upper() for a in extra] or None,
                       skip_existing="--reprocess" not in args,
                       run_qualitative=qual, run_nlp="--no-nlp" not in args)
