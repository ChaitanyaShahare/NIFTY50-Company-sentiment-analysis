"""
Read-only data-quality audit of the knowledge base.

Checks, per company-year:
  * core metrics missing for the company's statement template
  * arithmetic validation flags recorded at extraction time
  * implausible values (margins, NPA/CRAR ranges, non-positive revenue)
  * likely unit errors: a monetary value jumping or falling ~100x YoY
    (lakh vs crore) or ~10x (₹ million vs crore)
  * cash-flow sections all missing while the P&L is present

    python scripts/dev/audit_data.py            # all companies
    python scripts/dev/audit_data.py TCS SBIN   # specific symbols
"""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.common.fiscal import fy_label  # noqa: E402
from src.extraction.schema import CompanyYearRecord  # noqa: E402

RANGES = {
    "net_margin_pct": (-200, 100), "operating_margin_pct": (-200, 100), "gross_margin_pct": (-100, 100),
    "gross_npa_pct": (0, 30), "net_npa_pct": (0, 20), "capital_adequacy_ratio_pct": (5, 60),
    "casa_ratio_pct": (0, 100), "solvency_ratio": (0.5, 10), "promoter_pledge_pct": (0, 100),
}
SCALE_FIELDS = ("revenue", "net_income", "total_assets", "total_equity", "advances", "deposits", "net_premium")


def audit(symbols=None) -> int:
    if not config.DB_PATH.exists():
        print(f"No knowledge base at {config.DB_PATH}")
        return 0
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT * FROM financials ORDER BY company, year")]
    conn.close()
    if symbols:
        rows = [r for r in rows if r["company"] in symbols]

    issues = 0
    prev = {}
    for r in rows:
        sym, yr = r["company"], int(r["year"])
        tmpl = r.get("statement_template") or config.template_for(sym)
        rec = CompanyYearRecord(company=sym, year=yr)
        rec.statement_template = tmpl
        out = []
        missing = [m for m in rec.core_metrics() if r.get(m) is None]
        if missing:
            out.append(f"missing core ({tmpl}): {', '.join(missing)}")
        try:
            out += [f"validation: {f}" for f in json.loads(r.get("validation_flags") or "[]")]
        except ValueError:
            pass
        for field, (lo, hi) in RANGES.items():
            v = r.get(field)
            if v is not None and not lo <= v <= hi:
                out.append(f"{field}={v:.2f} outside [{lo}, {hi}]")
        if r.get("revenue") is not None and r["revenue"] <= 0 and tmpl == "corporate":
            out.append(f"revenue={r['revenue']} is not positive")
        p = prev.get(sym)
        if p and int(p["year"]) == yr - 1:
            for field in SCALE_FIELDS:
                a, b = p.get(field), r.get(field)
                if a and b and a > 0 and b > 0:
                    ratio = b / a
                    if ratio > 8 or ratio < 1 / 8:
                        out.append(f"{field} changed {ratio:.1f}x YoY — check the unit (lakh/million vs crore)")
        if tmpl == "corporate" and r.get("revenue") is not None and all(
                r.get(k) is None for k in ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow")):
            out.append("cash-flow statement not extracted")
        prev[sym] = r
        if out:
            issues += len(out)
            print(f"{sym} {fy_label(yr)}")
            for line in out:
                print(f"    - {line}")
    print(f"\n{len(rows)} company-years audited, {issues} issue(s)")
    return issues


if __name__ == "__main__":
    audit([a.upper() for a in sys.argv[1:]] or None)
