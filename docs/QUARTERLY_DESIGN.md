# Quarterly sentiment: design

Status: partly built. Phases 0 and 1 are complete (except TCS Q3–Q4 FY26, which need saving by hand). Phase 2 (one command for all companies) and Phase 3 (key figures from NSE XBRL) are built and run on the pilot. Phase 4 (signals, FinBERT accuracy check and phrase rules) is built and calibrated on the pilot. Phase 5 (outputs: report pages, dashboard view, query-agent tools) is built and rendered for the pilot. All as of 4 December 2026; see section 8 for what exists and what is next.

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

- XBRL (built in Phase 3): map the tags of the four NSE taxonomies (corporate,
  bank, NBFC, life insurer) to the existing field names (`revenue`,
  `net_income`, `profit_before_tax`, …), consolidated first. See the Phase 3
  progress section for the tags each taxonomy uses.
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

### Phase 2 progress (3 December 2026): one command works; transcript layouts still to fix

**Built**
- `src/quarterly/sentiment_step.py` adds a sentiment step to `run_quarterly`. One scan of `data/reports/` gives the filed documents per company-quarter. A quarter is scored when it has no analysis, or when its analysed file names differ from the files now filed.
- Quarters are scored oldest first. When an older quarter is scored after a newer one, the newer one's change vs previous quarter is updated.
- Each quarter scored is also added to the share-price rebuild, so its explanation cites the new tone and results.
- The step is on in the CLI and off by default in the library, so the drop-folder route's own call to `run_quarterly` does not re-score. The drop folder stays for one-off use.
- CLI flags: `--no-sentiment`, `--refresh-sentiment` and `--fast`. `--status` shows, per quarter, the share price (P), the number of documents filed, and the sentiment state (S up to date, s not analysed, ~ documents changed).
- The CLI writes a sentiment PDF for each company-quarter analysed, as well as the company reports.
- Offline tests: a second run adds nothing; a newly filed older quarter is scored on the next run and re-links the quarter after it; an extra document triggers a re-score; with the step off, documents are left alone.

**Pilot run on FY2027Q2**
- 34 company-quarters were scored with FinBERT and Gemini, and their share-price quarters rebuilt. 4 quarters analysed in Phase 0 were already current.
- A second run added nothing.
- All 38 quarters have topics and key figures. Gemini rate limits are retried within a call. A call that still fails (for example a 503 "high demand") is recorded in the block as `llm_errors`, shown as `!` in `--status`, and retried on the next run.

**Fixes from the run**
- *Key figures without a readable results filing.* Reliance files no separate results statement, and four filings are scans. When the results text is under 500 characters, Gemini now reads the figures from the press release and presentation, and the PDF says so.
- *Unit slips.* Gemini converted units inconsistently. It returned SBI Life's ₹-lakh figures unconverted (3,024,532 "crore" for about 30,245 crore), and read HDFC Bank's ₹-billion deck as 4,628 instead of 46,280 crore.
  - Gemini now returns amounts exactly as printed, with the table's unit. The code converts them to crore with `units.to_crore`.
  - A check flags revenue more than 3× away from the previous quarter's, or profit more than 10× away. The PDF prints the warning.
- *SBI Life transcripts.* SBI Life labels every company answer "Management:". The parser treated that word as a roster heading only, so answers were counted as analyst questions: Q1 FY27 had 2 management-answer sentences and a call tone of 0.0. "Management:" now counts as a speaker once the moderator has spoken. The four calls now split into 82–105 remarks, 94–168 analyst and 138–262 management-answer sentences. There is a synthetic fixture for this layout.

**Call layouts fixed (4 December 2026).** All 33 pilot transcripts now split into opening remarks, analyst questions and management answers, with Q&A found in each. Before the fix, nine calls failed:

| Calls | Layout | Fix |
|---|---|---|
| Bharti Airtel (all four) | "Name – Role" alone on a line, speech below; moderator as "Name – Moderator"; the moderator's spelling of an analyst's name differs from the speaker line (Chaudhry / Choudhary) | Heading lines are speakers when the name is in the participants list, was introduced, or heads two or more paragraphs; names match despite small spelling slips |
| Tata Steel (all four) | "Operator" alone on a line; analysts as "Name, Firm"; management as "Name: Role - Company" with the speech below | Moderator lines without a colon; the analysts' participants list gives their role; a job title after the colon is dropped |
| Reliance Q2 FY27 | Timed presenter headings; "Questioner (Name – Firm)" and "Company Speaker (Name)"; no moderator | Tagged and timed lines; Q&A starts at the first question |
| Bajaj Finance Q2 FY27 | The welcome says Q&A will follow the remarks | The hand-over counts only after management has spoken |
| Sun Pharma Q4 FY26 | "Moderator The next question …" without a colon, so analysts were missed | Moderator lines without a colon |

- Two people sharing a surname (Rajeev and Sandeep Jain) are no longer treated as the same person.
- Synthetic fixtures with invented names cover each layout.
- After the fix:
  - Airtel calls split into 141–162 remarks, 60–96 analyst and 174–220 management-answer sentences, with 7–11 analysts.
  - Tata Steel calls show 7–11 analysts, matching their participants lists.
  - Sun Pharma Q4 shows 10 analysts and 6 management speakers (was 4 and 12).

**Still open (key figures, for Phase 3)**
- Gemini's figures now have the right scale for every company, including ₹ lakh (SBI Life), million (Airtel, Sun Pharma) and billion (HDFC Bank's deck). Two quarters still look wrong:
  - HDFC Bank Q4 FY26 is read from the press release, which reports net revenue (74,230 crore), not the total income the results filing shows (about 127,000). It is not comparable with the other quarters.
  - Tata Steel Q1 FY27 shows revenue of 36,897 crore, against 57,000–65,000 in the other quarters. Gemini probably read the standalone column.
- These are what Phase 3 is for: figures from XBRL, with Gemini as a cross-check.

