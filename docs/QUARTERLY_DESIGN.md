# Quarterly sentiment: design

Status: partly built. Phase 0 (validation on real filings) is complete, and Phase 1 (collecting the pilot quarters) is done except TCS Q3–Q4 FY26, as of 3 December 2026; see section 8 for what exists and what is next.

## 1. Goal

Measure management sentiment for each NIFTY 50 company **every quarter**, not
once a year, and set it against that quarter's results.

Questions it should answer:

- Did management's tone improve or worsen versus the last quarter and the same
  quarter last year?
- Which topics drove the change: demand, margins, guidance, asset quality, capex
  or regulation?
- Does tone diverge from the numbers? For example, upbeat commentary while
  profit falls.
- How does a company's tone compare with its sector peers in the same quarter?

The annual pipeline stays as it is. Quarterly data is a second period type
alongside the annual one.

## 2. Periods

Indian companies use an April–March fiscal year, so quarters are:

| Quarter | Months | Results due (LODR Reg 33) |
|---|---|---|
| Q1 | Apr–Jun | 14 Aug (45 days) |
| Q2 | Jul–Sep | 14 Nov |
| Q3 | Oct–Dec | 14 Feb |
| Q4 | Jan–Mar | 30 May (60 days, with the annual results) |

**Period key:** a string such as `FY2025Q3` (Oct–Dec 2024). The annual period
keeps the key `FY2025`.

Every table and record gets three columns:

- `period`: `FY2025Q3` or `FY2025`;
- `period_type`: `quarter` or `annual`;
- `fy_end`: `2025`, the existing integer, kept so annual queries still work.

Plus a `quarter` column holding 1–4, empty for annual rows.

New helpers in `src/common/fiscal.py`:

| Function | Example |
|---|---|
| `quarter_of(date)` | `date(2024,11,5)` → `(2025, 3)` |
| `quarter_dates(fy_end, q)` | `(2025,3)` → 1 Oct 2024 – 31 Dec 2024 |
| `period_key(fy_end, q=None)` | `(2025,3)` → `"FY2025Q3"` |
| `parse_period(text)` | handles "Q3 FY25", "Q3FY2025", "quarter ended 31 December 2024", "31.12.2024", "Dec-24 quarter" |
| `prev_quarter(p)` / `same_quarter_last_year(p)` | `FY2025Q1` → `FY2024Q4` / `FY2024Q1` |

## 3. Sources

Each quarter, listed companies publish three things, and the quarterly
pipeline uses all three:

1. **Earnings-call transcripts**;
2. **Results press releases and investor presentations**;
3. **Quarterly financial results**.

All three are scored for sentiment. The quarterly results also supply the
numbers that tone is compared against.

