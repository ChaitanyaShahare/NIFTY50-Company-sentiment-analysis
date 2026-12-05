# NIFTY 50 Annual Report Analysis

An end-to-end pipeline that reads Indian annual reports and Business Responsibility and Sustainability Reports (BRSRs). It covers the 50 constituents of the NIFTY 50 index and:

- extracts Ind AS financial statements in ₹ crore;
- detects governance and regulatory signals such as SEBI actions, promoter pledges, related-party transactions, contingent liabilities, tax disputes, IBC/NCLT cases, rating actions, auditor remarks, and Board/KMP changes (reported by role only);
- flags "trigger years" with deterministic rules;
- uses an agent workflow to explain each trigger year with evidence quoted from the filing.

The results are stored in SQLite. You can explore them through PDF and HTML reports, a Streamlit dashboard, or a natural-language query agent.

> Analysis of public filings only. Not investment advice.

---

## Contents
- [What it does](#what-it-does)
- [Supported companies](#supported-companies)
- [Data sources](#data-sources)
- [Setup](#setup)
- [Running the pipeline](#running-the-pipeline)
- [Quarterly update](#quarterly-update)
- [Quarterly sentiment for one company](#quarterly-sentiment-for-one-company)
- [Outputs](#outputs)
- [Conventions: units, periods, basis](#conventions-units-periods-basis)
- [Project layout](#project-layout)
- [Tests](#tests)
- [Limitations](#limitations)
- [Licence](#licence)

## What it does

```
filings_manifest.csv ──► download ──► data/reports/<SYMBOL>/FY<yyyy>_annual_report.pdf   (or drop PDFs in by hand)
                                          │
  1 ingestion       PDF → cleaned text → sections (Board's Report, MD&A, Corporate Governance, BRSR,
                    Auditor's Report, consolidated / standalone statements and notes, kept apart)
  2 extraction      Ind AS line items by statement template (corporate / bank / NBFC / insurer),
                    unit detection (₹ crore / lakh / million) → ₹ crore, sector KPIs, India signals,
                    optional Gemini gap-fill and summaries, FinBERT tone
  3 knowledge base  SQLite + YoY trends + trigger rules + charts
  4 agents          LangGraph: evidence retrieval → contradictions → risks → explanations
                    (Claude or Gemini), with sector peers, NIFTY 50 return and RBI repo-rate context
  5 outputs         PDF / HTML reports · Streamlit dashboard · query agent
```

**Trigger rules.** A fiscal year is a trigger year when any of these holds:
- Revenue from operations or PAT moves more than ±20% YoY.
- Borrowings rise more than 30% (corporates only).
- Operating cash flow falls more than 20% (corporates only).
- Net margin moves 5 percentage points or more.
- Exceptional items exceed 10% of PBT.
- Contingent liabilities rise more than 25% YoY, or exceed 10% of net worth.
- Promoter pledge rises 5 percentage points or more.
- A credit rating is downgraded or put on negative outlook.
- The audit opinion is modified, or the auditor resigns.
- For banks and NBFCs only: GNPA rises 1 percentage point or more, or CRAR falls below the floor (11.5% for banks, 15% for NBFCs).

## Supported companies

The constituents as of the September 2026 index review are configured in [`config/nifty50.csv`](config/nifty50.csv). That file records each company's symbol, ISIN, reporting entity, NSE industry, statement template, peer group and KPI pack.

The list was checked against the official NSE Indices file on 2 December 2026, and all 50 symbols and ISINs matched. Index membership changes at each semi-annual review, so re-run `python scripts/run/verify_universe.py` after a review.

| Symbol | Company | Reporting entity | Sector | Template |
|---|---|---|---|---|
| BAJAJ-AUTO | Bajaj Auto | Bajaj Auto Ltd | Automobile and Auto Components | corporate |
| EICHERMOT | Eicher Motors | Eicher Motors Ltd | Automobile and Auto Components | corporate |
| M&M | Mahindra & Mahindra | Mahindra & Mahindra Ltd | Automobile and Auto Components | corporate |
| MARUTI | Maruti Suzuki | Maruti Suzuki India Ltd | Automobile and Auto Components | corporate |
| TMPV | Tata Motors Passenger Vehicles | Tata Motors Passenger Vehicles Ltd | Automobile and Auto Components | corporate |
| BEL | Bharat Electronics | Bharat Electronics Ltd | Capital Goods | corporate |
| LT | Larsen & Toubro | Larsen & Toubro Ltd | Construction | corporate |
| GRASIM | Grasim Industries | Grasim Industries Ltd | Construction Materials | corporate |
| ULTRACEMCO | UltraTech Cement | UltraTech Cement Ltd | Construction Materials | corporate |
| ASIANPAINT | Asian Paints | Asian Paints Ltd | Consumer Durables | corporate |
| TITAN | Titan Company | Titan Company Ltd | Consumer Durables | corporate |
| ETERNAL | Eternal | Eternal Ltd | Consumer Services | corporate |
| TRENT | Trent | Trent Ltd | Consumer Services | corporate |
| HINDUNILVR | Hindustan Unilever | Hindustan Unilever Ltd | Fast Moving Consumer Goods | corporate |
| ITC | ITC | ITC Ltd | Fast Moving Consumer Goods | corporate |
| NESTLEIND | Nestle India | Nestle India Ltd | Fast Moving Consumer Goods | corporate |
| TATACONSUM | Tata Consumer Products | Tata Consumer Products Ltd | Fast Moving Consumer Goods | corporate |
| AXISBANK | Axis Bank | Axis Bank Ltd | Financial Services | bank |
| BAJAJFINSV | Bajaj Finserv | Bajaj Finserv Ltd | Financial Services | nbfc |
| BAJFINANCE | Bajaj Finance | Bajaj Finance Ltd | Financial Services | nbfc |
| BSE | BSE | BSE Ltd | Financial Services | corporate |
| HDFCBANK | HDFC Bank | HDFC Bank Ltd | Financial Services | bank |
| HDFCLIFE | HDFC Life | HDFC Life Insurance Company Ltd | Financial Services | insurer |
| ICICIBANK | ICICI Bank | ICICI Bank Ltd | Financial Services | bank |
| JIOFIN | Jio Financial Services | Jio Financial Services Ltd | Financial Services | nbfc |
| KOTAKBANK | Kotak Mahindra Bank | Kotak Mahindra Bank Ltd | Financial Services | bank |
| SBILIFE | SBI Life Insurance | SBI Life Insurance Company Ltd | Financial Services | insurer |
| SBIN | State Bank of India | State Bank of India | Financial Services | bank |
| SHRIRAMFIN | Shriram Finance | Shriram Finance Ltd | Financial Services | nbfc |
| APOLLOHOSP | Apollo Hospitals | Apollo Hospitals Enterprise Ltd | Healthcare | corporate |
| CIPLA | Cipla | Cipla Ltd | Healthcare | corporate |
| DRREDDY | Dr. Reddy's Laboratories | Dr. Reddy's Laboratories Ltd | Healthcare | corporate |
| MAXHEALTH | Max Healthcare | Max Healthcare Institute Ltd | Healthcare | corporate |
| SUNPHARMA | Sun Pharma | Sun Pharmaceutical Industries Ltd | Healthcare | corporate |
| HCLTECH | HCLTech | HCL Technologies Ltd | Information Technology | corporate |
| INFY | Infosys | Infosys Ltd | Information Technology | corporate |
| TCS | Tata Consultancy Services | Tata Consultancy Services Ltd | Information Technology | corporate |
| TECHM | Tech Mahindra | Tech Mahindra Ltd | Information Technology | corporate |
| ADANIENT | Adani Enterprises | Adani Enterprises Ltd | Metals & Mining | corporate |
| HINDALCO | Hindalco Industries | Hindalco Industries Ltd | Metals & Mining | corporate |
| JSWSTEEL | JSW Steel | JSW Steel Ltd | Metals & Mining | corporate |
| TATASTEEL | Tata Steel | Tata Steel Ltd | Metals & Mining | corporate |
| COALINDIA | Coal India | Coal India Ltd | Oil Gas & Consumable Fuels | corporate |
| ONGC | Oil and Natural Gas Corporation | Oil and Natural Gas Corporation Ltd | Oil Gas & Consumable Fuels | corporate |
| RELIANCE | Reliance Industries | Reliance Industries Ltd | Oil Gas & Consumable Fuels | corporate |
| NTPC | NTPC | NTPC Ltd | Power | corporate |
| POWERGRID | Power Grid | Power Grid Corporation of India Ltd | Power | corporate |
| ADANIPORTS | Adani Ports & SEZ | Adani Ports and Special Economic Zone Ltd | Services | corporate |
| INDIGO | IndiGo | InterGlobe Aviation Ltd | Services | corporate |
| BHARTIARTL | Bharti Airtel | Bharti Airtel Ltd | Telecommunication | corporate |

**Pilot set.** The filings manifest has direct PDF links for 10 pilot companies across FY2022-23 to FY2025-26: RELIANCE, TCS, HDFCBANK, BAJFINANCE, SBILIFE, ITC, LT, SUNPHARMA, BHARTIARTL and TATASTEEL. Together they cover all four statement templates. The other 40 companies have a placeholder row; add a URL there or drop the PDF into `data/reports/<SYMBOL>/`.

**Comparability notes** (also in the `notes` column):
- HDFCBANK: merged with HDFC Ltd in July 2023.
- JIOFIN: listed in 2023, so its history starts in FY2023-24.
- TMPV: Tata Motors demerger in 2025.
- ETERNAL: formerly Zomato.
- ITC: hotels business demerged in January 2025.
- NESTLEIND: changed its fiscal year.
- BAJAJFINSV and GRASIM: holding structures.

## Data sources

See [`docs/DATA_SOURCES.md`](docs/DATA_SOURCES.md) for every source, its URL and its verification status. In short:
- **Filings:** company investor-relations pages, NSE/BSE corporate filings, and BRSRs. URLs live in [`config/filings_manifest.csv`](config/filings_manifest.csv). Nothing is scraped; only listed URLs are downloaded.
- **Benchmarks:** RBI press releases (repo rate) and NIFTY 50 fiscal-year closes, in [`config/benchmarks/`](config/benchmarks/). Each row cites its source.
- **Rules:** Ind AS and Schedule III (MCA), the SEBI LODR and BRSR circulars, and SEBI SAST Reg 31 (pledges).

## Setup

Requirements: Python 3.11 or later (tested on 3.12), and about 3 GB of disk for the NLP models (optional).

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m spacy download en_core_web_sm      # optional: entities + stronger name redaction
```

Create a `.env` file in the repository root. Every key is optional; without keys the LLM steps are skipped or use their rule-based fallbacks.

```ini
GEMINI_API_KEY=...          # gap-fill, qualitative summaries, query agent
ANTHROPIC_API_KEY=...       # agent workflow (preferred when set; falls back to Gemini)
# CLAUDE_MODEL=claude-opus-5-5
# GEMINI_AGENT_MODEL=gemini-3.5-flash-lite   # default; Gemini retires model IDs, so override here
# GEMINI_FAST_MODEL=gemini-3.5-flash-lite
# FINSENT_USE_LLM=0                # never call Gemini, even if GEMINI_API_KEY is set
# FINSENT_DATA_DIR=/path/to/data   # default: ./data
```

`GEMINI_API_KEY` is also read from the system environment. When it is set, report excerpts are sent to Gemini; set `FINSENT_USE_LLM=0` to keep everything local. If Gemini rejects the model ID or key, the pipeline stops calling it for the rest of the run and prints why. All model calls go through `src/common/llm.py` (retries on rate limits, the on/off switch, and a response cache in `data/financial/cache/llm/`).

## Running the pipeline

```bash
# 0. Filings: list, then download (or place PDFs in data/reports/<SYMBOL>/FY<yyyy>_annual_report.pdf)
python scripts/run/run_download.py --list --pilot --sizes
python scripts/run/run_download.py --pilot

# 1-2. Ingestion and extraction
python scripts/run/run_ingestion.py RELIANCE TCS
python scripts/run/run_extraction.py RELIANCE TCS            # --no-nlp / --no-qualitative to go faster

# 3. Knowledge base, trends, charts
python scripts/run/run_knowledge_base.py

# 4. Agent explanations for trigger years
python scripts/run/run_agents.py --list-triggers
python scripts/run/run_agents.py --all-triggers --skip-done

# 5. Outputs
python reports/extract_segments.py                           # Ind AS 108 segment revenue
python reports/generate_pdf_report.py --company TCS
python reports/generate_report.py --open                     # HTML overview of all companies
streamlit run app/streamlit_app.py
python scripts/run/run_query.py "Compare GNPA across the NIFTY 50 banks in FY2024-25"
python scripts/run/run_query.py "Which companies turned more cautious on margins in Q2 FY27?"
```

Checks:
```bash
python scripts/run/verify_universe.py      # constituents vs the official NSE list
python scripts/dev/audit_data.py           # missing core fields, unit anomalies, range checks
pytest -q
```

## Quarterly update

Run one command each quarter, after results season (results are due 45 days after a quarter ends, 60 days after Q4):

```bash
python scripts/run/run_download.py --quarterly            # fetch the quarter's documents listed in the manifest
python scripts/run/run_download.py --xbrl                 # fetch the NSE XBRL results files listed in the manifest
python scripts/run/run_quarterly.py                       # latest fiscal quarter that has ended
python scripts/run/run_quarterly.py --status              # price / documents / sentiment per quarter; changes nothing
python scripts/run/run_quarterly.py --refresh-latest      # rebuild the latest quarter once its results are out
python scripts/run/run_quarterly.py --quarter FY2027Q2 --company TCS --company ITC
python scripts/run/run_quarterly.py --no-sentiment        # share prices only
python scripts/run/run_quarterly.py --fast                # word-list tone instead of FinBERT
```

**Sentiment.** The run scores the documents filed under `data/reports/<SYMBOL>/` (transcript, press release, presentation, results) for every quarter in the window whose analysis is missing, or older than its files. So running it twice adds nothing, and a newly downloaded quarter, or an extra document, is picked up on the next run. Quarters are scored oldest first, so each one's change vs the previous quarter is right. A sentiment PDF is written for each company-quarter analysed (see the next section for what it holds).

**Signals.** After scoring, the run recomputes rule-based flags for every quarter in the window from what is stored (no model calls), each with the quotes and figures behind it: a sharp change in tone, a press release much brighter than the call, answers much cooler than the prepared remarks, more uncertainty language than the company's usual, tone out of line with comparable profit growth, a topic turning negative, and the lowest tone among the companies analysed. Growth here is "comparable": net interest income and core operating profit for banks, net premium for insurers, profit before other income and exceptional items for the rest, and growth beyond ±100% is treated as a base effect. Flags appear in the sentiment PDF, in the share-price evidence, in the `quarterly_flags` table and among the annual agent's triggers. Before FinBERT, questions, call admin and disclaimers are set to neutral. Five phrase rules (`config/sentiment_overrides.csv`) handle phrases FinBERT reads the wrong way round in Indian results commentary, such as "cost of funds came down" or "margins moderated". Measure-and-direction pairs (`config/direction_terms.csv`) apply the same idea more generally: costs or NPA going down is positive, and revenue or margins going down is negative. With Gemini on, sentences FinBERT is less than 70% sure of go to Gemini in batched, cached calls. `python scripts/dev/finbert_check.py` draws and scores labelled samples to measure accuracy, and builds a 100-sentence reference set for review.

**Share price.** The run keeps every company-quarter already in `data/quarterly/records/` and builds only the missing ones in the 8-quarter window, plus any quarter whose sentiment, figures or signals just changed (they are part of the evidence). For each quarter it records:
- the share-price return against NIFTY 50 and against the company's NIFTY 50 sector peers;
- the largest drawdown, volatility and the three biggest daily moves, each labelled market-wide, sector-wide or stock-specific;
- the main driver: market, sector, company-specific or little change;
- a short explanation of the move, citing only the listed evidence. The evidence is price data, annual results and signals, and quarterly results when they are processed. Gemini writes the explanation when a key is set; otherwise a rule-based text is used.

It then loads all quarters into the knowledge base and writes a new report per company. Each report has a "Share price" section and a "Quarterly tone" section covering the last 8 quarters. The "Quarterly tone" section shows tone against comparable growth in a chart and a table, lists the signals with their quotes, and gives the latest quarter's topic scores. The dashboard's "Quarterly tone" view shows a company × quarter heat-map of tone with signal counts, the quarter's comparison table, and a drill-down into each company's topics and signals. The query agent's `get_quarterly_sentiment` and `compare_quarter` tools answer questions such as "Which banks turned more cautious on asset quality in Q2 FY27?". Reports go to `data/output/reports/<FY yyyy Q n>/`, and copies to `data/output/reports/latest/`. Reports from earlier quarters are kept.

**Prices.** If you have your own exports in `data/prices/<SYMBOL>.csv` (or `NIFTY50.csv` for the index), they are used first. These can be NSE, BSE or Yahoo layouts with a date column and a close column, adjusted for splits and bonus issues. Without your own export, prices come from Yahoo Finance (`<SYMBOL>.NS`, `^NSEI`) via `yfinance` and are cached in `data/prices/yahoo/`.

## Quarterly sentiment for one company

Drop one company's documents for the quarter into a folder, then run one command to get its sentiment report:

```bash
python scripts/run/run_company_sentiment.py TCS --init     # creates inbox/TCS/ with three subfolders
# put the files in inbox/TCS/1_earnings_call/, 2_press_release_and_presentation/, 3_quarterly_results/
python scripts/run/run_company_sentiment.py TCS --check    # what was found, and which quarter it covers
python scripts/run/run_company_sentiment.py TCS            # analyse and write the PDF
```

The run:
1. reads the quarter from the documents (or takes it from `--quarter FY2027Q2`);
2. files the documents as `data/reports/TCS/FY2027Q2_<type>.pdf`;
3. scores them:
   - FinBERT tone on every sentence, with the transcript split into opening remarks, management's answers and analysts' questions;
   - hedging-word rate;
   - with Gemini: topic scores with supporting quotes, a summary, and revenue/PBT/PAT against the same quarter last year and the previous quarter;
4. adds the result to the company's quarterly history;
5. updates the quarter's share-price move, which then cites the results and tone as evidence;
6. writes `data/output/reports/FY2027Q2/TCS_sentiment_FY2027Q2.pdf`.

Afterwards the dropped files move to `inbox/TCS/_processed/FY2027Q2/`. Each later quarter adds to the tone history shown in the report. See [inbox/README.md](inbox/README.md) for the details.

**Combined tone** is a weighted mean: call 50%, press release and presentation 30%, results text 20%. A missing source's weight is shared among the others, and the quarter is marked as partial coverage. Options: `--fast` (word-list tone, no FinBERT), `--no-llm`, `--no-prices`, `--reanalyse`, `--keep-inbox`.

## Outputs

| Path | Content |
|---|---|
| `data/extracted/` | cleaned text, section JSON, manifests |
| `data/financial/records/<SYMBOL>_<fy>.json` | one record per company-year (₹ crore, consolidated, with standalone values alongside) |
| `data/knowledge/knowledge.db` | SQLite tables: `companies`, `financials`, `standalone`, `india_signals`, `events`, `operational_kpis`, `nlp_data`, `trend_flags`; quarterly: `quarterly_price_moves`, `quarterly_sentiment`, `topic_sentiment`, `quarterly_financials`, `quarterly_flags`, `quarterly_tone` (one summary row per company-quarter) |
| `data/knowledge/charts/` | Plotly HTML charts per sector peer group |
| `data/output/agent_runs/<SYMBOL>_<fy>.json` | trigger explanations, risks, contradictions |
| `data/output/reports/<SYMBOL>_annual_report_analysis.pdf` | company report |
| `data/output/reports/<FY yyyy Q n>/`, `.../latest/` | quarterly-run reports (with the share-price section) |
| `data/quarterly/records/<SYMBOL>_<FYyyyyQn>.json`, `data/quarterly/runs.csv` | quarterly history (append-only) and run log; loaded into `quarterly_price_moves` |
| `data/prices/` | your price exports; `yahoo/` cache |
| `inbox/<SYMBOL>/` | drop folder for a company's quarterly documents (git-ignored) |
| `data/output/reports/<FY yyyy Q n>/<SYMBOL>_sentiment_<period>.pdf` | quarterly sentiment report; tables `quarterly_sentiment`, `topic_sentiment` |
| `data/output/report.html` | all-company HTML report |

## Conventions: units, periods, basis

- **Money.** Every stored amount is in **₹ crore** (1 crore = 10 million; 1 lakh crore = 1 trillion). Values reported in lakh, million or thousand are converted, and `reported_unit` records the original unit. Display uses Indian grouping (₹1,23,456 cr) and switches to "lakh cr" from ₹1,00,000 cr. Per-share values are in rupees. KPIs that companies report in USD (refining margin in $/bbl, IT deal TCV) keep their own unit label.
- **Fiscal year.** April to March, identified by the **end** year: `2025` = FY2024-25 (1 Apr 2024 – 31 Mar 2025).
- **Basis.** Consolidated statements are primary. Standalone figures are stored separately and labelled as standalone. A company without subsidiaries is reported on a standalone basis, and its records say so.
- **Templates.** There are four statement templates:
  - *corporate:* Schedule III Division II
  - *nbfc:* Division III
  - *bank:* Banking Regulation Act Third Schedule
  - *insurer:* IRDAI formats

  Each template has its own line items, KPIs and trigger rules.
- **People.** No individual is named. Board and KMP changes are reported by role (e.g. "Chief Financial Officer: resignation"), and evidence text and agent answers pass through name redaction.

## Project layout

```
config/            nifty50.csv, filings_manifest.csv, benchmarks/ (repo rate, NIFTY 50 closes)
src/config.py      paths, universe, benchmarks, model IDs
src/common/        units (₹ crore/lakh), fiscal (FY parsing), redact (names → role)
src/ingestion/     fetcher, PDF parsing, section detection, table enrichment
src/extraction/    schema, Ind AS extractor, tables, LLM gap-fill, KPIs, India signals, NLP
src/knowledge/     SQLite builder
src/analysis/      trend and trigger rules
src/agents/        LangGraph workflow, query agent
src/visualization/ charts
src/market/        share prices (Yahoo / CSV), quarter stats, move drivers and explanations
src/quarterly/     quarterly record store, incremental runner, drop-folder intake, sentiment scoring
reports/           PDF / HTML report generators, segment parser
app/               Streamlit dashboard
scripts/run/       stage runners;  scripts/dev/audit_data.py
tests/             pytest suite with synthetic statement fixtures
docs/              ARCHITECTURE.md, DATA_SOURCES.md
```

## Tests

`pytest -q` runs offline: no API keys, no network, no spaCy model. It covers:
- unit conversion and Indian number formatting;
- fiscal-year parsing;
- universe integrity;
- Ind AS extraction for corporate, bank and insurer statements, including lakh-to-crore conversion and the consolidated/standalone split;
- Indian section headings;
- India signals and name redaction;
- query tools against a temporary database;
- report formatting (no `$`);
- the drop-folder intake, transcript parser, quarterly sentiment scoring and sentiment PDF;
- quarterly share-price stats, driver rules, the record store and the incremental runner (with synthetic prices);
- a repository check for personal references.

## Limitations

- **PDF layouts vary.** The pilot (10 companies, FY2022-23 to FY2025-26) extracts revenue and PAT for every corporate, bank and NBFC report, checked against the statement pages. Still missing in places: insurer net premium, total equity on some two-page spreads, and fields a company does not print (for example Reliance shows no single "Profit before tax" line in recent years). Statements printed as images are not read. `scripts/dev/audit_data.py` lists the gaps, and Gemini gap-fill helps when a key is set.
- **Pilot first.** Direct PDF links have been curated only for the 10 pilot companies. The other 40 need URLs added or PDFs placed by hand.
- **Constituents change.** The list matches the official file as of 2 December 2026. Re-run `verify_universe.py` after each index review and update the CSV and manifest when it changes.
- **Benchmarks.** NIFTY 50 closes come from news reports, and total-return values are blank. Repo-rate changes link to RBI press releases.
- **Signals are rule-based.** They are high-recall and need review. Rating actions and pledges are read from the annual report only, not from rating-agency or exchange feeds.
- **Name redaction is best-effort.** It uses honorific, DIN and context rules, plus spaCy when installed.
- **Quarterly sentiment.** FinBERT was trained on English financial news, so it scores sentences, not intent. On 400 pilot sentences labelled by Gemini it agrees 65% of the time. With the rules and direction pairs it agrees 73%, and with Gemini for its low-confidence sentences 78%; that last figure is partly circular. On a fresh, human-reviewed 100-sentence reference set it scores 77–79% (FinBERT alone: 73%). Most of the remaining differences are positive vs neutral. A whole document can read close to neutral, which is why the remarks/answers split and the change from last quarter matter more than the level. Transcripts with an unusual layout are scored as a single text. Key figures come from the XBRL results filed with NSE where the file is on record (130 files for the pilot, December 2023 to September 2026, except SBI Life before June 2024); otherwise Gemini reads them from the documents, and those should be checked against the filing. Scanned (image-only) PDFs are not read.
- **Quarterly signals.** Thresholds were set on the 10 pilot companies' 38 analysed quarters (each flag fires on about 10% of them), and the peer rank compares all companies analysed, not sector peers. With 2–4 quarters of history per company, a company's own baseline is thin. Flags are prompts to read the quotes, not conclusions.
- **Share-price reasons.** An explanation can only point to evidence the pipeline has: prices, annual results and signals, and quarterly results once they are processed. If that evidence does not explain a company-specific move, the explanation says so. News, broker actions and block deals are not read. This is not investment advice.
- **LLM output.** Explanations are generated from retrieved passages, and each carries a quote and a confidence classification. Treat "possible" and "insufficient evidence" as unverified.

## Licence

No licence file is included yet. Until one is added, all rights are reserved by the project maintainers. Filings and index data belong to their respective publishers.