### Phase 3 plan (4 December 2026): quarterly figures from XBRL

**What NSE publishes** (checked on nseindia.in, 4 December 2026)
- *Where the files are:*
  - From the quarter ended March 2025, results are filed as **Integrated Filing – Financials**. `api/integrated-filing-results?index=equities&symbol=<SYM>` lists them.
  - Each quarter has a plain XBRL file (`nsearchives.nseindia.com/corporate/xbrl/INTEGRATED_FILING_*_WEB.xml`), an iXBRL page, and the consolidated / standalone basis.
  - Quarters up to December 2024 are under `api/corporates-financial-results` (`INDAS_*.xml`).
- *Taxonomy by file prefix:*

  | Prefix | Taxonomy | Pilot companies |
  |---|---|---|
  | `INDAS` | Corporate Ind AS | TCS, RELIANCE, ITC, LT, SUNPHARMA, BHARTIARTL, TATASTEEL |
  | `BANKING` | Bank | HDFCBANK |
  | `NBFC_INDAS` | NBFC | BAJFINANCE |
  | `LI` | Life insurer | SBILIFE (standalone only) |
- *File sizes:* consolidated files are about 40–90 KB. Standalone files can be about 1 MB, because they carry the governance and related-party schedules.
- *What a file holds:*
  - Values are in rupees, with `decimals`.
  - Contexts are the quarter (`OneD`, e.g. 2026-07-01 to 09-30), the year to date (`FourD`) and balance-sheet instants.
  - The tags are named the way the existing fields are: `RevenueFromOperations`, `Income`, `ProfitBeforeTax`, `ProfitLossForPeriod`, `ProfitOrLossAttributableToOwnersOfParent`, `FinanceCosts`, `DepreciationDepletionAndAmortisationExpense`, `ExceptionalItemsBeforeTax`, `BasicEarningsLossPerShare…`, `NatureOfReportStandaloneConsolidated`.
- *The prior-year column is not in the file.* Year-on-year growth needs the filing for the same quarter a year earlier, so the window is fetched 4 quarters deeper than the quarters reported.
- *Access:* the archive files answer a plain request (HTTP 200 with a generic user agent, checked with a HEAD request). The listing API needs browser cookies, so the links are collected in the browser, as in Phase 1, and stored in the manifest.
- *Spot check:* TCS Q2 FY27 consolidated gives revenue ₹731,880,000,000 (₹73,188 crore), the same as Gemini. Profit for the period is ₹13,934 crore; Gemini's ₹13,884 crore is probably the owners' share.

**Steps**
1. **Manifest.** Add a `results_xbrl` row per company-quarter: consolidated, or standalone where that is all there is (SBI Life). Cover the 12 quarters from FY2025Q3 to FY2027Q2, so the 8 report quarters have year-on-year figures. That is about 120 files, about 8 MB. HDFC Bank also gets its 12 standalone files (about 1.3 MB each), because gross and net NPA and capital adequacy are reported on the bank's own book. That brings the total to about 130 files and 25 MB. FY2025Q3 (December 2024) comes from the older results listing. The file list is shown for approval before download.
2. **Parser** (`src/extraction/quarterly_results.py`):
   - Read the instance with the standard library XML parser (no new dependency) and pick facts in the quarter context. Convert rupees to crore with `units`.
   - Map tags per taxonomy to the existing fields:
     - corporate: revenue, other income, total income, finance costs, D&A, exceptional items, PBT, tax, PAT, PAT to owners, EPS;
     - bank: interest earned, interest expended, other income, operating profit, provisions, PAT, GNPA %, NNPA %, CAR;
     - NBFC: interest income, fees, impairment on financial instruments;
     - insurer: net premium, profit after tax, solvency ratio if tagged.
   - Unknown tags are listed, not guessed.
   - Read the tag names for the bank, NBFC and insurer taxonomies from one real file each before writing their maps.
3. **Storage.** A `quarterly_financials` table (company, period, basis, field, value in crore, source file), loaded from `data/quarterly/financials/<SYM>_<period>.json` like the other records, and kept when the knowledge base is rebuilt.
4. **Use in the run:**
   - The sentiment step takes figures from XBRL when the file is on file. Growth year on year and quarter on quarter comes from the stored quarters.
   - Gemini still reads the filing. Its revenue and PAT are compared with XBRL, and a gap over 1% is flagged, with the PAT owners/total difference allowed for.
   - Where there is no XBRL, the Gemini figures stay, marked as such.
   - The sentiment PDF and the share-price evidence say which source each figure came from.
5. **PDF fallback:** use `statement_locator` and the label maps for quarters with neither XBRL nor readable text. This is likely needed only for scans, and XBRL covers those.
6. **Tests:** small synthetic XBRL instances for each taxonomy (no real data), testing context selection, unit conversion, the tag map, growth from stored quarters, and the 1% cross-check.

**Done when**
- Revenue and PAT come from XBRL for every pilot quarter that has a file.
- HDFC Bank Q4 FY26, Tata Steel Q1 FY27 and the four scanned filings have correct figures.
- The Gemini-vs-XBRL differences are listed, and the bank NPA and capital-adequacy figures appear in the HDFC Bank reports.

**Needs from you**
- Confirm that XBRL files may be downloaded from NSE per company (about 130 files, about 25 MB, for the pilot; the list is shown first).
- Confirm the depth: 12 quarters (FY2025Q3 onward), so all 8 report quarters have year-on-year figures.

### Phase 3 progress (4 December 2026): figures from XBRL built and run

