# NIFTY 50 Financial Sentiment & Disclosures Analysis

An end-to-end, agentic Python pipeline for **quarterly management sentiment analysis** and **annual Ind AS filing analysis** across India's **NIFTY 50** (and any user-added NSE/BSE listed company).

It reads **earnings call transcripts**, **press releases**, **investor presentations**, **quarterly results (PDF & NSE XBRL)**, and **annual reports / BRSRs**, scores management tone using **FinBERT + Indian financial phrase rules + optional Gemini LLM**, computes deterministic signal flags and share-price move attributions, and surfaces everything in **PDF/HTML reports**, a **Streamlit dashboard**, and a **natural-language ReAct Query Agent**.

> **Disclaimer:** Research and informational analysis of public disclosures only. **Not financial or investment advice.**

---

## Contents

- [1. Project Overview](#1-project-overview)
- [2. Quick Start](#2-quick-start)
- [3. Repository & Code Architecture](#3-repository--code-architecture)
- [4. Ingestion Process](#4-ingestion-process)
- [5. Analysis Process (Step by Step)](#5-analysis-process-step-by-step)
- [6. Sentiment Analysis Methodology](#6-sentiment-analysis-methodology)
- [7. Explicit Business Rules](#7-explicit-business-rules)
- [8. Agent & LLM Architecture](#8-agent--llm-architecture)
- [9. Annual Report Pipeline](#9-annual-report-pipeline)
- [10. Extending to Any Listed Indian Company](#10-extending-to-any-listed-indian-company)
- [11. Output Formats & Sample JSON](#11-output-formats--sample-json)
- [12. Limitations & Disclaimer](#12-limitations--disclaimer)
- [13. Troubleshooting FAQ](#13-troubleshooting-faq)
- [14. Contributing & License](#14-contributing--license)

---

## 1. Project Overview

Tracking Indian equities requires reading dense quarterly disclosures—often 100+ pages of transcripts, decks, press releases, and Ind AS / Banking / IRDAI filings—while accounting for Indian fiscal calendars (April–March), units (`₹ crore`, `₹ lakh`), and regulatory nuances.

This system provides two integrated workflows sharing a single SQLite knowledge base (`data/knowledge/knowledge.db`):

1. **Quarterly Sentiment, XBRL Results & Share-Price Pipeline (primary focus):**
   - Splits earnings call transcripts into *Opening remarks*, *Management answers*, and *Analyst questions*, scoring each separately and keeping analyst questions out of management's tone.
   - Corrects US-news-trained FinBERT biases on Indian corporate commentary using domain phrase rules (`config/sentiment_overrides.csv`) and measure-direction pairs (`config/direction_terms.csv`) so statements such as *"Gross NPA came down"* or *"cost of funds declined"* score **positive**, not negative.
   - Pairs management tone and topic scores (`-2..+2`) against authoritative NSE XBRL growth figures and NSE share-price returns vs. NIFTY 50 and sector peers.
2. **Annual Report & Trigger-Year Agent Pipeline:**
   - Extracts consolidated and standalone Ind AS financial statements in `₹ crore`, sector KPIs, and India-specific governance/regulatory signals (SEBI actions, promoter pledges, RPTs, contingent liabilities, tax disputes, IBC/NCLT, rating actions, auditor remarks, and role-only Board/KMP changes).
   - Flags trigger years deterministically and runs an 8-node **LangGraph** workflow (`Claude` or `Gemini`) to explain each trigger year with verbatim filing quotes.

All core rules, XBRL parsing, signal flags, and name redaction run locally with zero LLM cost; personal names of executives and analysts are stripped and replaced with roles.

---

## 2. Quick Start

### Prerequisites
- **Python 3.11+** (tested on Python 3.12)
- ~3 GB free disk space if downloading local NLP models (`ProsusAI/finbert`, `all-MiniLM-L6-v2`, `en_core_web_sm`)
- *(Optional)* `GEMINI_API_KEY` and/or `ANTHROPIC_API_KEY` for LLM summaries, topic scores, and query agents (everything runs locally without keys via FinBERT / word-list and rule-based fallbacks)

### Installation

```bash
git clone <your-repo-url>
cd AgenticAi_Financial

python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate

pip install -r requirements.txt

# Optional: improves entity extraction and person-name redaction
python -m spacy download en_core_web_sm
```

### Environment Variables

Copy `.env.example` to `.env` in the repository root:

```bash
cp .env.example .env
```

Edit `.env` (every key is optional):

```ini
GEMINI_API_KEY=...              # Optional: low-confidence FinBERT routing, topics, summaries, QueryAgent
ANTHROPIC_API_KEY=...           # Optional: preferred for annual trigger-year LangGraph agents
GEMINI_FAST_MODEL=gemini-3.5-flash
GEMINI_AGENT_MODEL=gemini-3.5-pro
CLAUDE_MODEL=claude-sonnet-5-5
FINSENT_USE_LLM=1               # Set to 0 to keep all text local and skip API calls
# FINSENT_DATA_DIR=./data       # Custom data directory
# FINSENT_INBOX_DIR=./inbox     # Custom drop-folder directory
```

### First Run: Analyse One Company's Quarter (Drop Folder)

1. Create the drop folder for a company (e.g., `TCS`):
   ```bash
   python scripts/run/run_company_sentiment.py TCS --init
   ```
2. Drop that quarter's `.pdf` or `.txt` files into:
   - `inbox/TCS/1_earnings_call/` (earnings-call transcript)
   - `inbox/TCS/2_press_release_and_presentation/` (press release and/or investor presentation)
   - `inbox/TCS/3_quarterly_results/` (quarterly financial results PDF)
3. Check detected document types and auto-detected quarter:
   ```bash
   python scripts/run/run_company_sentiment.py TCS --check
   ```
4. Run sentiment scoring, share-price attribution, knowledge-base update, and PDF generation:
   ```bash
   python scripts/run/run_company_sentiment.py TCS
   # Offline / fast mode (word-list tone, no FinBERT download, no LLM API calls):
   # python scripts/run/run_company_sentiment.py TCS --fast --no-llm
   ```
5. Open the generated report at `data/output/reports/<FYyyyyQn>/TCS_sentiment_<FYyyyyQn>.pdf`.

### First Run: Multi-Company Quarterly Batch & Dashboard

```bash
# 1. Inspect curated URLs in config/filings_manifest.csv
python scripts/run/run_download.py --list --pilot --quarterly

# 2. Download quarterly filings and NSE XBRL results for the 10 pilot companies
python scripts/run/run_download.py --pilot --quarterly
python scripts/run/run_download.py --pilot --xbrl

# 3. Fetch industry peers & direct competition online (e.g., HDFCBANK -> ICICIBANK, AXISBANK, KOTAKBANK, SBIN)
python scripts/run/run_peers.py --company HDFCBANK

# 4. Run incremental quarterly sentiment + XBRL + signals + price moves + unified PDFs
python scripts/run/run_quarterly.py
# Check status without modifying anything:
# python scripts/run/run_quarterly.py --status

# 5. Launch the Streamlit dashboard or ask the Query Agent
streamlit run app/streamlit_app.py
python scripts/run/run_query.py "Which companies turned more cautious on margins in Q2 FY27?"
```

### Verification

```bash
python scripts/run/verify_universe.py      # check config/nifty50.csv vs official NSE list
python scripts/dev/audit_data.py           # audit extracted annual metrics & units
pytest -q                                  # offline test suite (no API keys or network needed)
```

---

## 3. Repository & Code Architecture

| Path | Purpose |
|---|---|
| `src/config.py` | Central paths (`FINSENT_DATA_DIR`, `FINSENT_INBOX_DIR`), universe loader (`nifty50.csv` + `companies_extra.csv`), model defaults, and macro benchmarks. |
| `src/common/fiscal.py` | Indian April–March fiscal year/quarter parsing (`Period(2027, 2)` ↔ `FY2027Q2` ↔ `Q2 FY2026-27`). |
| `src/common/units.py` | Indian number formatting (`₹1,23,456 cr`) and unit conversion (`lakhs`/`millions`/`thousands` → `₹ crore`). |
| `src/common/llm.py`, `llm_guard.py` | Unified Gemini & Claude client with 429/503 retries, SHA-256 disk response caching, `FINSENT_USE_LLM` toggle, and permanent-error circuit breaker. |
| `src/common/redact.py` | Multi-layer personal name redaction (honorifics, DINs, role context, optional spaCy `PERSON` NER). |
| `src/common/io.py` | Atomic JSON and deduplicated CSV read/write helpers. |
| `src/ingestion/fetcher.py`, `discovery.py` | Manifest-driven downloader (`config/filings_manifest.csv`) and file-naming discovery for annual/quarterly documents. |
| `src/ingestion/pdf_parser.py`, `text_cleaner.py` | `pdfplumber` page/table extraction with automatic `PyMuPDF` (`fitz`) fallback for CID-encoded PDFs; running header/footer cleanup. |
| `src/ingestion/transcript_parser.py` | Parses Indian earnings call transcript layouts into speaker turns (`remarks`, `qa_management`, `qa_analyst`) while discarding speaker names. |
| `src/ingestion/section_detector.py`, `llm_section_detector.py`, `table_enricher.py`, `pipeline.py` | Splits annual reports into Ind AS sections (`mda`, `directors_report`, `brsr`, consolidated vs. standalone statements/notes). |
| `src/extraction/` | Annual financial extraction (`statement_locator.py`, `financial_extractor.py`, `table_extractor.py`, `llm_extractor.py`), `kpi_extractor.py`, `india_signals.py`, `qualitative_extractor.py`, `nlp_extractor.py`, `quarterly_results.py` (NSE XBRL parser), and `schema.py`. |
| `src/quarterly/intake.py` | Drop-folder (`inbox/<SYMBOL>/`) collector, document-type classifier, quarter majority-vote detector, and `_processed/` archiver. |
| `src/quarterly/sentiment.py`, `sentiment_step.py` | Sentence scoring (rules + FinBERT + Gemini fallback), combined tone weighting, topic scoring, and incremental window runner. |
| `src/quarterly/financials.py` | Parses NSE XBRL files, computes comparable top-line/core-profit growth, and cross-checks Gemini figures (`>1%` diff flagged). |
| `src/quarterly/flags.py` | Deterministic quarterly signal rules and sector-aware peer ranks. |
| `src/quarterly/store.py`, `views.py` | Append-only JSON store (`data/quarterly/records/`) and flat `quarterly_tone` views. |
| `src/market/prices.py`, `moves.py`, `peers.py` | User CSV / Yahoo Finance price loader, move attribution, industry peer & direct competition selector, and online peer/news fetcher (`data/peers/`). |
| `src/knowledge/db_builder.py`, `src/analysis/trend_analyzer.py` | Builds SQLite `knowledge.db` (annual + quarterly tables) and computes annual YoY triggers & ratios. |
| `src/agents/graph_design.py`, `query_agent.py` | LangGraph 8-node trigger-year workflow and 12-tool ReAct Q&A agent. |
| `reports/` | Unified PDF & HTML generators (`Table of index` after Page 2, 8Q sentiment + annual Ind AS + peer/competition context): `generate_sentiment_pdf.py`, `generate_pdf_report.py`, `generate_report.py`, `extract_segments.py`, `make_summary_pdf.py`, `report_data.py`. |
| `app/streamlit_app.py` | 4-view Streamlit dashboard (*Company analysis*, *Quarterly tone*, *Sector peers & NIFTY 50*, *Ask the query agent*). |
| `config/` | `nifty50.csv`, `companies_extra.csv`, `filings_manifest.csv`, `sentiment_overrides.csv`, `direction_terms.csv`, `benchmarks/`. |
| `scripts/run/`, `scripts/dev/` | Stage CLI runners and audit/calibration tools (`audit_data.py`, `finbert_check.py`). |
| `tests/` | Offline `pytest` suite using synthetic financial and transcript fixtures. |

---

## 4. Ingestion Process

### Data Sources
- **Company Filings (PDF / TXT):** Direct URLs curated in [`config/filings_manifest.csv`](config/filings_manifest.csv) (from company IR pages and NSE/BSE announcements) or manually placed in `inbox/<SYMBOL>/` or `data/reports/<SYMBOL>/`. The system **never crawls** NSE/BSE websites.
- **NSE XBRL Results (`.xml`):** Machine-readable quarterly filings (`INDAS`, `BANKING`, `NBFC_INDAS`, `LI` taxonomies) saved to `data/quarterly/xbrl/<SYMBOL>/FY<yyyy>Q<n>_results_xbrl_<basis>.xml`.
- **Share Prices (`.csv`):** User-exported NSE/BSE/Yahoo CSVs placed in `data/prices/<SYMBOL>.csv` (highest priority) or fetched automatically via `yfinance` (`<SYMBOL>.NS`, `^NSEI`) and cached in `data/prices/yahoo/`.
- **Macro Benchmarks ([`config/benchmarks/`](config/benchmarks/)):** RBI policy repo rate history (`rbi_repo_rate.csv`) and NIFTY 50 FY closes (`nifty50_fy_returns.csv`).

### Expected Formats & File Naming
- **Accepted formats:** `.pdf` (text-based; scanned image-only PDFs yield `<200` chars and are flagged) and `.txt` for quarterly drop-folder documents; `.xml` for NSE XBRL.
- **Standard filed naming under `data/reports/<SYMBOL>/`:**
  - Quarterly: `FY2027Q2_earnings_call.pdf`, `FY2027Q2_press_release.pdf`, `FY2027Q2_investor_presentation.pdf`, `FY2027Q2_quarterly_results.pdf` (additional files of the same type become `_part2_`).
  - Annual: `FY2026_annual_report.pdf` (+ optional `FY2026_brsr.pdf`).
- **Auto-Detection in `inbox/<SYMBOL>/`:**
  - Subfolders (`1_earnings_call`, `2_press_release_and_presentation`, `3_quarterly_results`) or filename keywords (`transcript`/`concall`, `presentation`/`factsheet`, `press_release`, `result`/`cfs`/`sfs`) determine `doc_type`.
  - Quarter is detected from filename first, then heading patterns (`"Q4 & Full Year FY 2026"`, `"6M FY27"`), then majority vote across quarter mentions in the first 20,000 characters.

### Parsing & Transcript Splitting
- `pdf_parser.py` extracts text page-by-page using `pdfplumber`. If `>15%` of characters in the first 20 pages are `(cid:NN)` font codes, it automatically retries with `PyMuPDF` (`fitz`).
- `transcript_parser.py` strips cover pages/rosters, detects speaker turns across colon (`Name:`), header (`Name – Role`), tagged (`Questioner (...)`), timed (`Name 00:00:01`), and generic (`Management:`) formats, locates the moderator's Q&A handover, labels turns as `remarks`, `qa_management`, or `qa_analyst`, and discards all speaker names.
- Sentences are split with page-footer furniture (`Page X of Y ...`) removed, requiring minimum length `>= 30` chars (`score_text` caps at `2,500` sentences per block).

---

## 5. Analysis Process (Step by Step)

1. **Intake / Discovery:** Scan `inbox/<SYMBOL>/` (drop-folder mode) or `data/reports/<SYMBOL>/` across the target quarter or 8-quarter window. Skip any quarter whose stored `documents` list already matches the files on disk (unless `--refresh-sentiment` or `--reanalyse`).
2. **XBRL Parsing (`financials.py`):** Parse NSE XBRL files for the window plus 4 prior quarters (for YoY/QoQ comparatives) into `data/quarterly/financials/<SYMBOL>_<period>.json`.
3. **Chronological Scoring (`sentiment_step.py`):** Process quarters **oldest first** so each quarter receives the prior quarter's `net_tone` for `change_qoq`.
4. **Rule + FinBERT + Gemini Scoring (`sentiment.py`):**
   - Score each earnings call part (`remarks`, `qa_management`, `qa_analyst`) and each release/deck/results document.
   - Compute weighted combined `net_tone`, `release_minus_call`, `answers_minus_remarks`, and `uncertainty_per_1k`.
   - Call Gemini (when enabled) for sector-pack topic scores (`-2..+2`), executive summary, and fallback results figures.
   - Merge XBRL figures over Gemini figures (`apply_figures`), keeping Gemini's numbers in `results_gemini` and flagging `>1%` differences in `gemini_check`.
5. **Signal Flagging (`flags.py`):** Recompute all 8 deterministic flags and peer ranks across the window without LLM calls.
6. **Share-Price Attribution (`runner.py`, `moves.py`):** Fetch missing prices, compute quarterly return, max drawdown, annualized volatility, and top-3 daily moves, classify the move driver, build numbered evidence `[E1..En]`, and generate a 2–3 sentence explanation (Gemini or rule-based).
7. **Persistence & Reporting (`store.py`, `peers.py`, `generate_sentiment_pdf.py`, `generate_pdf_report.py`):** Save JSON records to `data/quarterly/records/`, merge industry peer/competitor intelligence from `data/peers/`, initialize/update SQLite tables in `data/knowledge/knowledge.db`, render unified PDFs (cover, `About this report`, clickable `Table of index`, 8Q sentiment/peer details, and annual Ind AS sections) to `data/output/reports/<period>/` (and `.../latest/`), and archive inbox originals to `inbox/<SYMBOL>/_processed/<period>/`.

---

## 6. Sentiment Analysis Methodology

### Sentence-Level Classification Cascade (`sentiment.classify`)
Each sentence (`>= 30` chars, up to `2,500` per text block) passes through a 4-stage cascade:
1. **Non-Opinion Filter (`_NON_OPINION`):** Questions (`?...`), greetings (*"Thank you"*, *"Good morning"*), operator/moderator cues, URLs/CINs, and forward-looking/safe-harbor disclaimers are assigned `neutral` (`score = 0.9`).
2. **Indian Phrase Overrides ([`config/sentiment_overrides.csv`](config/sentiment_overrides.csv)):** 5 regex rules (`cost_or_risk_down`, `moderated_growth`, `elevated_costs`, `softness`, `headwinds_persist`) assign `positive`/`negative` at `score = 0.9`, unless a contrast/hedge word (`despite`, `offset`, `but`, `however`, `while`, `could`, `may`, `might`) appears.
3. **Measure-Direction Pairs ([`config/direction_terms.csv`](config/direction_terms.csv)):** Pairs `good_up` measures (revenue, margins, NII, order book, CASA) and `bad_up` measures (costs, GNPA, slippages, debt, attrition) with `up`/`down`/`better`/`worse` verbs within the same clause. When all pairs in the sentence agree and no negation/contrast is present, assigns `positive`/`negative` at `score = 0.9`.
4. **FinBERT + Low-Confidence Gemini Routing:**
   - Remaining sentences go to `ProsusAI/finbert` (CPU by default, `max_length=512`, `batch_size=16`).
   - If `use_llm=True` and FinBERT confidence `< 0.70`, sentences are sent to Gemini in cached batches of 60 (`LLM_BATCH = 60`), receiving confidence weight `0.8`.
   - **Fast / Offline Fallback (`--fast`):** Uses `_POS_WORDS` / `_NEG_WORDS` regex counts (`weight = 1.0` for pos/neg, `0.5` for neutral) and marks `method = "word list"`.

### Net Tone, Uncertainty & Past-Quarter Trends
- **Confidence-Weighted Net Tone (`-1.0` to `+1.0`):**
  $$\text{net\_tone} = \frac{\sum w_{\text{positive}} - \sum w_{\text{negative}}}{\sum w_{\text{positive}} + \sum w_{\text{negative}}}$$
  (Returns `0.0` if no positive or negative sentences exist.)
- **Uncertainty Rate:** Count of hedging words (`UNCERTAINTY_WORDS` — 43 terms including *uncertain, headwind, cautious, muted, soft, slowdown, pressure, deferral, delay*) per `1,000` words (when `words >= 50`).
- **Combined Quarter Tone:** Sentence-weighted group tones combined as:
  - **Earnings Call** (`remarks` + `qa_management`; `qa_analyst` excluded): **50%**
  - **Press Release + Investor Presentation:** **30%**
  - **Quarterly Results Text:** **20%** — *automatically excluded (`in_combined = False`) if the filing is `>= 30` pages (`FULL_STATEMENTS_PAGES`), because interim accounting notes skew FinBERT negative.*
  - Missing groups are reweighted proportionally to sum to `1.0` and marked `coverage: "partial"`.
- **Past Quarters:**
  - **QoQ Delta (`change_qoq` & `shared_tone_change`):** Compares against `prev_quarter(p)`. For the `tone_drop`/`tone_rise` flags, `shared_tone_change` restricts comparison to document groups present in **both** quarters so missing a call doesn't distort tone shifts.
  - **Rolling Uncertainty Baseline:** Compares current `uncertainty_per_1k` against the mean of up to **4 prior quarters**.
  - **8-Quarter Window & Link-Back:** `run_quarterly()` maintains an 8-quarter rolling window; if an older quarter is added later, `_relink_next()` updates the subsequent quarter's `change_qoq`.
  - **Topic Sentiment:** Gemini scores 6 sector-pack topics (`TOPIC_PACKS`) on **`-2` to `+2`** (`null` if not discussed).

---

## 7. Explicit Business Rules

### A. Quarterly Sentiment Signal Flags (`src/quarterly/flags.py`)

| Flag | Label | Rule / Threshold | Severity (`high` vs `medium`) |
|---|---|---|---|
| `tone_drop` | Tone fell sharply | `shared_tone_change <= -0.20` vs. previous quarter | `high` if `<= -0.30`, else `medium` |
| `tone_rise` | Tone rose sharply | `shared_tone_change >= +0.20` vs. previous quarter | `high` if `>= +0.30`, else `medium` |
| `release_brighter` | Release brighter than the call | `(release_minus_call) - window_median >= +0.30` | `high` if `>= +0.45`, else `medium` |
| `qa_cooler` | Answers cooler than prepared remarks | `(answers_minus_remarks) - window_median <= -0.30` | `high` if `<= -0.45`, else `medium` |
| `uncertainty_spike` | More uncertainty language | `uncertainty_per_1k - mean(up to 4 prior quarters) >= +1.5` | `high` if `>= +3.0`, else `medium` |
| `tone_vs_growth` | Tone out of line with growth | (`net_tone >= window_median` AND `core_profit_yoy <= -10%`) OR (`net_tone <= window_Q1` AND `core_profit_yoy >= +15%`) | `high` if `<= -20%` / `>= +30%`, else `medium` |
| `topic_turn` | Topic turned down | Topic score fell by `>= 2` points vs. previous quarter AND ended `< 0` | `high` if drop `<= -4`, else `medium` |
| `low_rank` | Lowest tone among peers | Bottom `<= 10th` percentile within `c.peer_group` (when `>= 4` sector peers have data) or across all analysed companies (`min_group >= 4`) | `high` if ranked last, else `medium` |

### B. Comparable Growth & XBRL Cross-Check (`src/quarterly/financials.py`)

| Template | Comparable Top Line | Comparable Core Profit |
|---|---|---|
| `bank` | Net Interest Income (`interest_earned - interest_expended`) | Standalone Operating Profit − Standalone Other Income |
| `nbfc` | Net Total Income (`revenue - finance_costs`) | `profit_before_tax - exceptional_items - other_income` |
| `insurer` | Net Premium (`net_premium`) | Profit Before Tax (`profit_before_tax`) |
| `corporate` | `revenue_net_of_excise` (if excise duty parsed) else `revenue` | `profit_before_tax - exceptional_items - other_income` |
| **Outlier / Base Guard** | YoY/QoQ growth is marked **"not meaningful"** (`pct = None`) when `base <= 0` or `|growth| > 100%`. | Gemini vs. XBRL differences `> 1.0%` are logged in `gemini_check`. |

### C. Share-Price Driver & Daily Move Rules (`src/market/moves.py`)

| Classification | Rule |
|---|---|
| `no_data` | Missing stock or NIFTY 50 return |
| `flat` | `|stock_return| < 3.0%` AND `|stock_return - nifty_return| < 3.0 pp` |
| `market` | `|stock_return - nifty_return| <= 3.0 pp` |
| `sector` | `|stock_return - sector_peer_avg_return| <= 3.0 pp` |
| `stock_up` / `stock_down` | Otherwise, based on sign of `stock_return - sector_return` (or `nifty_return` if no peers) |
| **Daily Move Labels** | `market-wide day`: NIFTY moved `>= 1.0%` same way; `sector-wide day`: peers moved `>= 2.0%` same way; `stock-specific day`: `|stock| >= 3.0%` while `|NIFTY| < 1.0%`. |

### D. Annual Trigger Rules (`src/analysis/trend_analyzer.py`)

A fiscal year is flagged `is_trigger_year = 1` (unless `|YoY| > 500%` marks `data_quality_suspect = 1`) when any holds:
- `|Revenue YoY| > 20%` or `|PAT YoY| > 20%`
- `Borrowings YoY > +30%` or `Operating Cash Flow YoY < -20%` *(corporates only)*
- `|Δ Net Margin| >= 5.0 pp` YoY
- `|Exceptional Items| > 10%` of `|PBT|`
- `Contingent Liabilities YoY > +25%` OR `> 10%` of Net Worth *(corporate share rule)*
- `Promoter Pledge` up `>= 5.0 pp` YoY
- Rating downgrade / negative outlook, or modified audit opinion / auditor resignation
- **Banks & NBFCs:** `Gross NPA` up `>= 1.0 pp` YoY, or `CRAR < 11.5%` (banks) / `< 15.0%` (NBFCs)

---

## 8. Agent & LLM Architecture

| Component | Role & Tools | Model / Routing | Fallback Behavior |
|---|---|---|---|
| **Quarterly LLM Helpers** (`sentiment.py`, `moves.py`) | 1) Low-confidence sentence labelling (`< 0.70`, batches of 60); 2) Sector topic scoring (`-2..+2`) + summary; 3) Fallback results extraction; 4) `[E#]`-cited price-move explanation. | Gemini (`GEMINI_FAST_MODEL`, JSON mode, disk-cached in `data/financial/cache/llm/`) | FinBERT raw labels kept; topics/summary omitted; XBRL used or figures omitted; deterministic `rule_explanation()` used. |
| **Annual Trigger-Year LangGraph** (`src/agents/graph_design.py`) | `ingestion` (SQLite + sections + quarterly flags) → `processing` → `analysis` (SBERT top-5 evidence + peer percentiles) → `contradiction` (LLM) → `risk` (LLM) → `trigger` (LLM unified narrative + `directly_supported`/`possible`/`insufficient_evidence`) → `validation` (loops to `trigger` up to `MAX_RETRIES=2` if changes exist) → `insight`. | `agent_call()` (cached): Anthropic Claude (`CLAUDE_MODEL`) with 429/503 retries if `ANTHROPIC_API_KEY` is set, else Gemini (`GEMINI_AGENT_MODEL`). | Claude errors/refusals fall back to Gemini; `risk_node` falls back to hard financial thresholds; `trigger_node` falls back to retrieved SBERT snippets. |
| **Query Agent** (`src/agents/query_agent.py`) | 6-step ReAct loop over 12 read-only SQLite/JSON tools: `get_financial_summary`, `get_trigger_analysis`, `list_trigger_years`, `compare_companies`, `get_company_timeline`, `get_key_events`, `get_india_signals`, `get_benchmarks`, `list_sector_peers`, `search_large_changes`, `get_quarterly_sentiment`, `compare_quarter`. | `agent_chat()`: Claude (`CLAUDE_MODEL`) if `ANTHROPIC_API_KEY` is set (Gemini on error), else Gemini (`GEMINI_AGENT_MODEL`). | Requires `GEMINI_API_KEY` or `ANTHROPIC_API_KEY`. All answers pass through `redact_names()`. |

---

## 9. Annual Report Pipeline

To run the full multi-year annual report analysis (supported for the 10 curated pilot companies in `config/filings_manifest.csv`, or any PDFs placed in `data/reports/<SYMBOL>/FY<yyyy>_annual_report.pdf`):

```bash
python scripts/run/run_download.py --pilot --annual
python scripts/run/run_ingestion.py RELIANCE TCS
python scripts/run/run_extraction.py RELIANCE TCS            # add --no-nlp / --no-qualitative for speed
python scripts/run/run_knowledge_base.py
python scripts/run/run_agents.py --all-triggers --skip-done
python reports/extract_segments.py
python reports/generate_pdf_report.py --company TCS
python reports/generate_report.py --open
```

---

## 10. Extending to Any Listed Indian Company

You can analyse **any NSE- or BSE-listed Indian company** without editing Python code:

1. **Add the company to [`config/companies_extra.csv`](config/companies_extra.csv)** using the columns of `config/nifty50.csv`:
   ```csv
   symbol,company_name,reporting_entity,sector,template,peer_group,kpi_pack,date_added,isin,notes
   ZYDUSLIFE,Zydus Lifesciences,Zydus Lifesciences Ltd,Healthcare,corporate,pharma,pharma,,INE010B01027,
   ```
   - `symbol`: NSE symbol (used for `<SYMBOL>.NS` on Yahoo Finance and folder names; `&` becomes `and` in filenames).
   - `template`: One of `corporate`, `bank`, `nbfc`, or `insurer`.
   - `peer_group`: Match an existing group (`banks`, `diversified_financials`, `insurance`, `it_services`, `pharma`, `fmcg`, `automobiles`, `metals_mining`, `energy`, `telecom`, `capital_goods`, `cement_materials`, `power_utilities`, `consumer_discretionary`, `hospitals`, `transport_logistics`) to inherit its `TOPIC_PACKS` and peer comparisons.
   - *(NIFTY 50 rows win if a symbol appears in both CSVs.)*
2. **Add source documents** via either:
   - **Drop folder:** `python scripts/run/run_company_sentiment.py ZYDUSLIFE --init`, place PDFs/TXTs in `inbox/ZYDUSLIFE/`, and run `python scripts/run/run_company_sentiment.py ZYDUSLIFE`.
   - **Manifest:** Add rows (`symbol,fy_end,quarter,doc_type,url,basis,sha256,status,notes`) to `config/filings_manifest.csv` and run `run_download.py --company ZYDUSLIFE`.
3. **(Optional) BSE-only or Custom Price CSVs:** Export an adjusted daily price CSV (`Date`, `Close` or `Adj Close`) to `data/prices/<SYMBOL>.csv` (and `data/prices/NIFTY50.csv` if offline).
4. **(Optional) NSE XBRL Results:** Place XBRL XMLs in `data/quarterly/xbrl/<SYMBOL>/FY<yyyy>Q<n>_results_xbrl_<basis>.xml` or list them in `config/filings_manifest.csv` with `doc_type=results_xbrl`.

---

## 11. Output Formats & Sample JSON

### Outputs Produced
- **Quarterly Records:** `data/quarterly/records/<SYMBOL>_<FYyyyyQn>.json`
- **Quarterly XBRL Financials:** `data/quarterly/financials/<SYMBOL>_<FYyyyyQn>.json`
- **SQLite Knowledge Base:** `data/knowledge/knowledge.db` (annual + quarterly tables)
- **PDF & HTML Reports:** `data/output/reports/<FYyyyyQn>/<SYMBOL>_sentiment_<FYyyyyQn>.pdf`, `<SYMBOL>_report_<FYyyyyQn>.pdf`, `latest/`, and `data/output/report.html`
- **Interactive Dashboard:** `streamlit run app/streamlit_app.py`

### Sample Company-Quarter Record (`data/quarterly/records/TCS_FY2027Q2.json`, abbreviated)

```json
{
  "company": "TCS",
  "period": "FY2027Q2",
  "fy_end": 2027,
  "quarter": 2,
  "label": "Q2 FY2026-27",
  "complete": true,
  "price": {
    "return_pct": 1.49,
    "max_drawdown_pct": -17.84,
    "volatility_pct": 31.6,
    "source": "Yahoo Finance (adjusted)"
  },
  "benchmarks": {
    "nifty_return_pct": -5.22,
    "sector_return_pct": 8.87,
    "sector_peers_used": ["HCLTECH", "INFY", "TECHM"],
    "excess_vs_nifty_pp": 6.71,
    "excess_vs_sector_pp": -7.38
  },
  "move": {
    "driver": "stock_down",
    "driver_text": "Underperformed: company-specific",
    "explanation": "The share price underperformed with a company-specific move of +1.5% compared to a +8.9% rise in sector peers and a -5.2% fall in the NIFTY 50 [E1].",
    "explanation_source": "gemini"
  },
  "quarterly": {
    "tone": {
      "net_tone": 0.67,
      "coverage": "full",
      "groups": { "call": 0.72, "release": 0.65, "results": 0.49 },
      "weights_used": { "call": 0.5, "release": 0.3, "results": 0.2 },
      "change_qoq": 0.06,
      "release_minus_call": -0.07,
      "answers_minus_remarks": -0.237,
      "uncertainty_per_1k": 4.46,
      "method": "FinBERT + phrase rules"
    },
    "topics": [
      {
        "topic": "deal wins",
        "score": 2,
        "reason": "Order book remained healthy with a TCV of $9.6 billion.",
        "source": "call"
      }
    ],
    "results": {
      "source": "xbrl",
      "comparable": {
        "top_line": { "label": "revenue", "yoy_pct": 11.2 },
        "core_profit": { "label": "profit before other income, exceptional items and tax", "yoy_pct": 5.9 }
      }
    },
    "flags": [],
    "peer_rank": { "rank": 1, "of": 10, "percentile": 100.0, "median_tone": 0.54, "group": "pilot" }
  }
}
```

---

## 12. Limitations & Disclaimer

- **Not Financial Advice:** All metrics, signals, tone scores, and LLM narratives are automated research aids over public disclosures.
- **FinBERT Domain Accuracy:** `ProsusAI/finbert` was trained on US financial news. On a 100-sentence Indian earnings-commentary reference set, FinBERT alone scored `73%`, rising to `77–79%` with the pipeline's phrase rules, direction pairs, and `<0.70` Gemini routing (`docs/QUARTERLY_DESIGN.md`).
- **LLM Hallucination & Clipping Risks:** Gemini topic scoring clips calls to `60,000` chars (`30k` head + `30k` tail) and can misread complex tables when XBRL is absent. Verify `"possible"` / `"insufficient_evidence"` classifications and non-XBRL figures against the filing.
- **Peer Rank Scope:** Quarterly `peer_rank` compares within `c.peer_group` once `>= 4` sector peers have data for that quarter; otherwise it ranks across all analysed companies (`group: "pilot"`).
- **Data Freshness & Scanned PDFs:** Under SEBI LODR Reg 33, quarterly results are due within 45 days of quarter-end (60 days for Q4). Scanned image-only PDFs without an embedded text layer require external OCR before ingestion.

---

## 13. Troubleshooting FAQ

- **`GEMINI_API_KEY is not set` or HTTP 404 model error:** Add a valid key to `.env`, override `GEMINI_FAST_MODEL` / `GEMINI_AGENT_MODEL` to a model your key supports, or pass `--no-llm` / set `FINSENT_USE_LLM=0`.
- **`FinBERT unavailable`:** First run downloads `ProsusAI/finbert` (~440 MB) from Hugging Face. Ensure internet access once, or pass `--fast` for instant offline word-list scoring.
- **`yfinance` fails or returns no data:** Drop an adjusted price CSV from NSE/BSE into `data/prices/<SYMBOL>.csv` (and `NIFTY50.csv`), or pass `--no-fetch` / `--no-prices`.
- **Scanned PDF warning (`almost no text`):** Run OCR (e.g., `ocrmypdf`) on the PDF before placing it in `inbox/<SYMBOL>/`.

---

## 14. Contributing & License

Contributions are welcome—see [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

Released under the [Apache License 2.0](LICENSE) (code only; corporate filings, exchange XBRLs, and index data belong to their respective publishers).
