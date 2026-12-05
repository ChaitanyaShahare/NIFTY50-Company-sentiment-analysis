# Architecture

How the NIFTY 50 annual-report pipeline turns a filing PDF into structured data, trigger years and evidence-backed explanations. For setup and commands, see the [README](../README.md).

## 1. Stages and artefacts

| # | Stage | Entry point | Reads | Writes |
|---|---|---|---|---|
| 0 | Download | `scripts/run/run_download.py` | `config/filings_manifest.csv` | `data/reports/<SYM>/FY<yyyy>_<doc>.pdf` |
| 1 | Ingestion | `scripts/run/run_ingestion.py` | PDFs | `data/extracted/{text,sections,csv}/` |
| 2 | Extraction | `scripts/run/run_extraction.py` | section JSON | `data/financial/records/<SYM>_<fy>.json`, CSVs |
| 3 | Knowledge base | `scripts/run/run_knowledge_base.py` | records | `data/knowledge/knowledge.db`, charts |
| 4 | Agents | `scripts/run/run_agents.py` | DB + section text | `data/output/agent_runs/<SYM>_<fy>.json` |
| 5 | Outputs | `reports/*.py`, `app/streamlit_app.py`, `scripts/run/run_query.py` | DB + agent runs | PDF / HTML / dashboard / answers |

Each stage reads only what the previous stage wrote, so you can re-run any stage on its own. All paths come from `src/config.py`. The data root defaults to `./data`; set `FINSENT_DATA_DIR` to put it elsewhere.

## 2. Ingestion (`src/ingestion/`)