**Files.** 130 XBRL files (19 MB) in `data/quarterly/xbrl/<SYMBOL>/`, listed in the manifest as `results_xbrl` rows and fetched with `run_download.py --xbrl`.
- They cover 12 quarters, FY2024Q3 to FY2027Q2, so all 8 report quarters have year-on-year comparatives. HDFC Bank also has its 12 standalone files.
- SBI Life FY2024Q3–Q4 are recorded as `not_found`: NSE's insurer XBRL starts with the quarter ended June 2024. Its FY2025Q3–Q4 therefore have no year-on-year growth from XBRL.
- Finding the links:
  - The integrated listing returns only its latest rows. Mar-2025 rows for HDFC Bank, ITC, L&T and Bharti Airtel appear only with `from_date` / `to_date` filters.
  - Sun Pharma's default Mar-2025 row is the standalone file; the consolidated one is also found with the date filter.
  - Insurers' older filings are under `index=insurance`, with `periodEnd` instead of `toDate`.

**Tags by taxonomy** (read from the pilot files):

| Taxonomy | Revenue | Profit | Other fields |
|---|---|---|---|
| Corporate (`INDAS`) | `RevenueFromOperations` | `ProfitLossForPeriod`, owners `ProfitOrLossAttributableToOwnersOfParent` | other income, total income `Income`, finance costs, D&A, exceptional items, PBT, tax, EPS |
| NBFC (`NBFC_INDAS`) | `RevenueFromOperations` | as corporate | interest income `InterestEarned`, `FeesAndCommissionIncome`, `ImpairmentOnFinancialInstruments` |
| Bank (`BANKING`) | total income `Income` | `ProfitLossForThePeriod`, group `ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates` | `InterestEarned`, `InterestExpended` (NII = the difference), operating profit, provisions, GNPA / NNPA (amount and %), `CET1Ratio`, `AdditionalTier1Ratio`, `ReturnOnAssets` |
| Life insurer (`LI`) | policyholders' total income `Income` | `ProfitLossAfterTaxAndExtraordinaryItems` | gross / first-year / renewal / single / net premium, solvency, 13th- and 61st-month persistency, expenses of management |

**Quirks handled in code**
- The integrated-filing schema reference is the same for all four taxonomies, and the saved file names drop NSE's prefix. So the taxonomy comes from the company's template, with the tags as a fallback.
- Ratios are filed as fractions (0.0111 for 1.11%) and stored as percent.
- The consolidated bank file carries 0 for the asset-quality and capital ratios. Zero ratios are treated as not reported, and a bank's ratios come from its standalone file.
- Insurer filings before FY2027 put ratios in as hundredths of the fraction (persistency 0.0087 for 87%; solvency 0.0196 for 1.96). Both are normalised.
- The quarter is the non-dimensional ~3-month context ending latest (`OneD`), so the year to date and segment breakdowns are never picked.
- No total capital-adequacy ratio is tagged for HDFC Bank; CET1 and AT1 are.

**Built**
- `src/extraction/quarterly_results.py`: the parser. It uses only the standard library. Fields absent from a file stay empty, and untagged numeric facts are listed as `unmapped`.
- `src/quarterly/financials.py`:
  - one JSON file per company-quarter, rebuilt only when its XBRL files change;
  - the results block, with comparatives from the stored quarters (growth only when both quarters are on the same basis);
  - the Gemini cross-check: a gap over 1% is flagged. A profit equal to the owners' share, or a top line equal to total income or premium income, is not a gap.
  - the `quarterly_financials` table.
- Sentiment step:
  - builds the files for the window plus 4 earlier quarters;
  - takes figures from XBRL with Gemini's reading kept in `results_gemini`;
  - updates already-analysed quarters when XBRL arrives, without re-scoring, and lists them for a price rebuild and a new sentiment PDF.
- Share-price evidence uses XBRL figures for quarters with no documents analysed. Existing price records pick this up on `--refresh`.
- Sentiment PDF:
  - says where the figures came from;
  - shows Gemini's gaps in red;
  - adds CET1 for banks, and premiums, solvency and persistency for insurers.
- Tests: `tests/test_quarterly_xbrl.py` (27, synthetic instances).

**Checks on the pilot files**
- All 130 files parse. The quarter and basis inside each file match its manifest row. Revenue and profit are present in every file.
- Against Gemini's readings (38 analysed quarters), 32 agree within 1%. The rest are the known problems, now corrected by XBRL:
  - HDFC Bank Q4 FY26: Gemini took net revenue, ₹74,230 crore, from the press release.
  - Tata Steel Q1 FY27: Gemini read the standalone figures (revenue ₹36,897 crore against consolidated ₹60,794 crore).
  - SBI Life: Gemini's "revenue" is premium income, a definition difference now accepted by the check.

**Pilot run (4 December 2026)**
- First, the 38 analysed quarters were re-scored with the new transcript parser: no failures.
- Then `run_quarterly.py --quarter FY2027Q2` found XBRL for all 80 company-quarters in the window and switched the 38 analysed quarters to XBRL figures without re-scoring them. It rebuilt their share-price explanations and sentiment PDFs.
- A second run changed nothing: 0 analysed, 0 rebuilt, 80 kept.
- Corrected in the PDFs:
  - Tata Steel Q1 FY27: revenue ₹60,794 crore (+14.3% YoY), PAT ₹2,385 crore.
  - HDFC Bank Q4 FY26: PAT ₹20,351 crore (+8.0% YoY), GNPA 1.15%, NNPA 0.38%, CET1 19.71%.
  - Gemini's readings are shown in red where they differ.
- A bank's evidence line cites net interest income, not consolidated total income. HDFC Bank's total income includes its insurance arm and fell 2.8% YoY in Q4 FY26 while NII rose 5.5%. Its 8 quarters were rebuilt with `--refresh`.
- ITC's excise duty, which XBRL does not tag separately, is kept from Gemini's reading. Revenue net of excise still shows.

**Still open**
- The 42 quarters with no documents have XBRL figures, but their price explanations were built earlier. `--refresh` per company adds the figures to their evidence (one Gemini call per quarter).
- HDFC Bank has no total capital-adequacy ratio in XBRL; only CET1 and AT1 are tagged.
- SBI Life FY2025Q3–Q4 have no year-on-year growth from XBRL.
- The PDF fallback (step 5) is not needed for the pilot, because XBRL covers the four scanned filings.

