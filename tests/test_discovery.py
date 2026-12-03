"""Source-document discovery and the filings manifest."""
from pathlib import Path

import pytest

from src.common.fiscal import Period
from src.ingestion import discovery
from src.ingestion.fetcher import read_manifest


@pytest.fixture
def reports(tmp_path):
    names = {
        "TCS": ["FY2025_annual_report.pdf", "FY2025_brsr.pdf", "FY2025Q3_earnings_call.pdf",
                "FY2025Q3_press_release.pdf", "FY2025Q3_investor_presentation.pdf",
                "FY2025Q4_quarterly_results.pdf", "FY2026Q1_earnings_call.pdf"],
        "ITC": ["AR_2024-25.pdf", "ITC_Q3FY25_transcript.pdf", "notes.txt"],
    }
    for sym, files in names.items():
        (tmp_path / sym).mkdir()
        for f in files:
            (tmp_path / sym / f).write_bytes(b"%PDF-1.7")
    return tmp_path


def test_quarterly_files_are_never_annual_reports(reports):
    found = [f"{p.parent.name}/{p.name}" for p in discovery.find_annual_reports(reports_dir=reports)]
    assert found == ["ITC/AR_2024-25.pdf", "TCS/FY2025_annual_report.pdf"]
    assert discovery.annual_report_pdf("ITC", 2025, reports_dir=reports).name == "AR_2024-25.pdf"
    assert discovery.annual_report_pdf("TCS", 2026, reports_dir=reports) is None


def test_companion_brsr(reports):
    ar = reports / "TCS" / "FY2025_annual_report.pdf"
    assert discovery.companion_brsr(ar, 2025).name == "FY2025_brsr.pdf"
    assert discovery.companion_brsr(ar, 2024) is None


def test_find_quarterly_documents(reports):
    q3 = discovery.find_quarterly_documents(["TCS"], period=Period(2025, 3), reports_dir=reports)
    assert sorted(p.name for p in q3) == ["FY2025Q3_earnings_call.pdf", "FY2025Q3_investor_presentation.pdf",
                                          "FY2025Q3_press_release.pdf"]
    calls = discovery.find_quarterly_documents(doc_types=["earnings_call"], reports_dir=reports)
    assert [p.name for p in calls] == ["FY2025Q3_earnings_call.pdf", "FY2026Q1_earnings_call.pdf"]
    assert discovery.doc_type_of(Path("FY2025Q4_quarterly_results.pdf")) == "quarterly_results"


MANIFEST = """symbol,fy_end,quarter,doc_type,url,basis,sha256,status,notes
TCS,2025,,annual_report,https://example.invalid/ar.pdf,consolidated,,,
TCS,2025,3,earnings_call,https://example.invalid/q3.pdf,,,,
ITC,2025,3,earnings_call,,,,not_held,no call this quarter
"""


def test_manifest_quarters_and_missing_rows(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text(MANIFEST, encoding="utf-8")
    rows = read_manifest(p)
    assert [(r.symbol, r.period.key, r.filename) for r in rows] == [
        ("TCS", "FY2025", "FY2025_annual_report.pdf"),
        ("TCS", "FY2025Q3", "FY2025Q3_earnings_call.pdf")]
    missing = [r for r in read_manifest(p, include_missing=True) if not r.url]
    assert [(r.symbol, r.status) for r in missing] == [("ITC", "not_held")]


@pytest.mark.parametrize("row", [
    "TCS,2025,,earnings_call,https://example.invalid/x.pdf,,,,",       # quarterly without quarter
    "TCS,2025,3,annual_report,https://example.invalid/x.pdf,,,,",      # annual with quarter
    "TCS,2025,5,earnings_call,https://example.invalid/x.pdf,,,,",      # bad quarter
    "TCS,2025,3,podcast,https://example.invalid/x.pdf,,,,",            # unknown type
])
def test_manifest_rejects_bad_rows(tmp_path, row):
    p = tmp_path / "m.csv"
    p.write_text(MANIFEST.splitlines()[0] + "\n" + row + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        read_manifest(p)


def test_real_manifest_loads():
    assert len(read_manifest()) > 0
