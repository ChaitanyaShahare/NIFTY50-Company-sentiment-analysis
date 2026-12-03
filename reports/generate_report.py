"""
Self-contained HTML report covering every NIFTY 50 company in the knowledge base:
key metrics (₹ crore, consolidated), governance & regulatory signals, and the
trigger-year analyses produced by the agent workflow.

    python reports/generate_report.py            # -> data/output/report.html
    python reports/generate_report.py --open     # also open it in the browser
"""
from __future__ import annotations

import argparse
import sys
import webbrowser
from datetime import datetime
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import report_data as rd  # noqa: E402
from report_data import config, fv, fy_label, kind_of, num  # noqa: E402

from src.common.redact import redact_names  # noqa: E402

OUT_FILE = config.OUTPUT_DIR / "report.html"

METRICS = {
    "corporate": [("revenue", "Revenue from operations"), ("ebitda", "EBITDA"), ("exceptional_items", "Exceptional items"),
                  ("net_income", "PAT"), ("operating_cash_flow", "Operating cash flow"), ("total_debt", "Borrowings"),
                  ("contingent_liabilities", "Contingent liabilities"), ("net_margin_pct", "Net margin %")],
    "nbfc": [("net_interest_income", "NII"), ("net_income", "PAT"), ("advances", "Loans"), ("aum", "AUM"),
             ("gross_npa_pct", "Gross Stage 3 / GNPA %"), ("capital_adequacy_ratio_pct", "CRAR %")],
    "bank": [("net_interest_income", "NII"), ("operating_profit", "PPOP"), ("net_income", "PAT"),
             ("advances", "Advances"), ("deposits", "Deposits"), ("gross_npa_pct", "GNPA %"),
             ("net_npa_pct", "NNPA %"), ("capital_adequacy_ratio_pct", "CRAR %"), ("casa_ratio_pct", "CASA %")],
    "insurer": [("gross_written_premium", "Gross written premium"), ("net_premium", "Net premium"),
                ("net_income", "PAT"), ("vnb_margin_pct", "VNB margin %"), ("solvency_ratio", "Solvency (x)")],
}
CLASS_BADGE = {"directly_supported": ("green", "Confirmed"), "possible": ("amber", "Possible"),
               "insufficient_evidence": ("grey", "No evidence")}

CSS = """
body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;margin:0;background:#f8fafc;color:#1e293b}
header{background:#0b1220;color:#fff;padding:32px 40px}header h1{margin:0 0 6px;font-size:26px}
header .sub{color:#94a3b8}main{max-width:1100px;margin:0 auto;padding:24px}
.stats{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}.card{background:#fff;border:1px solid #e2e8f0;
border-radius:8px;padding:12px 16px;min-width:150px}.card .n{font-size:22px;font-weight:700}.card .l{color:#64748b;font-size:12px}
h2.sector{margin:32px 0 8px;border-bottom:2px solid #1b4fbe;padding-bottom:4px}
details.co{background:#fff;border:1px solid #e2e8f0;border-radius:8px;margin:10px 0;padding:10px 16px}
details.co summary{cursor:pointer;font-weight:600}.meta{color:#64748b;font-weight:400;font-size:13px}
table{border-collapse:collapse;width:100%;margin:10px 0;font-size:12.5px}th{background:#1b4fbe;color:#fff;
padding:5px 8px;text-align:right}th:first-child,td:first-child{text-align:left}td{padding:4px 8px;
border-bottom:1px solid #e2e8f0;text-align:right}td.neg{color:#dc2626}tr.trig td{background:#fefce8}
.badge{border-radius:10px;padding:1px 8px;font-size:11px;color:#fff}.green{background:#16a34a}
.amber{background:#d97706}.grey{background:#64748b}.red{background:#dc2626}
.sig td{text-align:left;vertical-align:top}.ev{color:#475569;font-style:italic}.na{color:#94a3b8}
blockquote{border-left:3px solid #cbd5e1;margin:6px 0;padding:2px 10px;color:#475569;font-style:italic}
footer{color:#64748b;font-size:12px;text-align:center;padding:24px}
"""


def _cell(v, field) -> str:
    if v is None:
        return "<td class='na'>—</td>"
    cls = " class='neg'" if v < 0 else ""
    return f"<td{cls}>{escape(fv(v, kind_of(field)))}</td>"


def _clean(text) -> str:
    return escape(redact_names(str(text or ""), use_spacy=False))


def metrics_html(co, co_data, trig_set) -> str:
    years = sorted(co_data)
    head = "".join(f"<th>{fy_label(y)}</th>" for y in years)
    rows = []
    for field, label in METRICS.get(co.template, METRICS["corporate"]):
        vals = [num(co_data[y], field) for y in years]
        if all(v is None for v in vals):
            continue
        rows.append(f"<tr><td>{escape(label)}</td>" + "".join(_cell(v, field) for v in vals) + "</tr>")
    note = "".join(f"<col{' style=background:#fefce8' if y in trig_set else ''}>" for y in years)
    return (f"<table><colgroup><col>{note}</colgroup><tr><th>₹ crore unless stated</th>{head}</tr>"
            + "".join(rows) + "</table>") if rows else "<p class='na'>No metrics extracted.</p>"


