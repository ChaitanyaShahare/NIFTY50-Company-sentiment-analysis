"""Shared fixtures.  Tests run offline: no API keys, no network, no spaCy model needed."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
for p in (ROOT, ROOT / "reports"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


@pytest.fixture
def fixture_text():
    return lambda name: (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def knowledge_db(tmp_path):
    """A small knowledge base: one corporate and one bank, two fiscal years each."""
    from src.analysis.trend_analyzer import run_trend_analysis
    from src.extraction.schema import CompanyYearRecord, IndiaSignal
    from src.knowledge.db_builder import build_knowledge_base

    rec_dir = tmp_path / "records"
    rec_dir.mkdir()
    corp = [(2024, 1000, 100, -2, 140, 50, 800, 0.0), (2025, 1300, 60, -30, 90, 120, 850, 6.0)]
    for yr, rev, pat, exc, pbt, cl, eq, pledge in corp:
        r = CompanyYearRecord(company="RELIANCE", year=yr, revenue=rev, net_income=pat, exceptional_items=exc,
                              profit_before_tax=pbt, contingent_liabilities=cl, total_equity=eq, total_debt=200,
                              promoter_pledge_pct=pledge)
        if yr == 2025:
            r.india_signals.append(IndiaSignal("rating_action", "Credit rating downgrade (ICRA)",
                                               "ICRA revised the outlook to Negative.", "directors_report",
                                               direction="downgrade", agency="ICRA"))
        r.compute_derived()
        (rec_dir / f"RELIANCE_{yr}.json").write_text(json.dumps(r.to_dict()), encoding="utf-8")
    for yr, gnpa, car in [(2024, 1.2, 18.0), (2025, 2.5, 11.0)]:
        r = CompanyYearRecord(company="HDFCBANK", year=yr, statement_template="bank", interest_earned=100,
                              net_income=40, gross_npa_pct=gnpa, capital_adequacy_ratio_pct=car)
        r.compute_derived()
        (rec_dir / f"HDFCBANK_{yr}.json").write_text(json.dumps(r.to_dict()), encoding="utf-8")
    db = tmp_path / "knowledge.db"
    build_knowledge_base(rec_dir, db, verbose=False).close()
    run_trend_analysis(db, verbose=False)
    return db
