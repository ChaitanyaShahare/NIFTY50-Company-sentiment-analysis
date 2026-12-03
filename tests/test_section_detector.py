import pytest

from src.ingestion.section_detector import classify_heading, split_into_sections


@pytest.mark.parametrize("heading,section", [
    ("Management Discussion and Analysis", "mda"),
    ("MANAGEMENT DISCUSSION & ANALYSIS", "mda"),
    ("Board's Report", "directors_report"),
    ("Directors' Report", "directors_report"),
    ("Report on Corporate Governance", "corporate_governance"),
    ("Business Responsibility and Sustainability Report", "brsr"),
    ("Independent Auditor's Report", "auditor_report"),
])
def test_indian_headings(heading, section):
    assert classify_heading(heading)[0] == section


@pytest.mark.parametrize("heading,section,basis", [
    ("Standalone Balance Sheet as at 31st March, 2025", "standalone_financial_statements", "standalone"),
    ("Consolidated Statement of Profit and Loss for the year ended 31st March, 2025",
     "financial_statements", "consolidated"),
    ("Notes to the Consolidated Financial Statements", "notes_to_financial_statements", "consolidated"),
    ("Notes to Standalone Financial Statements", "standalone_notes", "standalone"),
])
def test_statement_basis(heading, section, basis):
    assert classify_heading(heading) == (section, basis)


def test_us_item_headings_not_recognised():
    assert classify_heading("Item 7. Management's Discussion")[0] is None


def test_standalone_and_consolidated_not_merged():
    pages = [
        {"page_num": 1, "text": "Board's Report\nYour Directors present the annual report.\n" * 3},
        {"page_num": 2, "text": "Standalone Balance Sheet as at 31st March, 2025\nTotal assets 100 90\n"},
        {"page_num": 3, "text": "Consolidated Balance Sheet as at 31st March, 2025\nTotal assets 200 180\n"},
    ]
    s = split_into_sections(pages)
    assert s["standalone_financial_statements"]["pages"] == [2]
    assert s["financial_statements"]["pages"] == [3]
    assert "200" not in s["standalone_financial_statements"]["text"]