- **`pdf_parser.py`** extracts page text with pdfplumber, falling back to PyMuPDF for CID-encoded fonts. **`text_cleaner.py`** removes running headers, footers and page numbers.
- **`section_detector.py`** classifies headings into these sections:
  - `directors_report` (Board's Report)
  - `mda`
  - `corporate_governance`
  - `brsr`
  - `auditor_report` (including the CARO annexure)
  - `business_overview`, `risk_factors`, `strategy`
  - four statement sections: `financial_statements` and `notes_to_financial_statements` (consolidated), and `standalone_financial_statements` and `standalone_notes`.

  The detector tracks the **basis** declared by headings such as "Consolidated Balance Sheet" and "Notes to the Standalone Financial Statements". Consolidated and standalone statements therefore never merge.
- **`llm_section_detector.py`** asks Gemini to label candidate headings when fewer than two sections are found by rules.
- **`table_enricher.py`** adds pdfplumber tables from statement pages to the section JSON.
- **`pipeline.py`** reads the fiscal year from the filename (`FY2025_…`, `2024-25`, `FY25`). It merges a companion `FY<yyyy>_brsr.pdf` when one is present.

## 3. Extraction (`src/extraction/`)

| Module | Role |
|---|---|
| `schema.py` | `CompanyYearRecord`: ₹ crore fields, template, basis, `reported_unit`, standalone values, KPIs, India signals; derived ratios and arithmetic validation |
| `statement_locator.py` | Scores every page to find the primary balance sheet, P&L (or insurer revenue account) and cash flow statement for each basis, so line items are read from the statements rather than from highlights, ten-year summaries or subsidiaries' annexures. Handles two-page spreads, continuation pages and split headings |
| `financial_extractor.py` | Regex label maps per **statement template**, tried in priority order ("Profit for the year" before "Profit after tax"), with column choice from header years and plausibility checks that drop impossible values |
| `table_extractor.py` | The same labels applied to pdfplumber tables |
| `llm_extractor.py` | Gemini gap-fill for missing core fields, Ind AS / INR aware, cached |
| `kpi_extractor.py` | Sector KPI packs (listed below) |
| `india_signals.py` | Governance and regulatory signal detectors (section 4) |
| `qualitative_extractor.py` | Gemini summaries of the MD&A and Board's Report, events, risk themes, with names redacted |
| `nlp_extractor.py` | spaCy entities, FinBERT tone, Sentence-BERT evidence retrieval (all lazy and optional) |
| `pipeline.py` | Orchestrates the steps above for each report |

The **statement templates** and the formats they follow:
- **corporate:** Schedule III Division II, e.g. revenue from operations, other income, finance costs, depreciation and amortisation, exceptional items, PBT, tax, PAT and PAT attributable to owners, OCI, equity share capital, other equity, borrowings.
- **nbfc:** Division III, e.g. interest income, net gain on fair-value changes, impairment on financial instruments, loans.
- **bank:** Banking Regulation Act Third Schedule, e.g. interest earned and expended, operating expenses, provisions and contingencies, advances, deposits. NII and PPOP are derived.
- **insurer:** IRDAI formats, e.g. premiums earned (net), policyholders' and shareholders' accounts, profit after tax.

The **sector KPI packs** are:
- bank, NBFC, insurer
- IT, telecom, auto, FMCG
- cement, power, oil & gas, metals
- pharma, hospitals, consumer, capital goods
- transport, capital markets, diversified

**Number handling** (`src/common/units.py`, `src/common/fiscal.py`):
- **Units.** The declared unit is detected from headers such as "(₹ in crore)", "Rs. in lakhs", "(Amount in ₹ Crore)" and "INR million". Every amount is converted to ₹ crore, and the source unit is kept in `reported_unit`.
- **Number formats.** Indian digit grouping (1,23,456), bracketed negatives and dashes are parsed.
- **Year columns.** Column headers such as "31.03.2025", "2024-25" and "March 31, 2025" identify which column belongs to which fiscal year. A 4-digit amount is never discarded as a "year" unless it sits on a header row.
- **Periods.** `fiscal.Period(fy_end, quarter)` names a fiscal year (`FY2025`) or quarter (`FY2025Q3` = Oct–Dec 2024; Q1 = Apr–Jun). `parse_period` reads "Q3 FY25", "quarter ended 31.12.2024", "Dec-24 quarter" and rejects year-to-date columns ("Nine months ended …"). Every company-year table in the knowledge base has `period` and `period_type` columns. See [QUARTERLY_DESIGN.md](QUARTERLY_DESIGN.md) for the quarterly pipeline.

**Shared helpers** (`src/common/`):
- **`llm.py`**: the only place that calls Gemini or Claude. One client per provider, retries on 429/503 using the API's suggested delay, the `FINSENT_USE_LLM` switch and permanent-error breaker from `llm_guard.py`, an optional response cache (`data/financial/cache/llm/`), and `parse_json` for model replies.
- **`io.py`**: CSV append/write and JSON read/write used by both pipelines.

**Source files** (`src/ingestion/discovery.py`): annual documents are `FY<yyyy>_<doc_type>.pdf`, quarterly ones `FY<yyyy>Q<n>_<doc_type>.pdf` (`earnings_call`, `press_release`, `investor_presentation`, `quarterly_results`). Quarterly documents and annual companions are never picked up as annual reports. The manifest has `quarter` and `status` columns; `status=not_held` records that a document does not exist (for example, no earnings call that quarter).

## 4. India signals

| Signal | Detector cue | Captured |
|---|---|---|
| `sebi_action` | SEBI + order / show-cause / adjudication / penalty | amount, severity |
| `promoter_pledge` | pledged / encumbered + promoter | % of promoter holding |
| `related_party` | material RPT approvals, AOC-2, not at arm's length | amount |
| `contingent_liability` | "Contingent liabilities (not provided for)" note | total ₹ crore |
| `tax_dispute` | GST / DGGI / income-tax demand or dispute | amount |
| `insolvency_proceeding` | IBC, NCLT, CIRP | agency |
| `scheme_of_arrangement` | NCLT-sanctioned merger / demerger | – |
| `rating_action` | CRISIL / ICRA / CARE / India Ratings + upgrade / downgrade / outlook | direction, agency |
| `auditor_qualification` | qualified / adverse / disclaimer, emphasis of matter, CARO, auditor resignation | direction |
| `board_kmp_change` | appointment / resignation of a Board or KMP role with a date | **role and action only** |
| `exceptional_item`, `restatement` | exceptional items, impairments; Ind AS 8 restatements | amount |

Each signal stores its evidence sentence and page number. **Name redaction** (`src/common/redact.py`) runs on every evidence string and on every query-agent answer. It works in layers:
1. Honorific + name.
2. Name + DIN.
3. Context rules (a name before ", <role>" or a change verb, or after "appointment of").
4. spaCy PERSON entities, when the model is installed.

## 5. Knowledge base and triggers (`src/knowledge/`, `src/analysis/`)

`db_builder.py` creates these tables:
- `companies`: symbol, name, entity, sector, template, peer group, KPI pack
- `financials`: one row per company-year, consolidated, ₹ crore
- `standalone`
- `india_signals`
- `events`
- `operational_kpis`
- `nlp_data`

`trend_analyzer.py` adds `trend_flags`:
- YoY changes, computed only between consecutive fiscal years;
- INR CAGR;
- interest coverage (corporates only);
- the trigger rules listed in the README.

YoY moves beyond ±500% are marked `data_quality_suspect` and never count as triggers.

## 6. Agent workflow (`src/agents/graph_design.py`)

```
ingestion → processing → analysis → contradiction → risk → trigger → validation ─► insight → END
                                                               ▲            │
                                                               └── retry ◄──┘ (max 2)
```

What each node does:
- **ingestion** loads the DB record, India signals, section text, the NIFTY 50 FY return and the repo rate at the start and end of the FY.
- **analysis** builds the change list and retrieves evidence sentences with SBERT. It also benchmarks against **sector peers** from `config/nifty50.csv`, falling back to the whole NIFTY 50 when fewer than three peers have data.
- **contradiction** and **risk** cover financial, governance and regulatory risks. They fall back to rules when no LLM is available.
- **trigger** explains each change in ₹ crore and classifies it as *directly supported*, *possible* or *insufficient evidence*, with a quote. The prompt forbids naming individuals.

**LLM choice.** Claude (`CLAUDE_MODEL`, default `claude-sonnet-5-5`) is used when `ANTHROPIC_API_KEY` is set. Requests use server-side refusal fallbacks and medium effort, and fall back to Gemini on error. Otherwise Gemini is used.

## 7. Outputs

- **`reports/generate_pdf_report.py`** produces the per-company PDF. Its sections are:
  - overview and executive summary
  - template-aware financials, sector KPIs and segments
  - governance & regulatory signals
  - market and macro context (NIFTY 50, repo rate, peers)
  - trigger-year analysis and tone
  - appendices (consolidated, standalone, data quality), glossary and sources

  The ₹ sign is rendered with the DejaVu fonts that ship with matplotlib.
- **`reports/generate_report.py`** produces a single HTML report grouped by sector. **`reports/make_summary_pdf.py`** produces a contents guide.
- **`reports/extract_segments.py`** is a generic Ind AS 108 segment-revenue parser.
- **`app/streamlit_app.py`** has three pages: company analysis, sector peers and NIFTY 50 context, and the query agent.
- **`src/agents/query_agent.py`** is a ReAct loop over whitelisted SQL tools:
  - `get_financial_summary`, `get_trigger_analysis`, `list_trigger_years`
  - `compare_companies`, `get_company_timeline`, `get_key_events`
  - `get_india_signals`, `get_benchmarks`, `list_sector_peers`, `search_large_changes`

  It accepts symbols, company names and FY labels.

### Quarterly share-price section

`scripts/run/run_quarterly.py` calls `src/quarterly/runner.run_quarterly`:

1. **Target and window.** The target is the latest fiscal quarter that has ended; the window is the 8 quarters ending there.
1a. **Sentiment** (`src/quarterly/sentiment_step.py`; on in the CLI, off by default in the library):
   - One scan of `data/reports/` gives the filed documents per company-quarter.
   - A quarter is scored when it has no analysis, or when the analysed file names differ from the files now filed. `--refresh-sentiment` re-scores all.
   - Quarters are scored oldest first with `sentiment.analyse`, so each gets the previous quarter's tone. When an older quarter is scored after a newer one, the newer one's change vs previous quarter is updated.
   - **Key figures.** First, the XBRL files in `data/quarterly/xbrl/<SYMBOL>/` (`run_download.py --xbrl`) are parsed by `src/extraction/quarterly_results.py` into `data/quarterly/financials/<SYMBOL>_<period>.json` (`src/quarterly/financials.py`). This covers the window plus the 4 quarters before it, and a file is reparsed only when it changes. A quarter with XBRL takes revenue, PBT, PAT (and NII and asset quality for banks, premiums and solvency for insurers) from there, with growth computed from the stored quarters. Gemini's reading is kept in `results_gemini`, and a gap over 1% is listed in `gemini_check`. Without XBRL, Gemini's figures stay. New XBRL files update already-analysed quarters without re-scoring them.
   - **Phrase rules before FinBERT** (`sentiment.classify`, `config/sentiment_overrides.csv`): a sentence that matches a rule (and not its `unless` pattern of contrast or hedging words) takes the rule's label at confidence 0.9. Before the rules, non-opinion text (questions, call admin, disclaimers) is set to neutral. After them come measure-and-direction pairs (`config/direction_terms.csv`, `sentiment.direction_pair`). The rest go to FinBERT, and with Gemini on, those FinBERT scores below 0.70 go to Gemini in batched, cached calls (`sentiment.llm_labels`). Accuracy is measured with `src/quarterly/finbert_check.py` on labelled samples in `data/quarterly/labels/`.
   - **Comparable growth** (`financials.with_comparable`): the top line by template (net interest income for banks, net premium for insurers, net total income for NBFCs, revenue net of excise where Gemini read excise, revenue otherwise) and core profit (standalone operating profit less other income for banks; PBT for insurers; PBT less exceptional items and other income otherwise). Growth beyond ±100% or off a base at or below zero is "not meaningful" and not used.
   - **Signals** (`src/quarterly/flags.py`, run by the runner after the sentiment step): flags and peer rank recomputed for the window from the stored blocks, no model calls. Rules: tone change ≥ 0.20 on the document groups both quarters have; release-minus-call ≥ 0.30 above the window median; answers-minus-remarks ≥ 0.30 below it; uncertainty ≥ 1.5 per 1,000 words above the company's earlier average; tone at or above the median with core profit ≤ −10% YoY, or in the bottom quartile with ≥ +15%; a topic score falling by 2 or more into negative; lowest tenth of tone among ≥ 4 companies. Each flag stores its evidence (quotes with file and part, figures with the XBRL file). Stored as `flags` and `peer_rank` in the block.
   - Analysed quarters, and quarters whose figures or signals changed, are added to the share-price rebuild list, so their explanation cites the new tone, results and signals (evidence kind `signal`).
   - The CLI writes a sentiment PDF for each quarter analysed. `--status` shows price, number of documents and sentiment state per quarter.
2. **What is missing.** The run checks which company-quarters are already in `data/quarterly/records/`. Only missing quarters are built, plus those stored before they were complete. `--refresh-latest` rebuilds the target quarter and `--refresh` rebuilds the whole window.
3. **Prices** (`src/market/prices.py`). Your own CSV is used first, then the Yahoo cache, which is downloaded once per run for the companies, their sector peers and `^NSEI`. Return = last close of the quarter vs last close of the previous quarter. Each quarter also gets its high and low, maximum drawdown, annualised volatility and top-3 daily moves.
4. **Driver** (`src/market/moves.classify`):
   - Little change: |return| < 3% and within ±3 pp of NIFTY 50.
   - Market: within ±3 pp of NIFTY 50.
   - Sector: within ±3 pp of the sector-peer average.
   - Otherwise company-specific, measured against the sector peers (or NIFTY 50 when there are none).

   Daily moves are labelled:
   - market-wide: NIFTY ≥ 1% the same way;
   - sector-wide: peers ≥ 2% the same way;
   - stock-specific: ≥ 3% while NIFTY moved < 1%.
5. **Explanation.**
   - Evidence items (E1…) come from price statistics, the day labels, and annual results and signals for the FY. The annual results are attached to Q1, since they are announced in April–May. Quarterly results are added once they are processed.
   - Gemini writes 2–3 sentences citing only those ids; unknown ids are removed.
   - A rule-based text is the fallback.
6. **Storage.**
   - Records are append-only JSON. A record keeps `created_at` and any `quarterly` block added by later phases.
   - `quarterly_price_moves` in `knowledge.db` is reloaded from the records on every run and every knowledge-base build, so rebuilding the database never loses history. `quarterly_financials` (company, period, basis, field, value, unit, XBRL tag, file) is reloaded from `data/quarterly/financials/` the same way, and `quarterly_flags` (one row per flag, with its evidence and the peer rank) from the records. The annual agent (`graph_design.ingestion_node`) reads the fiscal year's quarterly flags as extra triggers. `quarterly_tone` holds one summary row per company-quarter (`src/quarterly/views.summary`: tone, gaps, rank, comparable growth, flags, share-price return), which the query agent's `get_quarterly_sentiment` / `compare_quarter` and the dashboard's "Quarterly tone" view read.
7. **Report.**
   - `pg_quarterly_tone` in `generate_pdf_report.py` adds 8 quarters of tone against comparable growth (from `views.history`, which also covers quarters with XBRL but no documents), the window's signals with a quote each, and the latest topics. The sentiment PDF's `pg_peers` ranks every company analysed for the quarter, the company highlighted.
   - `pg_share_price` in `generate_pdf_report.py` adds a KPI row, a rebased price chart with quarterly return bars, a table and per-quarter explanations with their evidence.
   - Reports are written to `data/output/reports/<period>/`, with copies in `.../latest/`.

### Quarterly sentiment for one company

`scripts/run/run_company_sentiment.py <SYMBOL>` works as follows:

1. **Intake** (`src/quarterly/intake.py`).
   - Files in `inbox/<SYMBOL>/` are classified by subfolder (or by file name).
   - The quarter is read from their text ("quarter ended 30.09.2026", "Q2 FY27"), by majority vote.
   - Files are copied to `data/reports/<SYMBOL>/<period>_<doc_type>.<ext>`. A second file of the same type becomes `<period>_part2_<doc_type>`.
   - Originals move to `_processed/<period>/`.
2. **Transcript** (`src/ingestion/transcript_parser.py`).
   - Turns are found from `Name:` lines.
   - The moderator's hand-over marks the start of Q&A.
   - Analysts are the people the moderator introduces; everyone else is management.
   - Names are discarded and only roles are kept. Moderator lines and safe-harbour text are dropped.
3. **Scoring** (`src/quarterly/sentiment.py`).
   - Every sentence gets a FinBERT score (a word-list fallback is labelled as such). Net tone is confidence-weighted, as (pos − neg)/(pos + neg).
   - Uncertainty is measured in words per 1,000.
   - Combined tone is weighted call 0.5 / release 0.3 / results 0.2. Missing groups are reweighted and coverage is marked partial.
   - Signals: change vs last quarter, release minus call, and answers minus remarks.
   - Gemini adds a topic pack per peer group (score −2…+2, reason, quote), a summary, and the key results figures; growth is computed in code.
4. **Storage.**
   - The analysis is the `quarterly` block of the company-quarter record, which the price runner keeps.
   - `load_into_db` fills `quarterly_sentiment` (one row per document × part, plus `combined`) and `topic_sentiment`.
5. **Price.** The run calls `run_quarterly(period, [symbol], refresh_latest=True)`, so the quarter's move is explained with the new results and tone evidence.
6. **Report.** `reports/generate_sentiment_pdf.py` produces:
   - a headline page: KPIs, summary, signals, tone by source and tone across quarters;
   - the earnings call by part, with quotes;
   - topics;
   - results and share price;
   - documents and method.

## 8. Design decisions

- **One unit everywhere.** Values are stored in ₹ crore, and conversion happens once, at extraction. Reports format through `units.format_inr`; no currency symbol is hard-coded.
- **The fiscal year is named by its end year.** `2025` = FY2024-25. Labels come from `fiscal.fy_label`.
- **Consolidated is primary; standalone is kept, never mixed.**
- **Configuration over code.** The universe, peers, KPI packs, filings and benchmarks are CSV files, so a new constituent needs a CSV row, not code.
- **Nothing is estimated silently.** A missing benchmark or metric shows as "n/a", and derived values record `method="derived"` in the source map.
