"""Ind AS statement parsing on synthetic statement text (values in the fixtures are invented)."""
import pytest

from src.extraction.financial_extractor import extract_financials_regex
from src.extraction.schema import CompanyYearRecord


def _extract(text, template="corporate", extra=None):
    rec = CompanyYearRecord(company="TESTCO", year=2025, statement_template=template)
    sections = {"financial_statements": text, **(extra or {})}
    extract_financials_regex(sections, "TESTCO", 2025, rec)
    rec.compute_derived()
    return rec


def test_corporate_schedule_iii(fixture_text):
    r = _extract(fixture_text("corporate_consolidated.txt"))
    assert r.basis == "consolidated" and r.reported_unit == "crores" and r.unit == "crores"
    assert r.revenue == 245678
    assert r.other_income == 2045
    assert r.exceptional_items == -1500
    assert r.profit_before_tax == 28623
    assert r.net_income == 21467                 # PAT
    assert r.net_income_owners == 20987          # attributable to owners
    assert r.equity_share_capital == 1353
    assert r.other_equity == 110234
    assert r.total_equity == 114797
    assert r.total_debt == pytest.approx(22450 + 5320)   # non-current + current borrowings
    assert r.depreciation_amortization == 9876   # British spelling "amortisation"
    assert r.operating_cash_flow == 35678
    assert r.capex == 15432
    assert r.eps_basic == pytest.approx(155.11)  # rupees, not converted
    assert r.fy_label == "FY2024-25"


def test_values_between_1000_and_9999_are_kept(fixture_text):
    """4-digit crore amounts must not be mistaken for calendar years."""
    r = _extract(fixture_text("corporate_consolidated.txt"))
    assert r.other_income == 2045 and r.cash_and_equivalents == 8412 and r.interest_expense == 3456


def test_lakh_statements_converted_to_crore(fixture_text):
    text = fixture_text("corporate_consolidated.txt").replace("(₹ in crore)", "(₹ in lakhs)")
    r = _extract(text)
    assert r.reported_unit == "lakhs" and r.unit == "crores"
    assert r.revenue == pytest.approx(2456.78)
    assert r.net_income == pytest.approx(214.67)
    assert r.eps_basic == pytest.approx(155.11)  # per-share values are never scaled


def test_consolidated_primary_standalone_kept_separately(fixture_text):
    cons = fixture_text("corporate_consolidated.txt") * 2          # long enough to be a full statement
    sa = cons.replace("Consolidated", "Standalone").replace("2,45,678", "1,11,111")
    r = _extract(cons, extra={"standalone_financial_statements": sa})
    assert r.basis == "consolidated"
    assert r.revenue == 245678
    assert r.standalone.get("revenue") == 111111


def test_standalone_only_company(fixture_text):
    sa = fixture_text("corporate_consolidated.txt").replace("Consolidated", "Standalone") * 2
    rec = CompanyYearRecord(company="TESTCO", year=2025)
    extract_financials_regex({"standalone_financial_statements": sa}, "TESTCO", 2025, rec)
    assert rec.basis == "standalone" and rec.revenue == 245678


def test_bank_third_schedule(fixture_text):
    r = _extract(fixture_text("bank_consolidated.txt"), template="bank")
    assert r.interest_earned == 305100
    assert r.interest_expended == 166500
    assert r.net_interest_income == 305100 - 166500
    assert r.operating_profit == 305100 + 61400 - 166500 - 109700        # PPOP
    assert r.provisions_contingencies == 23200
    assert r.net_income == 67100
    assert r.advances == 2619800 and r.deposits == 2560400
    assert r.equity_share_capital == 1528 and r.other_equity == 498210


def test_insurer_irdai_lakhs(fixture_text):
    r = _extract(fixture_text("insurer_consolidated.txt"), template="insurer")
    assert r.reported_unit == "lakhs"
    assert r.net_income == pytest.approx(2420)       # 2,42,000 lakh = ₹2,420 crore
    assert r.net_premium == pytest.approx(82855)
    assert r.total_assets == pytest.approx(468900)