### Phase 4 plan (4 December 2026): signals, peers and accuracy

**What the pilot data shows** (38 analysed quarters, FY2026Q3–FY2027Q2)
- Tone sits in a narrow band, 0.28 to 0.85. The quarter-on-quarter change has a standard deviation of 0.14, so the planned "drop ≥ 0.3" would fire once (ITC Q2 FY27). Thresholds have to be set on this spread, not guessed.
- Calls read brighter than press releases almost everywhere: the release-minus-call gap has a median of about −0.17. Answers read cooler than remarks: the median Q&A gap is about −0.15. So a flag must mean "far from the usual gap", not "negative".
- Year-on-year growth is noisy where one-offs dominate:
  - Tata Steel PAT is +824% off a low base.
  - ITC PAT is −72% after its demerger gain.
  - SBI Life's policyholders' total income swings with market gains on investments.
  - HDFC Bank's consolidated total income includes its insurance arm.
  A divergence flag on raw revenue and PAT would mostly flag these, so growth needs a better definition first.
- Peers: no two pilot companies share a NIFTY 50 sector group, so a rank within the sector is not possible without peers' documents.
- History: most companies have 4 analysed quarters (TCS 2). Per-company baselines are thin.

**Steps**
1. **Comparable growth** (`src/quarterly/financials.py`):
   - Top line by template: net interest income for banks, net premium for insurers, revenue net of excise where excise is material (ITC), revenue from operations otherwise.
   - Profit before exceptional items and tax: tag `ProfitBeforeExceptionalItemsAndTax` (already in the files, not yet mapped). For banks, operating profit before provisions.
   - Growth above ±100%, or off a base below 10% of the series' median, is marked "not meaningful" rather than used.
2. **Flags** (`src/quarterly/flags.py`, table `quarterly_flags`: company, period, flag, severity, value, threshold, detail, evidence JSON):

   | Flag | Rule (initial; calibrated in step 5) | Fires on the pilot today |
   |---|---|---|
   | `tone_drop` | change vs previous quarter ≤ −0.20 (about 1.5 sd) | ITC Q2, Bajaj Finance Q2, L&T Q2 FY27 |
   | `tone_rise` | ≥ +0.20 | ITC Q1, Tata Steel Q2 FY27 |
   | `release_brighter` | release minus call ≥ pilot median + 0.30 | Bajaj Finance Q2 FY27 |
   | `qa_cooler` | answers minus remarks ≤ pilot median − 0.30 | Bajaj Finance Q2 FY27, possibly HDFC Bank Q4 FY26 |
   | `uncertainty_spike` | uncertainty ≥ own previous mean + 1.5 per 1,000 words | to be counted |
   | `tone_vs_growth` | tone ≥ pilot median while comparable profit growth ≤ −10%, or tone in bottom quartile while growth ≥ +15% | to be counted on step 1's growth |
   | `topic_turn` | a Gemini topic score falls by 2 or more vs the previous quarter | to be counted |
   | `low_rank` | bottom quartile of tone among the comparison group that quarter | see decision below |

   - Each flag keeps its evidence: the quotes and sentences behind the scores, from `top_negative`, topic quotes and figures, plus the source files.
   - Medians are computed across all companies on file for the quarter, so the rules adjust as coverage grows. A partial-coverage quarter (no call) gets no call-based flags.
3. **Where flags go:**
   - The quarterly block and `quarterly_flags`.
   - Share-price evidence, as a `signal` item that explanations may cite.
   - The sentiment PDF: a "Signals" box.
   - Agent triggers, beside the annual YoY triggers in `trend_analyzer` / `graph_design`.
   - Flags are recomputed every run from stored blocks (cheap, no LLM), so a new quarter or a new peer updates them.
