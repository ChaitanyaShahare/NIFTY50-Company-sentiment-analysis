# Benchmark reference data

| File | Content | Verification status |
|---|---|---|
| `rbi_repo_rate.csv` | RBI policy repo rate changes since Oct 2019 (effective = announcement date; RBI states "with immediate effect"). | Each change from 2020 onward was checked against the RBI press release in `source_url`. The first row (5.15% from 4 Oct 2019) is the opening rate in force on 1 Jan 2020 and has no source link in this file. |
| `nifty50_fy_returns.csv` | NIFTY 50 **price** index close on the last trading day of each fiscal year (March). | Closes come from news reports; the official history at niftyindices.com has not been imported yet. Total Returns Index (TRI) values are blank. Replace with official values from https://www.niftyindices.com/reports/historical-data when available. |

Keep these files current: add a row after every RBI MPC decision and after each fiscal year end.
Reports print "n/a" wherever a value is missing; nothing is estimated.
