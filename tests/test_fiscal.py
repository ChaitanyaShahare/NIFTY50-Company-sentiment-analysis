from datetime import date

import pytest

from src.common.fiscal import fy_dates, fy_from_filename, fy_label, fy_of, fy_short, header_years, parse_fy


@pytest.mark.parametrize("text,fy", [
    ("Annual Report 2024-25", 2025), ("FY2024-25", 2025), ("2024–2025", 2025), ("FY 2023-24", 2024),
    ("year ended 31st March, 2024", 2024), ("As at 31.03.2025", 2025), ("March 31, 2023", 2023),
    ("FY25", 2025), ("FY2026", 2026), ("31/03/2022", 2022),
])
def test_parse_fy(text, fy):
    assert parse_fy(text) == fy


def test_parse_fy_rejects_non_consecutive_range():
    assert parse_fy("2019-23 strategy") is None


def test_labels_and_dates():
    assert fy_label(2025) == "FY2024-25"
    assert fy_short(2025) == "FY25"
    assert fy_dates(2025) == (date(2024, 4, 1), date(2025, 3, 31))
    assert fy_of(date(2024, 4, 1)) == 2025
    assert fy_of(date(2025, 3, 31)) == 2025


@pytest.mark.parametrize("name,fy", [
    ("FY2025_annual_report", 2025), ("AR_2024-25", 2025), ("FY24", 2024), ("integrated-report-2023", 2023),
])
def test_fy_from_filename(name, fy):
    assert fy_from_filename(name) == fy


@pytest.mark.parametrize("line,years", [
    ("Particulars Note Year ended 31.03.2025 Year ended 31.03.2024", [2025, 2024]),
    ("Particulars 2024-25 2023-24", [2025, 2024]),
    ("As at March 31, 2025 As at March 31, 2024", [2025, 2024]),
])
def test_header_years(line, years):
    assert header_years(line) == years


# ── Quarters ──────────────────────────────────────────────────────────────────

from src.common.fiscal import (Period, parse_period, parse_period_key, period_from_filename,  # noqa: E402
                               period_key, prev_quarter, quarter_dates, quarter_of,
                               quarters_between, same_quarter_last_year)


@pytest.mark.parametrize("text,period", [
    ("Q3 FY25", Period(2025, 3)), ("Q3FY2025", Period(2025, 3)), ("FY2025Q3", Period(2025, 3)),
    ("FY25 Q3", Period(2025, 3)), ("3QFY25", Period(2025, 3)), ("Q3 2024-25", Period(2025, 3)),
    ("Q1 FY27 results", Period(2027, 1)),
    ("Quarter ended 31.12.2024", Period(2025, 3)), ("quarter ended 31 December 2024", Period(2025, 3)),
    ("December 31, 2024", Period(2025, 3)), ("31.12.2024", Period(2025, 3)),
    ("quarter ended June 30, 2026", Period(2027, 1)), ("30th September, 2025 quarter", Period(2026, 2)),
    ("Dec-24 quarter", Period(2025, 3)), ("December 2024 quarter", Period(2025, 3)),
    # March: the quarter only when the text says so
    ("Quarter ended 31.03.2025", Period(2025, 4)), ("Three months ended 31.03.2025", Period(2025, 4)),
    ("31.03.2025", Period(2025)), ("Year ended 31st March, 2025", Period(2025)),
    ("FY2024-25", Period(2025)),
])
def test_parse_period(text, period):
    assert parse_period(text) == period


@pytest.mark.parametrize("text", ["Nine months ended 31.12.2024", "Half year ended 30.09.2024",
                                  "9M FY25 31.12.2024", "random text 123", ""])
def test_parse_period_rejects_ytd_and_noise(text):
    assert parse_period(text) is None


def test_quarter_arithmetic():
    assert quarter_of(date(2024, 11, 5)) == Period(2025, 3)
    assert quarter_of(date(2025, 4, 1)) == Period(2026, 1)
    assert quarter_of(date(2025, 3, 31)) == Period(2025, 4)
    assert quarter_dates(2025, 1) == (date(2024, 4, 1), date(2024, 6, 30))
    assert quarter_dates(2025, 3) == (date(2024, 10, 1), date(2024, 12, 31))
    assert quarter_dates(2025, 4) == (date(2025, 1, 1), date(2025, 3, 31))
    assert prev_quarter(Period(2025, 1)) == Period(2024, 4)
    assert same_quarter_last_year(Period(2025, 3)) == Period(2024, 3)
    assert [p.key for p in quarters_between(Period(2026, 3), Period(2027, 2))] == \
        ["FY2026Q3", "FY2026Q4", "FY2027Q1", "FY2027Q2"]


def test_period_keys_and_labels():
    assert period_key(2025, 3) == "FY2025Q3" and period_key(2025) == "FY2025"
    assert parse_period_key("FY2025Q3") == Period(2025, 3) and parse_period_key("FY2025") == Period(2025)
    assert Period(2025, 3).label == "Q3 FY2024-25" and Period(2025).label == "FY2024-25"
    assert Period(2025, 3).period_type == "quarter" and Period(2025).period_type == "annual"
    with pytest.raises(ValueError):
        parse_period_key("2025Q3")


@pytest.mark.parametrize("name,period", [
    ("FY2025Q3_earnings_call", Period(2025, 3)), ("FY2025Q4_quarterly_results", Period(2025, 4)),
    ("FY2025_annual_report", Period(2025)), ("AR_2024-25", Period(2025)),
    ("Q2FY26-transcript", Period(2026, 2)),
])
def test_period_from_filename(name, period):
    assert period_from_filename(name) == period