| Group | Document | What it gives | Where it comes from | Rule |
|---|---|---|---|---|
| 1 | **Earnings-call transcript** | Main sentiment source. Management remarks plus unscripted analyst Q&A. | Company IR page; also filed with NSE/BSE | LODR requires listed companies to put call transcripts on their website within 5 working days of the call (mandatory since the 2021 amendment; confirm the exact clause against the official text) |
| 2 | **Results press release** | Management's own framing of the quarter; short | Company IR page / exchange filing | Usually filed with the results |
| 2 | **Investor presentation** | Guidance, segment commentary, KPIs | Company IR page / exchange filing | Filed under Reg 30 when published |
| 3 | **Quarterly financial results** | The numbers; plus the text around them (notes on exceptional items, auditor's limited-review remarks, segment notes), which is also scored for tone | Exchange filing; **XBRL** version on NSE | LODR Reg 33 (deadlines above) |

Notes:

- **Not every company holds a call every quarter.** ITC, for example, has had
  quarters without a published transcript. The manifest records gaps
  explicitly (`status=not_held`), and those quarters fall back to the press
  release and presentation, marked as lower coverage.
- **Numbers:** prefer the XBRL results (structured, no PDF parsing). The
  existing statement locator is the fallback for PDF-only filings.
- **No bulk scraping of NSE/BSE.** As for annual reports, the manifest lists
  direct links, curated from company IR pages. Before any download, the file
  list with sources and sizes is shown for approval.
- Third-party transcript sites (aggregators, summaries) are not used as
  sources; only the company's or exchange's own copy.

## 4. File layout

```
data/reports/<SYMBOL>/FY2025Q3_earnings_call.pdf
data/reports/<SYMBOL>/FY2025Q3_press_release.pdf
data/reports/<SYMBOL>/FY2025Q3_investor_presentation.pdf
data/reports/<SYMBOL>/FY2025Q3_results.pdf          (or .xml for XBRL)
```

`config/filings_manifest.csv` gains a `quarter` column (blank for annual rows)
and a `status` column (`ok`, `not_held`, `not_found`). New `doc_type` values:
`earnings_call`, `press_release`, `investor_presentation`,
`quarterly_results`. `fetcher.py` builds file names from `period_key`, and
`fy_from_filename` becomes `period_from_filename`.

## 5. Processing

### 5.1 Transcript parsing (`src/ingestion/transcript_parser.py`, new)

Transcripts follow a common shape: cover page, participants list, moderator,
opening remarks, then Q&A. The parser produces:

```json
{
  "period": "FY2025Q3",
  "participants": {"management": ["[CEO]", "[CFO]"], "analysts": 14},
  "segments": [
    {"part": "remarks", "speaker_role": "management", "text": "..."},
    {"part": "qa", "speaker_role": "analyst", "text": "..."},
    {"part": "qa", "speaker_role": "management", "text": "..."}
  ]
}
```

- Speakers are detected from "Name:" turn markers. The participants list
  gives each name's side (company or analyst firm).
- **Names are replaced by roles** with the existing `redact.py`. Only roles are
  stored; no personal names reach the database or reports.
- The split between remarks and Q&A comes from the moderator's hand-over
  ("We will now begin the question-and-answer session").
- Safe-harbour boilerplate and the moderator's lines are dropped.

Press releases and presentations go through the existing PDF → text path; no
speaker split.

### 5.2 Quarterly numbers (`src/extraction/quarterly_results.py`, new)

- XBRL: map the Ind AS taxonomy tags to the existing field names (`revenue`,
  `net_income`, `profit_before_tax`, …), consolidated first.
- PDF fallback: reuse `statement_locator` and the label maps. Results tables
  have 3–4 columns (this quarter, previous quarter, same quarter last year,
  year to date); the column parser picks by header (`parse_period`).
- Banks also give GNPA %, NNPA % and capital adequacy every quarter; these feed
  the sector KPIs.

### 5.3 Sentiment (`src/extraction/quarterly_sentiment.py`, new)

Every document of the three source groups is scored. Three measures, each
stored separately per document so they can be compared:

1. **FinBERT tone, full text.** Every sentence is scored, in batches (no
   80-sentence cap). Transcripts are scored per part (remarks, management
   answers, analyst questions); press releases, presentations and the text of
   the results filing are scored whole:
   - `net_tone = (pos − neg) / (pos + neg)`, range −1 to +1;
   - confidence-weighted shares of positive / negative / neutral;
   - the three most positive and most negative sentences as evidence.
2. **Topic sentiment (Gemini).** One call per company-quarter, given the
   transcript, press release and presentation together, JSON output: for each
   topic (demand, pricing, margins, costs, guidance, capex, asset quality,
   liquidity, regulation), a score from −2 to +2, a one-line reason and a
   supporting quote. Sector packs choose the topics (banks: asset quality, NIM,
   credit growth; IT: deal wins, attrition, discretionary spend).
3. **Uncertainty and hedging.** Rate of words such as "challenging",
   "uncertain", "headwinds", "cautious", "monitoring", per 1,000 words, from an
   India-adapted word list (in the spirit of Loughran–McDonald).

**Combined quarterly tone.** One headline score per company-quarter: the
weighted mean of the per-group net tones. Default weights: transcript 0.5,
press release and presentation 0.3, results text 0.2. When a group is missing
(no call held, say), its weight is shared among the others and the quarter is
marked lower coverage. The per-group scores stay available, because a gap
between them is itself informative: an upbeat press release next to a cautious
call, for example.

Derived for each period:

- **Source gap:** press-release tone minus transcript tone;
- **Tone change** versus the previous quarter and the same quarter last year;
- **Q&A gap:** management's tone in Q&A minus its tone in the remarks. A big
  drop suggests the scripted message did not survive questioning;
- **Divergence flag:** tone up while revenue or PAT is down year on year, or
  the reverse, beyond set thresholds;
- **Peer rank:** tone percentile within the NIFTY 50 sector group that quarter.

The existing annual MD&A sentiment stays, using the same improved FinBERT
scoring, so annual and quarterly tone are on the same scale.

## 6. Storage

New tables in `knowledge.db`:

```sql
CREATE TABLE quarterly_financials (
    company TEXT, period TEXT, fy_end INTEGER, quarter INTEGER,
    basis TEXT, metric TEXT, value REAL, unit TEXT, source TEXT,
    UNIQUE(company, period, basis, metric)
);
CREATE TABLE quarterly_sentiment (
    company TEXT, period TEXT, fy_end INTEGER, quarter INTEGER,
    doc_type TEXT,                            -- earnings_call | press_release | investor_presentation
                                              -- | quarterly_results | combined (weighted headline score)
    part TEXT,                                -- remarks | qa_management | qa_analyst | all
    coverage TEXT,                            -- full | partial (a source group missing)
    net_tone REAL, pos REAL, neg REAL, neu REAL,
    uncertainty_per_1k REAL, n_sentences INTEGER,
    top_positive TEXT, top_negative TEXT,     -- JSON, names redacted
    UNIQUE(company, period, doc_type, part)
);
CREATE TABLE topic_sentiment (
    company TEXT, period TEXT, topic TEXT,
    score INTEGER, reason TEXT, evidence TEXT, page INTEGER,
    UNIQUE(company, period, topic)
);
CREATE TABLE quarterly_flags (
    company TEXT, period TEXT, flag TEXT, detail TEXT,
    UNIQUE(company, period, flag)
);
```

The annual tables get a `period` column too (`FY2025`), filled from `year`, so
queries can mix both. A `schema_version` table records the change.

## 7. Outputs

- **Dashboard:** tone heat-map (company × quarter, coloured by net tone);
  per-company line of tone vs revenue/PAT growth; topic breakdown for a chosen
  quarter with evidence quotes; peer ranking for the quarter.
- **PDF report:** a "Quarterly tone" page per company: last 8 quarters of tone
  and growth, the divergence flags, and the topic table for the latest quarter.
- **Query agent:** new tools `get_quarterly_sentiment(company, period)` and
  `compare_quarter(sector, period)`, e.g. "Which banks turned more cautious on
  asset quality in Q3 FY26?"
- **Agent triggers:** divergence flags and large tone drops become triggers for
  the existing analysis graph, alongside the annual YoY triggers.

## 8. Phases (revised 3 December 2026)

### 8.1 Already built

| Piece | Where | Covers |
|---|---|---|
| Shared LLM and file I/O helpers | `src/common/llm.py`, `src/common/io.py` | old Phase 0 |
| Period model | `fiscal.py` quarter helpers; `period` columns; manifest `quarter`/`status`; file names | old Phase 1 |
| 8-quarter share price with evidence-based reasons, and an incremental quarterly run | `src/market/`, `src/quarterly/runner.py`, `run_quarterly.py`, report section | not in the original plan |
| Drop-folder route for one company | `intake.py`, `transcript_parser.py`, `sentiment.py`, `run_company_sentiment.py`, `generate_sentiment_pdf.py`, tables `quarterly_sentiment` and `topic_sentiment` | most of old Phases 3–4, one company at a time |

The drop-folder route has only been tested on synthetic documents, so real transcripts are the first thing to check. Old Phases 2 to 6 are re-sequenced below. The aim is to prove the measures on real filings before collecting at scale.

### 8.2 Plan

| Phase | Goal | Work | Done when | Needs from you |
|---|---|---|---|---|
| **0. Validate on real filings** | Show that the built route works on real documents | Run `run_company_sentiment.py` on 3 companies for Q2 FY2026-27: **TCS** (IT, regular calls), **HDFCBANK** (bank topics and NPA figures), **ITC** (has skipped calls, so tests partial coverage). Check the speaker split, Q&A hand-over and analyst count by hand. Compare Gemini's key figures with the press release. Spot-read the topic scores against their quotes. Fix the parser for the layouts found and add synthetic fixtures that copy those layouts (no real names). Fill topic packs for the 6 peer groups that fall back to the base list. | 3 PDFs that read correctly. Figures match the press release. The parser finds Q&A in each transcript. | Approve downloading about 12 files (listed with source and size first), or drop them in `inbox/` yourself |
| **1. Collect the pilot quarters** | Documents for 10 pilot companies × 4 quarters (FY2026Q3–FY2027Q2) | Add quarterly rows to `filings_manifest.csv` from company IR pages: transcript, press release, presentation, results. Record `not_held` where there was no call. Run `run_download.py --quarterly --coverage`. | About 120–160 files listed, approved and downloaded. The coverage table shows every gap with a reason. | Approve the file list |
| **2. One command for all companies** | Every quarter, one run covers prices and sentiment for every company with documents on file | Add a sentiment step to `run_quarterly.py` that runs `sentiment.analyse` on filed documents for quarters without an analysis. Keep the drop folder for one-off use. `--status` shows price ✓ / documents ✓ / sentiment ✓ per quarter. Reports: the sentiment PDF plus the annual report's share-price section. | Running it twice adds nothing the second time. A newly downloaded quarter is analysed on the next run. Tested offline. | — |
| **3. Quarterly numbers from structured data** | Results figures that do not depend on Gemini | Parse NSE XBRL results (Ind AS taxonomy → existing field names, consolidated first) into a new `quarterly_financials` table. Fall back to the PDF via `statement_locator` and the label maps. Gemini's figures become a cross-check; a mismatch over 1% is flagged. Banks also get GNPA %, NNPA % and CAR. | Revenue and PAT match the press release for all pilot quarters that have XBRL. Mismatches are listed. | Confirm XBRL files may be downloaded from NSE per company, not bulk-scraped |
| **4. Signals, peers and accuracy** | Turn the scores into findings you can act on | `quarterly_flags`: tone drop ≥ 0.3 QoQ; press release brighter than the call; answers cooler than the prepared remarks; tone vs PAT-growth divergence; uncertainty spike; bottom-quartile tone among peers. Add the peer rank per quarter. Label about 200 Indian-English sentences by hand (e.g. "muted demand", "elevated provisions"), measure FinBERT on them, and add a phrase list where it misreads. The flags also feed price-move evidence and the agent triggers. | Flags are computed for the pilot, and each one links to its evidence. FinBERT accuracy is recorded, with the fix applied if it is below about 75%. | Review the labelled sample (about 1 hour) |
| **5. Outputs** | Sentiment shows up where people look | Annual report PDF: a "Quarterly tone" page with 8 quarters of tone vs revenue/PAT growth, the flags, and the latest topics. Sentiment PDF: a peer comparison for the quarter. Dashboard: tone heat-map (company × quarter) and topic drill-down. Query agent: `get_quarterly_sentiment`, `compare_quarter` ("Which banks turned more cautious on asset quality in Q2 FY27?"). | Everything renders for the pilot. Query tools are tested on a temporary database. | — |
| **6. Scale and operate** | All 50 companies, FY2024 onward, run every quarter | Back-fill the manifest in approved batches (about 50 × 12 quarters × 3 files). Check FinBERT run time on CPU and Gemini quota, with caching so reruns cost nothing. Write a quarterly runbook: run after the 45/60-day result deadlines, with `--refresh-latest` for late filers. A coverage report per quarter. A descriptive check of whether tone change lines up with the next quarter's results (analysis only, not a trading signal). | The coverage table is complete for 50 companies. A quarterly run finishes in an agreed time. The runbook is in `docs/`. | Approve each download batch; agree the back-fill depth |

### Phase 0 progress (3 December 2026): complete

- **Topic packs now cover all 17 peer groups.** Added: capital goods, cement and materials, power utilities, consumer discretionary, hospitals, transport and logistics. No NIFTY 50 company falls back to the generic list.
- **Layout fixtures:** `tests/fixtures/transcript_bank_layout.txt` and `transcript_it_layout.txt` copy the two transcript layouts met in Phase 0, with invented names and figures. The bank layout has an upper-case management block, an IR hand-over, multi-part questions, and an answer passed to a colleague. The IT layout has a clock time in the header, one-initial names, roll-call greetings, IR announcing Q&A, and PDF ligature artefacts.

- **HDFC Bank and ITC Q2 FY2026-27 are done.** Files were classified and their quarter detected correctly. The HDFC Bank transcript split into remarks and Q&A correctly (8 analysts, 4 management speakers). Every key figure was checked against the filings and matches.
- **Fixed along the way:**
  - The consolidated table was clipped from long results filings; it is now sent first.
  - Banks' net interest income is computed as interest earned minus interest expended.
  - Bank NPA ratios are taken from the standalone notes.
  - Excise duty is captured, so ITC's revenue growth is shown net of excise (+3.9%) beside the company's own headline (+19%), not as +43.9%.
  - The tone vs profit mismatch now appears in the headline signals.
- **ITC had no Q2 transcript** on its site or in its exchange filings, so its coverage is partial, which is correct.
- **TCS Q1 and Q2 FY2026-27 are done.** The files were saved by hand because tcs.com refuses command-line downloads (403).
  - Both quarters were dropped in one go and processed oldest first, so Q2 is compared with Q1.
  - Transcripts split cleanly: Q1 has 9 analysts, Q2 has 11; both have 4 management speakers.
  - Consolidated revenue is ₹72,275 cr (Q1, +13.9% YoY) and ₹73,188 cr (Q2, +11.2% YoY). PAT is ₹13,849 cr and ₹13,884 cr (+15.0% YoY in Q2). Revenue growth matches the company's own press-release figures.
- **Fixed for TCS:**
  - Quarter detection: results with split column headers now fall back to the most common quarter-end date.
  - A quarter written in the filename now beats the text.
  - When a folder holds more than one quarter, only documents whose main quarter is older are re-dated, and each quarter is processed separately.
  - TCS files 55–58-page interim financial statements instead of a short results statement. 92% of their sentences are neutral. The few that FinBERT marks negative are accounting notes (credit-loss allowances, tax disputes, hedge losses), giving about −0.55 whatever the quarter. Results filings of 30 pages or more are now scored and shown but kept out of the combined tone, and the weights are re-spread. Short results statements (HDFC Bank 17 pages, ITC 6) still count.
  - spaCy masked words in share-price explanations as "[name withheld]"; Gemini text now uses the rule-based redaction only.
  - The Q2 statement prints the rupee sign in a font that extracts as a backtick; the unit is now normalised to "₹ crore".
- **Still open, for Phase 4:** TCS press-release tone saturates at +1.0, so it cannot show a better or worse quarter.
- **For Phase 4:** FinBERT reads "came down" and "lower" as negative even when the news is good (turnaround times, NPA). Two of HDFC Bank's four "most negative" statements are actually good news.

### Phase 1 progress (3 December 2026): collection done, TCS Q3–Q4 FY26 still to save by hand

- **Manifest:** 145 quarterly rows for the 10 pilot companies, FY2026Q3–FY2027Q2. 113 have a URL. The other 32 record the gap and its reason (`not_found` / `not_held`).
- **Downloaded:** 113 of 113 files (about 260 MB) into `data/reports/<SYMBOL>/`. With the Phase 0 files, 130 quarterly documents are on file.
- **Coverage** (C call, R press release, P presentation, S results; `-` gap with a reason):

  | | FY2026Q3 | FY2026Q4 | FY2027Q1 | FY2027Q2 |
  |---|---|---|---|---|
  | HDFCBANK | CRPS | CRPS | CRPS | CRPS (Phase 0) |
  | ITC | -RPS | -RPS | -RPS | -RPS (Phase 0) |
  | RELIANCE | -RP- | -RP- | -RP- | CRP- |
  | LT | C-PS | C-PS | C-PS | C-PS |
  | SBILIFE | C-PS | C-PS | C-PS | C-PS |
  | SUNPHARMA | CR-S | CRPS | CRPS | CRPS |
  | BHARTIARTL | CRPS | CRPS | CRPS | CRPS |
  | TATASTEEL | CRPS | CRPS | CRPS | CRPS |
  | BAJFINANCE | C-PS | C-PS | C-PS | C-PS |
  | TCS | ---- | ---- | CRPS (Phase 0) | CRPS (Phase 0) |

- **Gaps and their reasons:**
  - ITC publishes no call transcripts.
  - Reliance lists a transcript only for Q2 FY27, and no separate results statement: its media release carries the financials.
  - L&T, SBI Life and Bajaj Finance publish no results press release; the presentation covers the release group.
  - Sun Pharma has no Q3 FY26 earnings presentation.
  - tcs.com refuses command-line downloads, so TCS Q3 and Q4 FY26 must be saved into `inbox/TCS/` by hand.
- **Scanned filings:** four results filings are images with no text layer (HDFC Bank Q4 FY26; Tata Steel Q3 FY26, Q4 FY26 and Q2 FY27). They stay on file but cannot be scored without OCR; the manifest notes say so.
- **Quarter check:** every file's text was compared with its manifest quarter. All files hold the right quarter, including the three links flagged before download (SBI Life Q1 transcript, Airtel Q1 transcript, Sun Pharma Q2 results). Quarter detection missed 15 of the 126 files with text; after the fix it gets all 126 right. The detector now:
  - reads these headings: "Q4 & Full Year FY 2026", "Q2 FY2026 - 2027", SBI Life's "3M/6M/9M FY27", TCS's "Quarter II FY 2026-27", "second quarter of FY2027", and "Quarter and Nine Months / Year ended …";
  - lets a heading in the first 4,000 characters decide, because decks repeat comparison quarters more often than their own;
  - otherwise counts mentions, with three extra votes for a quarter named in the title area;
  - breaks ties in favour of the latest "quarter ended <date>", so an exchange-rate note listing five quarters no longer picks the oldest;
  - otherwise breaks ties in favour of the first quarter named, because calls also mention the coming quarters.

### 8.3 Order and dependencies

```
0 validate ──► 1 collect pilot ──► 2 one command ──► 4 signals ──► 5 outputs ──► 6 scale
                                └─► 3 XBRL numbers ─┘
```

- Phase 3 can run alongside Phase 2 once Phase 1's files exist.
- Phase 4's divergence flags need Phase 3's numbers; the other flags don't.
- Phase 0 comes first because each later phase multiplies whatever the parser gets wrong.

### 8.4 Housekeeping, separate from the phases

- Commit the current work. Nothing is committed since the initial commit.
- Optionally finish the paused annual pilot rerun (18 of 40 records reprocessed), so that the annual evidence used in price explanations is consistent.
- Check the TCS FY2026 "Auditor: resignation" signal, which may be a false positive.

## 9. Tests

- `test_fiscal_quarters`: every quarter format, boundaries (31 March, 1 April),
  previous / same-quarter-last-year arithmetic.
- `test_transcript_parser`: invented transcript fixtures covering speaker
  turns, the Q&A hand-over, multi-line turns, and roles in place of names.
- `test_quarterly_results`: XBRL tag mapping and the 4-column PDF layout.
- `test_quarterly_sentiment`: net-tone arithmetic, the Q&A gap and divergence
  rules on fixed inputs (FinBERT stubbed).
- `test_no_personal_refs`: extended to check that stored transcript text holds
  roles, not names.

## 10. Risks and open questions

- **Coverage:** some companies skip calls or publish only audio. Audio is out
  of scope for now; those quarters use the press release and are marked lower
  coverage.
- **FinBERT on Indian English:** trained on US financial news, so it may
  misread phrases like "muted demand" or "elevated provisions". Phase 4
  includes a small labelled sample (about 200 sentences) to measure accuracy;
  the Gemini topic scores act as a cross-check.
- **Scale:** the full universe for FY2023–FY2027 is about 50 × 18 quarters ×
  2–3 documents, i.e. 1,800–2,700 files. Downloads stay manifest-driven and
  approved in batches.
- **Gemini quota:** about one call per company-quarter (≈900 for the full set). The
  shared LLM module's cache means reruns cost nothing.
- **Name handling:** transcripts are full of names; redaction runs before
  anything is stored, and evidence quotes are redacted again on output.