def signals_html(signals) -> str:
    if not signals:
        return ""
    rows = "".join(
        f"<tr><td>{fy_label(int(s['year']))}</td><td>{escape(s['signal_type'].replace('_', ' '))}</td>"
        f"<td>{_clean(s.get('description'))}</td>"
        f"<td>{escape(fv(s['amount_cr'])) if s.get('amount_cr') is not None else ''}</td>"
        f"<td class='ev'>{_clean(s.get('evidence'))[:300]}</td></tr>" for s in signals)
    return ("<h4>Governance &amp; regulatory signals</h4><table class='sig'><tr><th>FY</th><th>Signal</th>"
            f"<th>Detail</th><th>Amount</th><th>Evidence</th></tr>{rows}</table>")


def trigger_html(co, trig) -> str:
    out = rd.load_agent_output(co.symbol, trig["year"])
    reasons = "; ".join(escape(r) for r in trig["reasons"])
    parts = [f"<h4>{fy_label(trig['year'])} — {reasons}</h4>"]
    if not out:
        parts.append("<p class='na'>Agent analysis not run for this year.</p>")
        return "".join(parts)
    if out.get("final_summary"):
        parts.append(f"<p>{_clean(out['final_summary'])}</p>")
    for exp in out.get("trigger_explanations", []):
        color, label = CLASS_BADGE.get(exp.get("classification"), ("grey", exp.get("classification", "")))
        text = exp.get("narrative") or exp.get("direct_cause", "")
        parts.append(f"<p><b>{_clean(exp.get('change'))}</b> <span class='badge {color}'>{escape(label)}</span>"
                     f"<br>{_clean(text)}</p>")
        if exp.get("quote"):
            parts.append(f"<blockquote>{_clean(exp['quote'])}</blockquote>")
    for r in out.get("risk_flags", []):
        parts.append(f"<p><span class='badge red'>{escape(r.get('severity', ''))}</span> "
                     f"<b>{_clean(r.get('title'))}</b> — {_clean(r.get('evidence'))}</p>")
    return "".join(parts)


def company_html(co, co_data, trigs, signals) -> str:
    trig_set = {t["year"] for t in trigs}
    years = sorted(co_data)
    span = f"{fy_label(years[0])} – {fy_label(years[-1])}" if years else "no data"
    body = [metrics_html(co, co_data, trig_set) if co_data else "<p class='na'>No records.</p>",
            signals_html(signals)]
    body += [trigger_html(co, t) for t in trigs]
    note = f" · <i>{escape(co.notes)}</i>" if co.notes else ""
    return (f"<details class='co'><summary>{escape(co.name)} <span class='meta'>NSE: {co.symbol} · {span} · "
            f"{len(trigs)} trigger year(s){note}</span></summary>{''.join(body)}</details>")


def build_html() -> str:
    fin = rd.load_financials()
    triggers = rd.load_triggers()
    signals = rd.load_signals()
    universe = config.load_universe()
    by_sector: dict = {}
    for co in universe.values():
        by_sector.setdefault(co.sector, []).append(co)
    sections = []
    for sector in sorted(by_sector):
        cos = sorted(by_sector[sector], key=lambda c: c.symbol)
        sections.append(f"<h2 class='sector'>{escape(sector)}</h2>" + "".join(
            company_html(c, fin.get(c.symbol, {}), triggers.get(c.symbol, []), signals.get(c.symbol, []))
            for c in cos))
    n_records = sum(len(v) for v in fin.values())
    n_trig = sum(len(v) for v in triggers.values())
    n_sig = sum(len(v) for v in signals.values())
    lo, hi = config.DEFAULT_FY_RANGE
    stats = "".join(f"<div class='card'><div class='n'>{n}</div><div class='l'>{escape(l)}</div></div>" for n, l in (
        (len(universe), "NIFTY 50 constituents configured"), (len(fin), "companies with data"),
        (n_records, "company-years extracted"), (n_trig, "trigger years"), (n_sig, "governance signals")))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="author" content="Project maintainers">
<title>NIFTY 50 annual report analysis</title><style>{CSS}</style></head><body>
<header><h1>NIFTY 50 annual report analysis</h1>
<div class="sub">Annual reports &amp; BRSRs · Ind AS consolidated · ₹ crore · {fy_label(lo)} – {fy_label(hi)}</div>
<div class="sub">Generated {datetime.now():%d %B %Y}</div></header>
<main><div class="stats">{stats}</div>{''.join(sections)}</main>
<footer>Source: annual reports and BRSRs filed with NSE/BSE. Individuals are not named. Analysis only — not
investment advice.</footer></body></html>"""


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--open", action="store_true", help="open the report in the default browser")
    args = ap.parse_args(argv)
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(build_html(), encoding="utf-8")
    print(f"Report written to {OUT_FILE}")
    if args.open:
        webbrowser.open(OUT_FILE.resolve().as_uri())


if __name__ == "__main__":
    main()
