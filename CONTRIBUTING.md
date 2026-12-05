# Contributing

Contributions to the NIFTY 50 Financial Sentiment & Disclosures Analysis repository are welcome.

## Development Setup

1. Fork and clone the repository.
2. Create a Python 3.11+ virtual environment and install dependencies:
   ```bash
   python -m venv .venv
   # Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
   pip install -r requirements.txt
   pip install -e .[dev]
   ```
3. Run the offline test suite and static checks:
   ```bash
   pytest -q
   pyflakes app reports scripts/dev src tests
   ```

## Guidelines

- **Offline tests required:** Every PR must pass `pytest -q` without network access or API keys.
- **No personal references or secrets:** `tests/test_no_personal_refs.py` verifies that tracked files contain no email addresses, absolute machine paths, or personal attributions. Never commit `.env` or real API keys.
- **Never commit third-party filings or generated outputs:** Keep `data/`, `inbox/*` (except `inbox/README.md`), and local PDFs/XMLs/CSVs out of git.
- **Conventions:**
  - All monetary values in the knowledge base must be normalized to `₹ crore` (`src/common/units.py`).
  - All fiscal periods use April–March end-year keys (`FY2025`, `FY2027Q2`) via `src/common/fiscal.py`.
  - Use `src/config.py` for all repository paths; never hardcode absolute paths.
  - Keep Board/KMP and speaker outputs role-only via `src/common/redact.py`.
- **Adding or updating companies:**
  - Use `config/companies_extra.csv` for non-NIFTY 50 companies.
  - Update `config/nifty50.csv` only to reflect official NSE Indices semi-annual reviews, and verify with `python scripts/run/verify_universe.py`.
- **Tuning sentiment rules:**
  - When updating `config/sentiment_overrides.csv` or `config/direction_terms.csv`, add unit tests in `tests/test_quarterly_flags.py` and verify accuracy against labelled samples via `scripts/dev/finbert_check.py`.
