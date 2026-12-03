"""Shared CSV helpers and the period columns in the knowledge base."""
import csv
import json

from src.common.io import append_csv, read_json, write_csv, write_json
from src.extraction.schema import CompanyYearRecord
from src.knowledge.db_builder import SCHEMA_VERSION, build_knowledge_base


def test_append_csv_keeps_existing_header(tmp_path):
    p = tmp_path / "x.csv"
    append_csv(p, {"company": "TCS", "year": 2025})
    append_csv(p, {"company": "ITC", "period": "FY2025", "year": 2024})   # new key dropped, order kept
    rows = list(csv.DictReader(open(p, encoding="utf-8")))
    assert list(rows[0]) == ["company", "year"]
    assert rows[1] == {"company": "ITC", "year": "2024"}


def test_write_csv_and_json(tmp_path):
    n = write_csv(tmp_path / "y.csv", [{"year": 2026, "a": 1}, {"year": 2025, "b": 2}],
                  sort_key=lambda r: r["year"])
    rows = list(csv.DictReader(open(tmp_path / "y.csv", encoding="utf-8")))
    assert n == 2 and rows[0] == {"year": "2025", "a": "", "b": "2"}
    write_json(tmp_path / "sub" / "z.json", {"amount": "₹1,234 crore"})
    assert read_json(tmp_path / "sub" / "z.json") == {"amount": "₹1,234 crore"}
    assert "₹" in (tmp_path / "sub" / "z.json").read_text(encoding="utf-8")


def test_knowledge_base_has_period_columns(tmp_path):
    recs = tmp_path / "records"
    recs.mkdir()
    for year, rev in ((2024, 100.0), (2025, 120.0)):
        r = CompanyYearRecord(company="TCS", year=year, revenue=rev)
        (recs / f"TCS_{year}.json").write_text(json.dumps(r.to_dict()), encoding="utf-8")
    conn = build_knowledge_base(recs, tmp_path / "kb.db", verbose=False)
    assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == SCHEMA_VERSION
    rows = conn.execute("SELECT period, period_type, revenue FROM financials ORDER BY year").fetchall()
    assert [tuple(r) for r in rows] == [("FY2024", "annual", 100.0), ("FY2025", "annual", 120.0)]
    for table in ("standalone", "events", "india_signals", "operational_kpis", "nlp_data"):
        cols = {r[1] for r in conn.execute(f"PRAGMA table_xinfo({table})")}
        assert {"period", "period_type"} <= cols, table
