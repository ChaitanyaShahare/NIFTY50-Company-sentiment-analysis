# Data sources

Status legend:
- **verified**: the page or file was loaded and checked when this list was compiled.
- **not reachable**: the request failed from the build environment; check it manually.
- **secondary**: the value comes from a news or third-party source, not the publisher.

## Index constituents

| Source | URL | Use | Status |
|---|---|---|---|
| NSE Indices: NIFTY 50 constituents (CSV) | https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv | Official list: symbol, industry, ISIN | **verified** 2 Dec 2026: all 50 symbols and ISINs match `config/nifty50.csv` (`scripts/run/verify_universe.py`) |
| NSE Indices: index methodology and changes | https://www.niftyindices.com/indices/equity/broad-based-indices/nifty--50 | Rebalancing announcements | reachable (index page) |
| Wikipedia: NIFTY 50 | https://en.wikipedia.org/wiki/NIFTY_50 | Cross-check of the September 2026 constituents (BSE added, Wipro removed) | secondary, verified |

`config/nifty50.csv` uses the NSE industry labels and ISINs from the official CSV. Company names follow the legal names; NSE abbreviates a few, e.g. "Oil & Natural Gas Corporation Ltd."

## Filings

| Source | URL | Use |
|---|---|---|
| NSE: corporate filings, annual reports | https://www.nseindia.com/companies-listing/corporate-filings-annual-reports | Annual reports and BRSRs filed under SEBI LODR Reg 34 |
| BSE: corporate announcements | https://www.bseindia.com/corporates/ann.html | Annual reports, results, Reg 30 disclosures, rating letters |
| NSE: shareholding pattern | https://www.nseindia.com/companies-listing/corporate-filings-shareholding-pattern | Promoter pledge / encumbrance (cross-check) |
| Company investor-relations pages | listed per row in `config/filings_manifest.csv` (`notes` column) | Direct PDF links |

The NSE, BSE and shareholding pages above responded when checked on 2 December 2026. The pipeline does not crawl NSE or BSE; their pages are dynamic and rate-limited. Only the direct URLs in `config/filings_manifest.csv` are downloaded, with a 3-second gap between requests. Pilot investor-relations pages that were loaded to find PDF links:

| Company | IR page |
|---|---|
| RELIANCE | https://www.ril.com/investors/financial-reporting |
| HDFCBANK | https://www.hdfc.bank.in/about-us/investor-relations/annual-report |
| SBILIFE | https://www.sbilife.co.in/en/about-us/investor-relations |
| SUNPHARMA | https://sunpharma.com/investors-annual-reports-presentations/ |
| BHARTIARTL | https://www.airtel.in/about-bharti/equity/results/annual-results |
| TATASTEEL | https://www.tatasteel.com/investors/integrated-reportannual-report/ |

The other pilot rows (TCS, BAJFINANCE, ITC, LT) point to PDF hosts on the companies' own domains. Companies move files when they redesign their sites, so a failed download usually means the URL needs refreshing from the IR page.

## Accounting and disclosure rules

| Rule | URL |
|---|---|
| Companies (Indian Accounting Standards) Rules, 2015 — Ind AS (MCA) | https://www.mca.gov.in/content/mca/global/en/acts-rules/ebooks/accounting-standards.html |
| Companies Act 2013, Schedule III (Divisions I–III) | https://www.mca.gov.in/content/mca/global/en/acts-rules/ebooks/acts.html |
| SEBI (LODR) Regulations, 2015 — Reg 30 (disclosures), 33 (results), 34 (annual report) | https://www.sebi.gov.in/legal/regulations/ |
| SEBI circular on BRSR (10 May 2021) and BRSR Core (12 Jul 2023) | https://www.sebi.gov.in/legal/circulars/ |
| SEBI (SAST) Regulations, 2011 — Reg 31 (encumbrance of promoter shares) | https://www.sebi.gov.in/legal/regulations/ |
| Banking Regulation Act 1949, Third Schedule (bank formats) | https://www.rbi.org.in/ |
| IRDAI (Actuarial, Finance and Investment Functions of Insurers) Regulations, 2024 (insurer formats) | https://irdai.gov.in/ |

The rule URLs above point to the publishers' index pages; look up the specific circular there. Deep links on these sites change often, so they are not pinned here. The MCA and SEBI pages returned HTTP 403 to scripted requests (bot protection), so they were not loaded; open them in a browser. The RBI and IRDAI pages responded.

## Benchmarks (`config/benchmarks/`)

| File | Source | Status |
|---|---|---|
| `rbi_repo_rate.csv` | RBI monetary policy press releases (`https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=…`, one URL per row) | verified for every change from March 2020 to October 2026. The opening row (5.15% from Oct 2019) has no link. |
| `nifty50_fy_returns.csv` | NIFTY 50 closes on the last trading day of each fiscal year, from news reports (one URL per row) | **secondary**. Replace with https://www.niftyindices.com/reports/historical-data when reachable. Total Return Index (TRI) values are blank. |

## Rating agencies (for manual cross-checks)

The pipeline reads rating actions from the annual report text only. To confirm an action, use the agency's rating rationale pages (all four sites responded on 2 December 2026):

| Agency | URL |
|---|---|
| CRISIL Ratings | https://www.crisilratings.com/ |
| ICRA | https://www.icra.in/ |
| CARE Ratings | https://www.careratings.com/ |
| India Ratings & Research | https://www.indiaratings.co.in/ |

## Not verified online

- The MCA and SEBI rule pages (HTTP 403 to scripted requests).
- NIFTY 50 Total Return Index history (left blank). Fiscal-year closes are from news reports, not the index provider.
- Whether NESTLEIND's recent annual reports cover 12-month April–March periods. Check each report's period before comparing years.
