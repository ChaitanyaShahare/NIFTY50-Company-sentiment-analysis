# Drop folder for quarterly documents

Put one company's documents for the latest quarter here, then run one command to get its sentiment report.

```bash
python scripts/run/run_company_sentiment.py TCS --init    # creates inbox/TCS/ and its three subfolders
# drop the files, then:
python scripts/run/run_company_sentiment.py TCS --check   # what was found, and which quarter it covers
python scripts/run/run_company_sentiment.py TCS           # analyse and write the PDF
```

```
inbox/TCS/
    1_earnings_call/                    earnings-call transcript (PDF or .txt)
    2_press_release_and_presentation/   results press release and/or investor presentation
    3_quarterly_results/                quarterly financial results filing
    _processed/FY2027Q2/                where the files go after a successful run
```

- **One quarter at a time.** The run reads the quarter from the documents themselves ("quarter ended 30 September 2026", "Q2 FY27"). If the documents don't say, use `--quarter FY2027Q2`.
- **Missing documents are fine.** If a company held no call, for example, the other sources carry its weight, and the report marks coverage as partial.
- **Without subfolders.** Files placed directly in `inbox/TCS/` are sorted by name: "transcript" or "concall", "press release", "presentation", and "results".
- **Where the files go.** They are copied to `data/reports/TCS/FY2027Q2_<type>.pdf`, and the originals are moved to `_processed/` (`--keep-inbox` leaves them in place).
- **Output.** The report is written to `data/output/reports/FY2027Q2/TCS_sentiment_FY2027Q2.pdf`, and the analysis is added to the company's quarterly history.

Use only the company's own documents, or those filed with NSE/BSE. Nothing in this folder except this file is committed to git.