4. **Peer rank:** rank tone per quarter within a comparison group. The group depends on the decision below. Store rank and percentile in the block.
5. **FinBERT accuracy on Indian English:**
   - Sample about 200 sentences from the pilot transcripts and releases: half at random, half from known trouble spots ("came down", "lower", "muted", "elevated provisions", "softness", "headwinds", "moderated").
   - Gemini proposes a label for each (positive / negative / neutral, from the company's point of view) as a first pass. You review them in a CSV, about an hour.
   - Measure FinBERT against your labels, overall and per phrase family.
   - If accuracy is below about 75%, or a phrase family is mostly wrong, add a phrase-level override list (e.g. "NPA came down" → positive) applied before FinBERT, and re-score.
   - The sample stays in `data/` (company text, not committed). Tests use invented sentences.
6. **Re-run and calibrate:**
   - Re-score with the overrides; this needs FinBERT only, since Gemini results are cached.
   - Recompute the flags and set the thresholds so each flag fires on roughly the top 10% of quarters.
   - List every flag with its evidence for you to judge, and record precision as you see it.
7. **Tests:** flag rules on fixed blocks, the growth definitions (base effects, templates), rank with ties and small groups, phrase overrides, evidence links. All synthetic.

**Done when**
- Every pilot quarter has its flags computed, each linked to its evidence.
- FinBERT accuracy on the labelled sample is recorded, with the override list applied if needed.
- Flags appear in the sentiment PDF, the share-price evidence and the agent triggers.
- A second run leaves flags unchanged.

**Needs from you**
- **Comparison group for peer rank.** One of:
  1. rank across all pilot companies now, and switch to sector groups when Phase 6 adds peers;
  2. add documents for 2–3 sector peers for two groups now (e.g. ICICIBANK and AXISBANK beside HDFC Bank; INFY and HCLTECH beside TCS; about 50 files, list shown first);
  3. rank each company against its own history only.
- **Label review:** about 200 sentences, Gemini's labels pre-filled, about an hour.
- **More history (optional):** collecting the 4 earlier quarters (FY2025Q3–FY2026Q2) for the pilot would give each company 8 quarters of tone for baselines and calibration. That is about 120 files, list shown first; XBRL for them is already on file.

### Phase 4 progress (4 December 2026)

Decision: peer rank compares **all pilot companies** for now, and switches to sector groups when Phase 6 adds peers (`flags.PEER_GROUP`).

**Built**
- **Comparable growth** (`financials.with_comparable`, stored as `results.comparable`):

  | Template | Top line | Core profit |
  |---|---|---|
  | bank | net interest income | standalone operating profit less other income |
  | insurer | net premium | profit before tax |
  | NBFC | revenue less finance costs | PBT less exceptional items and other income |
  | corporate | revenue net of excise (when read), else revenue | PBT less exceptional items and other income |

  Other income is left out because one-off gains land there. Reliance's and HDFC Bank's year-earlier quarters held stake-sale gains, which made this year's profit look 15–18% lower. HDFC Bank's consolidated other income also carries its insurance arm's premiums, so the bank figure is taken from the standalone file. Growth beyond ±100%, or off a base at or below zero, is "not meaningful" (Tata Steel Q3–Q4 FY26).
- **Flags** (`src/quarterly/flags.py`): eight rules, each storing its evidence (quotes with file and part, figures with the XBRL file). They are recomputed on every run from stored blocks, with no model calls, and saved only when they change.
  - The tone change is measured on the document groups both quarters have. Tata Steel's Q2 FY27 combined tone rose by +0.21 only because that quarter had no results-filing score; on the shared documents the change was small, so no flag fires.
  - Ties in peer rank share the middle percentile.
- **Outputs:**
  - the block's `flags` and `peer_rank`;
  - the `quarterly_flags` table;
  - `signal` evidence items in the share-price explanations; a quarter whose flags change has its explanation rebuilt;
  - a "Signals" box on the sentiment PDF's headline page, plus comparable growth on the results page;
  - the annual agent reads the fiscal year's quarterly flags as extra triggers.

  The single-company drop-folder command now applies XBRL figures and flags too.
- **FinBERT check** (`src/quarterly/finbert_check.py`, `scripts/dev/finbert_check.py`):
  - `sample` draws about 200 management sentences, half of them from seven trouble-phrase families ("came down", "muted", "elevated", "softness", "headwinds", "moderated", "lower"). It labels them with FinBERT and, as a first pass, with Gemini.
  - `score` measures FinBERT against the reviewed labels.
- **Tests:** `tests/test_quarterly_flags.py`, 21 synthetic tests.

**Calibration on the pilot** (38 analysed quarters; thresholds in `flags.THRESHOLDS`)

| Flag | Fires | Where |
|---|---|---|
| tone_drop (≤ −0.20) | 3 | Bajaj Finance, ITC, L&T Q2 FY27 |
| tone_rise (≥ +0.20) | 3 | ITC Q4 FY26 and Q1 FY27, L&T Q1 FY27 (after the phrase rules) |
| release_brighter (≥ 0.30 above usual) | 2 | Bajaj Finance Q3 FY26, Q2 FY27 |
| qa_cooler (≥ 0.30 below usual) | 1 | Bajaj Finance Q2 FY27 |
| uncertainty_spike (+1.5 per 1,000 vs own average) | 3 | HDFC Bank, Sun Pharma, Tata Steel Q4 FY26 |
| tone_vs_growth | 4 | ITC Q1 FY27 (upbeat, core profit −26%); Bajaj Finance Q2 FY27, L&T Q3 FY26, Tata Steel Q1 FY27 (downbeat, core profit +29–36%) |
| topic_turn (−2 into negative) | 3 | Bharti ARPU Q4 FY26, L&T margins Q4 FY26, Tata Steel volumes Q1 FY27 |
| low_rank (lowest tenth, ≥ 4 companies) | 4 | L&T Q3, Q4 FY26 and Q2 FY27; Tata Steel Q1 FY27 |

- After the phrase rules, 14 of the 38 quarters carry at least one flag. Each flag fires on about 10% of quarters or fewer.
- Bajaj Finance Q2 FY27 stacks five flags, matching what the call shows: a cautious Q&A after an upbeat release.
- **Limits:**
  - ITC's quarters have no call, so ITC's tone comes from releases only.
  - Uncertainty baselines rest on 1–3 earlier quarters.
  - L&T's tone is consistently the lowest, so low_rank mostly restates that.

**FinBERT accuracy and phrase rules** (decision: Gemini's labels are accepted as the reference, with no manual review)
- **Sample 1:** 200 management sentences (seed 7, 101 from trouble phrases). FinBERT alone agrees with Gemini on 68%; on clearly positive or negative sentences, 67.8%.
- **Phrase rules** (`config/sentiment_overrides.csv`), applied before FinBERT by `sentiment.classify`. There are five rules, built from sample 1's errors:
  - a cost, debt or asset-quality measure coming down → positive;
  - growth, margins or inflows moderating → negative;
  - costs, rates or prices remaining elevated → negative;
  - softness in growth, demand or margins → negative;
  - headwinds that continue or are faced → negative.

  An `unless` pattern leaves mixed or hypothetical sentences to FinBERT: those with "despite", "offset", "but", "while" or "could". A rule labels with a confidence of 0.9. Documents now record `method: "FinBERT + phrase rules"` and `n_phrase_rules`.
- **Sample 2**, held out (seed 11, none of sample 1's sentences): FinBERT 62.0% → **67.5% with the rules as built from sample 1**. The term lists were then widened once, using both samples, to 70.0%.
- **Both samples together (400):** FinBERT 65% → **72%**. The rules change 49 sentences and agree with Gemini on 44 of them. Outright flips (positive read as negative or the reverse) fall to 22 of 400.
- **Remaining gap to the 75% target:** mostly positive vs neutral (65 of the 112 remaining disagreements). That moves the tone level more than its direction. FinBERT also still misses some growth statements: "MFI grew on a low base, grew 54%" is scored negative.
- **Effect on the pilot:**
  - the re-score moved tone by −0.004 on average, and at most −0.08 (ITC Q3 FY26);
  - two tone_rise flags were added, ITC Q4 FY26 and L&T Q1 FY27;
  - no other flag changed;
  - the evidence quotes improved, for example "Cost of funds came down…" is no longer listed as negative.
- **Files:** samples and scores are in `data/quarterly/labels/` (`finbert_sample.csv`, `finbert_holdout.csv` and `*_score.json`). To rescore after editing the rules:

  ```
  python scripts/dev/finbert_check.py score --against gemini --file data/quarterly/labels/finbert_holdout.csv
  ```

**Still open**
- **Above 75%:** use Gemini to label the sentences FinBERT scores positive or negative but with low confidence. Alternatively, fine-tune FinBERT on the 400 labelled sentences plus more. Either is a further step; neither is built.
- **History:** collecting FY2025Q3–FY2026Q2 documents would double the baselines (optional; about 120 files).
- **Recalibrate** when Phase 6 adds companies: rank groups move to sectors, and the medians move with coverage.

### Plan: FinBERT accuracy above 75% (steps 1–4 built; 77–79% on the reviewed reference set, 5 December 2026)

**Where the errors are** (400 labelled sentences; reference = Gemini's labels; current rules applied):

| Slice | n | Agreement |
|---|---|---|
| Press release sentences | 67 | 88% |
| Call, prepared remarks | 151 | 73% |
| Call, management answers | 182 | 65% |
| A phrase rule decided | 49 | 90% |
| FinBERT confidence ≥ 0.90 | 176 | 84% |
| FinBERT confidence 0.70–0.90 | 120 | 62.5% |
| FinBERT confidence < 0.70 | 55 | 38% |
| FinBERT said "neutral" | 139 | 57% |

- FinBERT was trained on short news sentences (Financial PhraseBank), labelled for whether news would move a share price. Spoken, hedged, multi-clause call answers are furthest from that data, and that is where it fails.
- Its confidence is a good warning sign: below 0.70 it is right about a third of the time.
- Most remaining misses are spoken positives scored neutral ("we now expect 17–18 million customers to be added"), plus mixed sentences.

**What the research says**
- *Direction-dependent words:* "cost", "loss" or "NPA" flip polarity with "decrease" or "increase". Single-word lists, including Loughran–McDonald, can't capture this. The Senti-DD lexicon pairs a directional word with a direction-dependent word (56 such words, 1,767 pairs). Our five phrase rules are a hand-built slice of this idea.
- *Loughran–McDonald* (Notre Dame SRAF, updated 2024) remains the standard finance word list: negative, positive, uncertainty, litigious, strong and weak modal, constraining. It is reported at about 62% accuracy against about 88% for FinBERT on news sentences, so it is a feature, not a replacement. One study built its own uncertainty list from bank calls, because the general list transferred poorly.
- *Forward-looking statements:* FinBERT-FLS (`yiyanghkust/finbert-fls`) separates specific forward-looking, non-specific (boilerplate caution) and backward-looking sentences. It was trained on 3,500 MD&A sentences.
- *Evasion in Q&A:* non-answers, topic-switching and incoherence in answers are measurable. Evasion and incoherence predicted weaker next-quarter earnings in S&P 500 calls (2006–2018). Hedged evasion uses more hedges and longer answers.
- *Press-release spin:* "abnormal positive tone" is release tone beyond what fundamentals explain. It was followed by a short-term price gain and later reversals (Huang, Teoh and Zhang 2014). Our release-minus-call and tone-vs-growth flags are close relatives.
- *LLMs vs FinBERT:* zero-shot LLMs roughly match FinBERT on news benchmarks, and few-shot GPT-4-class models match a fine-tuned FinBERT. Fine-tuning on in-domain labels gives the largest gains, and the FinBERT authors found fine-tuning only the last layers is enough.

**Keywords by document type** (used as rules or features, not as the tone score itself)

| Document | Keep / add | Treat as neutral or exclude |
|---|---|---|
| Earnings call: remarks | Direction pairs (below). India-specific terms: "tailwinds", "green shoots", "secular", "festive demand", "monsoon", "rural recovery", "calibrated", "prudent", "one-off", "transient", "normalise". | Operator and admin lines ("Good afternoon", "page 3 of 10"); safe-harbour disclaimers |
| Earnings call: answers | Hedges (LM weak modal and uncertainty, plus "difficult to say", "too early", "let's see", "we'll come back", "not in a position to", "we don't give guidance"); counted as an **evasion rate** beside tone | Analysts' questions (already excluded); one-word acknowledgements |
| Press release | Headline KPI direction pairs; "record", "highest ever", "all-time high", "robust", "resilient"; release tone vs fundamentals (the abnormal-tone idea) | "About the company", forward-looking-statements disclaimer, contact blocks |
| Presentation | KPI direction pairs on short bullets ("GNPA 1.24% → 1.06%", "YoY ↑"); "record", "highest ever" | Disclaimers, glossary and definitions slides |
| Quarterly results | Not scored for tone (numbers come from XBRL). Scanned for **event keywords**: "emphasis of matter", "qualified opinion", "material uncertainty related to going concern", "exceptional item", "impairment", "show cause notice", "penalty", "GST demand", "SEBI". These become signals, not tone. | Accounting-policy notes (already excluded when 30+ pages) |

**Direction pairs:** polarity comes from the measure and the direction it moved.
- **Good when up:** revenue, income, NII, margin, EBITDA, order inflow, order book, AUM, disbursements, deposits, CASA, ARPU, subscribers, volumes, realisations, market share, VNB, persistency, collection efficiency.
- **Bad when up:** cost, expenses, NPA, slippages, credit cost, provisions, attrition, debt, leverage, losses, churn, working-capital days, input and freight costs.
- **Up words:** increase, grew, rise, expand, improve, higher, up, record. **Down words:** decline, fall, drop, contract, moderate, soften, compress, lower, down, came down.
- A rule fires only when a sentence holds one pair and none of the existing contrast or hedge words.

**Steps**
1. **An independent reference (needs you, about 15 minutes).** Measuring a Gemini-assisted method against Gemini's own labels is circular. So, for 100 sentences:
   - Gemini labels them again with a different prompt, and FinBERT and the rules are run too;
   - you settle only the sentences where they disagree, expected to be about 30–40;
   - that set is the referee for steps 3–4.
2. **Filter non-opinion text before scoring:** operator and admin lines, page footers, safe-harbour and about-the-company blocks, and questions. These are labelled neutral without FinBERT. Small accuracy gain, cleaner tone.
3. **Direction-pair rules** (table above), generalising the five rules. Write them from sample 1; measure on sample 2. Expected gain 2–3 points.
4. **Route low-confidence sentences to Gemini.** Sentences with FinBERT confidence below 0.70 that no rule matches (about 14%, roughly 45 per company-quarter) go to Gemini in one batched, cached call per company-quarter. On the current sample the ceiling is 80.5% (circular; step 1 gives the honest figure). A cut of 0.80 sends 26% of sentences, with a ceiling of 86%. Cost: about one extra call per company-quarter, roughly 600 for the full 50 × 12, cached on reruns.
5. **Fine-tune FinBERT on our own text (the durable fix).** About 3,000 call and release sentences, none from the test sets, labelled by Gemini in about 60 batched calls. Train the last layers on CPU. Compare with steps 3–4 on the step 6 test set. If it matches them, it replaces step 4's per-run Gemini calls.
6. **Final test on a fresh sample.** 200 new sentences (seed 23) that no step has seen, judged against the step 1 reference.
   - **Target:** ≥ 75% overall and ≥ 75% on management answers.
   - Re-score the pilot and report how tone and the flags change.
7. **New features beside tone** (they don't change accuracy):
   - **evasion rate** in answers, with a flag "answers more hedged than usual";
   - **forward-looking share and tone** from FinBERT-FLS, so outlook and results talk are scored apart;
   - **results-filing event keywords** as signals.

**Recommended order:** 1 → 2 → 3 → 4, then 6. This should clear 75% at little cost. Do 5 if per-run Gemini calls become a cost or speed problem at the full 50-company scale.

**Sources**
- Loughran–McDonald Master Dictionary, https://sraf.nd.edu/loughranmcdonald-master-dictionary/
- Senti-DD, direction-dependent words, https://arxiv.org/abs/2106.05723
- FinBERT, https://arxiv.org/abs/1908.10063
- FinBERT-tone, https://huggingface.co/yiyanghkust/finbert-tone
- FinBERT-FLS, https://huggingface.co/yiyanghkust/finbert-fls
- Financial PhraseBank, https://huggingface.co/datasets/takala/financial_phrasebank
- LLMs on financial sentiment, https://arxiv.org/abs/2506.04574
- Evasive answers in calls, https://news.mccombs.utexas.edu/research/to-detect-evasive-ceos-use-ai/
- Tone management, Huang, Teoh and Zhang (2014), summarised at https://academicnewsletter.sufe.edu.cn/info/415724

**Progress on steps 1–4 (4 December 2026)**
- **Step 1, reference set:** `python scripts/dev/finbert_check.py reference` drew 100 sentences that no earlier sample holds (seed 19), and labelled them three ways: FinBERT with the rules, Gemini with the pipeline's prompt (`gemini`), and Gemini with a second prompt (`gemini_b`). The second prompt has no worked examples and frames the question as an analyst's view of the business, with a short reason. Where all three agree (60 sentences), `label` is filled in. The other **40 rows, marked `review=yes` at the top of `data/quarterly/labels/finbert_reference.csv`, need a person's label.** Rerunning the command fills any Gemini labels a failed call left empty and keeps labels already entered. The two Gemini prompts agree on 89 of 100 sentences.
- **Step 2, non-opinion text** (`sentiment.non_opinion`): questions (not tag questions such as "…, right?"), greetings and operator lines, web and contact lines, and safe-harbour and disclaimer phrases are labelled neutral without FinBERT. Transcript page footers ("Page 8 of 22 … Limited July 30, 2026") are now removed before sentences are split, instead of being glued into the next sentence. The effect on the samples is small, as expected.
- **Step 3, direction pairs** (`config/direction_terms.csv`, `sentiment.direction_pair`): good-when-up and bad-when-up measures, up and down words, and "better" and "worse" words whatever the measure. A move word binds to the measure it precedes (with up to two other words between, as in "higher ECL provisioning") or else to the nearest measure before it in the same clause. The last move after a measure wins ("loan growth moderated" is negative). Sentences are left to FinBERT when:
  - their pairs disagree;
  - they hold a contrast, hedge, negation or comparison word ("than"). An opening "But" or "However" is ignored, because it contrasts with the previous sentence.

  These rules run after the five phrase rules.
- **Step 4, Gemini for unsure sentences** (`sentiment.classify(..., use_llm=True)`): sentences with no rule and FinBERT confidence below 0.70 (`LLM_ROUTE_BELOW`) go to Gemini with the pipeline's prompt, 60 per call, cached. Their weight in net tone is 0.8.
  - The step runs whenever `analyse` runs with Gemini on. It is not used for analysts' questions or 30-page financial statements.
  - Without Gemini, FinBERT's label stays.
  - The method string gains "+ Gemini for low-confidence sentences", and each part records `n_llm_labelled`.
  - `score` in the check script now also reports `with_rules_and_gemini` and accuracy per part.

**Measured so far** (accuracy %, current rules):

| Set | FinBERT alone | + steps 2–3 and phrase rules | + step 4 (Gemini < 0.70) |
|---|---|---|---|
| Sample 1, against Gemini's labels (rules written from it) | 68.0 | 74.5 | 78.5 |
| Held-out sample, against Gemini's labels | 62.0 | 72.0 | 78.0 |
| Reference set, against the second prompt (partly independent) | 63.0 | 65.0 | 69–71 |

- Steps 2–3 add about 1 point on sample 1 and 2 on the held-out sample (direction pairs right on 25 of 29 held-out sentences they decide, against 21 for FinBERT alone).
- Step 4 against the pipeline's own prompt is circular. Against the second prompt it adds about 4–6 points; the two Gemini runs differ by batch, which is why the figure is a range.
- Against the second prompt, the cut-off trade-off on the reference set is:
  - 0.70 sends 18% of sentences and scores 71%;
  - 0.80 sends 22% and scores 72%;
  - 0.90 sends 39% and scores 78%.

  Reaching 75% against an independent judge may need a higher cut-off, or step 5. The reviewed reference set decides.
**Against the reviewed reference set (5 December 2026).** The 40 disputed sentences were labelled by hand; the other 60 are the ones on which all three methods agreed. **Labelling convention (decided 5 December 2026):** a plain movement in a measure counts by its direction, as the labelling guide says. "Our fixed costs are being driven down" is positive, and "production was lower than the previous quarter" is negative. Levels with no movement ("ROE came in at 20.6%"), intentions, mixed sentences and macro-economic statements stay neutral. Nine of the reviewer's neutral labels were changed to follow it; each keeps the original in its `note`. Score: `data/quarterly/labels/finbert_reference_score.json`.

| Method | Accuracy % |
|---|---|
| FinBERT alone | 73 |
| + non-opinion filter, phrase rules, direction pairs | 74 |
| + Gemini below 0.70 confidence (the pipeline as built) | **77–79** |
| + Gemini below 0.80 / 0.90 | 76 / 73 |
| Gemini alone, pipeline prompt / second prompt | 73 / 75 |

- **The target is met on this set.** 79% comes from the live Gemini call in `score`; 77% uses the labels stored when the set was built. The two differ only in how sentences were batched.
- **By part**, with Gemini at 0.70: management answers 83.3%, prepared remarks 76.3%, press releases 75%. Answers were the weakest part on the earlier samples.
- **The 0.70 cut-off stays.** Higher cut-offs score lower, and the two Gemini prompts route equally well.
- **The rules decide 22 sentences:** the non-opinion filter, phrase rules and direction pairs.
- **Caveats:**
  - About ±4 points of noise on 100 sentences.
  - Every method is flattered a little, because the 60 agreed sentences count as right for all of them.
  - Step 6 (200 fresh sentences, seed 23) is the confirming test.
- **Most common remaining error:** positive labels scored negative (8 of 21), often on "lower" or "down" attached to something the direction pairs don't list.
- **Before the relabelling,** with the reviewer's original labels, the same methods scored 71 / 72 / 74.

- **Not done yet:** the pilot's records are still scored with the earlier method. Newly analysed quarters will use steps 2–4, so the method is mixed until the pilot is re-scored (step 6).

### Phase 5 progress (4 December 2026): outputs built

Phase 4's "done when" items are all met. Its open items are optional: accuracy above 75% (Gemini on low-confidence sentences, or fine-tuning), more history, and recalibrating at scale.

**Built**
- **Shared views** (`src/quarterly/views.py`):
  - `summary(record)` gives one flat row per company-quarter: tone, change, gaps, uncertainty, peer rank, comparable growth, flags, share-price return and summary. Quarters without documents still get growth, read from the XBRL figures.
  - `history(symbol, upto, n=8)` and `peers(period)` return those rows for one company and for one quarter.
  - The same rows fill the new `quarterly_tone` table, reloaded with the other quarterly tables.
- **Company report (PDF), new "Quarterly tone" section** (`generate_pdf_report.pg_quarterly_tone`), placed after "Share price":
  - headline figures: latest tone, change, rank and the number of signals in the window;
  - a chart of tone (line) against comparable top-line and core-profit growth (bars), with signal counts;
  - an 8-quarter table;
  - every signal in the window with its first quote;
  - the latest quarter's topics.
- **Sentiment PDF, new "Peers" page** (`generate_sentiment_pdf.pg_peers`): bars for every company's tone that quarter, with the median, plus a table of rank, tone, change, gaps, core-profit growth and signals. The company's own row is highlighted. The text states that the group is the companies analysed, not sector peers.
- **Dashboard, new "Quarterly tone" view:**
  - a company × quarter heat-map, showing tone and signal counts;
  - a quarter slider with a comparison table;
  - a company drill-down: a tone vs growth chart, Gemini's summary, topic cards with quotes, and signals with their evidence.
- **Query agent:**
  - `get_quarterly_sentiment(company, period)`: one quarter's tone, topics, signals with evidence, and tone history;
  - `compare_quarter(period, sector, topic)`: ranks companies by tone, or, given a topic, by its change in score vs the previous quarter, biggest fall first. `sector` accepts a peer group, a sector name, a template or a company.
  - Periods are accepted in any form ("Q2 FY27", "FY2027Q2", "Q2 FY2026-27"). The system prompt now covers quarterly questions.
- **Tests:** `tests/test_quarterly_outputs.py`, 7 tests on invented records and a temporary database: views, the table, both tools including sector and topic filters, and both report pages built.

**Checked on the pilot**
- All 10 company reports and 38 sentiment PDFs were rebuilt without errors. L&T's Quarterly tone section and HDFC Bank's peer page were checked by eye.
- The dashboard view rendered in a browser with no server errors.
- On the real database, `compare_quarter("Q2 FY27", topic="asset quality")` puts Bajaj Finance first (+2 → +1) and HDFC Bank second (+1 → +2).

**Limits**
- The comparison group is the 10 pilot companies across sectors. The design's "Which banks turned more cautious…" question only becomes meaningful once Phase 6 adds bank peers.
- Topic names come from sector packs, so a topic search matches by substring: "margin" finds both "margins" and "net interest margin".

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
