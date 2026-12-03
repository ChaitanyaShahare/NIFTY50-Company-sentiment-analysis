"""
Regressions from the pilot run on real annual reports (FY2022-23 to FY2025-26).
Each test reproduces, with invented numbers, a layout that made extraction
read the wrong value before the statement locator existed.
"""
import pytest

from src.common.units import detect_unit
from src.extraction.financial_extractor import _numbers, extract_financials_regex
from src.extraction.schema import CompanyYearRecord
from src.extraction.statement_locator import locate, split_pages
from src.ingestion.text_cleaner import repair_glyphs

FILLER = "\n".join(f"Paragraph {i} of the Directors' Report discusses strategy and outlook." for i in range(20))

TEN_YEAR = """Financial Highlights - Ten Year Summary
(₹ in crore)
Revenue from operations 9,000 8,000 7,000 6,000 5,000 4,000 3,000 2,000
Profit before tax 900 800 700 600 500 400 300 200
Profit for the year 700 600 500 400 300 200 100 50
Total income 9,100 8,100 7,100 6,100 5,100 4,100 3,100 2,100
Total assets 20,000 19,000 18,000 17,000 16,000 15,000 14,000 13,000
"""

CONS_BS = """Consolidated Balance Sheet
as at 31st March, 2025
(₹ in crore)
Particulars Note As at 31.03.2025 As at 31.03.2024
Property, plant and equipment 3 40,000 38,000
Trade receivables 9 5,000 4,500
Cash and cash equivalents 10 1,200 1,100
Total assets 60,000 55,000
Equity share capital 14 1,000 1,000
Other equity 15 39,000 35,000
Total equity 40,000 36,000
Borrowings 16 8,000 9,000
Total liabilities 20,000 19,000
"""

CONS_PL = """Consolidated Statement of Profit and Loss
for the year ended 31st March, 2025
(₹ in crore)
Particulars Note 2024-25 2023-24
I Revenue from operations 22 50,000.50 45,000.25
II Other income 23 1,000 900
III Total income (I+II) 51,000.50 45,900.25
Finance costs 25 300 350
Depreciation and amortisation expense 3 2,000 1,900
VI Profit before tax (IV-V) 8,000 7,000
Total tax expense 2,000 1,800
Profit After Tax 5,900 5,100
Share of profit of associates and joint ventures 100 100
XV Profit for the year (X+XIV) 6,000 5,200
Earnings per equity share - Basic 60.00 52.00
"""

CONS_CF = """Consolidated Statement of Cash Flows
for the year ended 31st March, 2025
(₹ in crore)
A. Cash flow from operating activities
Profit before tax 8,000 7,000
Adjustments for: depreciation 2,000 1,900
Income taxes paid (1,800) (1,700)
Net cash from operating activities 9,500 8,700
Net cash used in investing activities (4,000) (3,500)
Net cash used in financing activities (3,000) (2,800)
Net increase in cash and cash equivalents 2,500 2,400
Cash and cash equivalents at the end of the year 1,200 1,100
"""

SUBSIDIARY_PL = """Annexure A - Retail Subsidiary Limited
Consolidated Statement of Profit and Loss
for the year ended 31st March, 2025
(₹ in crore)
Revenue from operations 3,00,000 2,80,000
Other income 1,000 900
Total income 3,01,000 2,80,900
Finance costs 800 700
Profit before tax 12,000 11,000
Total tax expense 3,000 2,800
Profit for the year 9,000 8,200
"""
SUBSIDIARY_BS = SUBSIDIARY_PL.replace("Consolidated Statement of Profit and Loss", "Consolidated Balance Sheet") \
    .replace("Revenue from operations", "Total assets").replace("Profit for the year", "Total equity") \
    .replace("Other income", "Borrowings").replace("Finance costs", "Trade payables") \
    .replace("Profit before tax", "Other equity").replace("Total tax expense", "Equity share capital")

MDA_PROSE = """Management Discussion and Analysis
B. Profit and Loss Account (Shareholders' Account) and the Balance Sheet are discussed below in words, not tables.
The surplus in the Revenue Account rose to ₹ 27.92 billion and total income from investment rose to ₹ 317.2 billion.
Revenue from operations grew 12% to ₹ 50,000 crore on higher volumes in the retail business this year.
Profit for the year rose to ₹ 6,000 crore while total assets reached ₹ 60,000 crore at year end overall.
Borrowings fell to ₹ 8,000 crore as the company repaid debt from strong cash flows during the year.
""" + FILLER


def _book(*pages):
    text = "\f".join(pages)
    offsets, pos = [], 0
    for i, p in enumerate(pages):
        offsets.append({"page_num": i + 1, "offset": pos})
        pos += len(p) + 1
    return split_pages(text, offsets)


def _extract(pages, template="corporate"):
    rec = CompanyYearRecord(company="TESTCO", year=2025, statement_template=template)
    extract_financials_regex({}, "TESTCO", 2025, rec, pages=pages)
    return rec


def test_locator_prefers_statements_over_ten_year_summary_and_subsidiary_annexure():
    pages = _book(FILLER, TEN_YEAR, MDA_PROSE, CONS_BS, CONS_PL, CONS_CF, FILLER, SUBSIDIARY_BS, SUBSIDIARY_PL)
    found = locate(pages)["consolidated"]
    assert found.pages["bs"] == [3] and found.pages["pl"] == [4] and found.pages["cf"] == [5]


def test_profit_for_the_year_wins_over_profit_after_tax_and_roman_enumerators():
    rec = _extract(_book(FILLER, TEN_YEAR, CONS_BS, CONS_PL, CONS_CF, SUBSIDIARY_BS, SUBSIDIARY_PL))
    assert rec.basis == "consolidated"
    assert rec.revenue == pytest.approx(50000.50)       # "I Revenue from operations"
    assert rec.net_income == pytest.approx(6000)       # not "Profit After Tax 5,900", not the summary's 700
    assert rec.total_income == pytest.approx(51000.50)  # "(I+II)" formula reference ignored
    assert rec.total_assets == pytest.approx(60000)
    assert rec.operating_cash_flow == pytest.approx(9500)


def test_two_page_spread_with_balance_sheet_and_pl_side_by_side():
    spread = """Consolidated Balance Sheet Consolidated Statement of Profit and Loss
(All amounts are in millions of Indian Rupee) (All amounts are in millions of Indian Rupee)
Notes March 31, 2025 March 31, 2024 Notes March 31, 2025 March 31, 2024
Non-current assets Revenue from operations 24 1,729,852 1,499,824
Property, plant and equipment 5 1,432,724 1,066,121 Other income 25 15,737 14,354
Trade receivables 14 74,557 47,277 Finance costs 31 217,539 226,477
Cash and cash equivalents 15 61,056 69,155 Profit before tax 383,985 126,790
Total assets 5,143,604 4,445,310 Profit for the year 374,813 85,584
Borrowings 18 1,200,000 1,300,000 Current tax 12 41,121 41,498
Total equity and liabilities 5,143,604 4,445,310
"""
    cf = CONS_CF.replace("(₹ in crore)", "(All amounts are in millions of Indian Rupee)")
    rec = _extract(_book(FILLER, spread, cf))
    assert rec.reported_unit == "millions"
    assert rec.revenue == pytest.approx(172985.2)      # ₹ 1,729,852 million = ₹ 1,72,985.2 crore
    assert rec.net_income == pytest.approx(37481.3)
    assert rec.total_assets == pytest.approx(514360.4)


def test_prose_mentioning_statements_is_not_a_statement_page():
    pages = _book(MDA_PROSE, CONS_BS, CONS_PL, CONS_CF)
    found = locate(pages)["consolidated"]
    assert 0 not in found.page_text


def test_continuation_page_is_included():
    pl_1 = CONS_PL.split("Total tax expense")[0]
    pl_2 = "Consolidated Statement of Profit and Loss (contd.)\nTotal tax expense 2,000 1,800\n" \
           "Profit for the year 6,000 5,200\nOther comprehensive income 50 40\nTotal comprehensive income for the year 6,050 5,240\n" \
           "Earnings per equity share - Basic 60.00 52.00\n"
    rec = _extract(_book(CONS_BS, pl_1, pl_2, CONS_CF))
    assert rec.net_income == pytest.approx(6000)


def test_pdf_text_quirks():
    # broken-font "4", control characters as spaces, split words and digits
    assert repair_glyphs("Revenue from operations 12 2,55,32ϰ 2,ϰ0,893") == "Revenue from operations 12 2,55,324 2,40,893"
    assert repair_glyphs("Profit for the year (cid:1008)8,797") == "Profit for the year 48,797"
    assert repair_glyphs("Profit\x07after\x07tax 19,332.36") == "Profit after tax 19,332.36"
    assert _numbers("TOTAL ASSETS 1,82,37 2 1,59,629") == [182372.0, 159629.0]
    assert _numbers("IX Profit for the year (VII - VIII) 18753.31 15057.83")[-2:] == [18753.31, 15057.83]
    pl = CONS_PL.replace("XV Profit for the year (X+XIV) 6,000 5,200", "PROFIT FOR THE Y EAR 6,000 5,200") \
                .replace("Profit After Tax", "Profit\x07After\x07Tax")
    rec = _extract(_book(CONS_BS, repair_glyphs(pl), CONS_CF))
    assert rec.net_income == pytest.approx(6000)


def test_more_pdf_text_quirks():
    from src.extraction.financial_extractor import CORPORATE_LABELS, _normalise_label_text, _search_text
    # CID-coded digits 0-9 (cid 1004-1013), resolved inside runs
    assert repair_glyphs("activities (4(cid:1011),43(cid:1012)) (4(cid:1012),(cid:1009)3(cid:1010))") \
        == "activities (47,438) (48,536)"
    assert repair_glyphs("(cid:1081) word") == "(cid:1081) word"        # non-digit CIDs untouched
    # ALL-CAPS line with words split anywhere
    line = _normalise_label_text("PROFIT FOR TH E Y EAR 49,454 48,7 97")
    assert _search_text(line, CORPORATE_LABELS["net_income"])[0] == 49454
    # several note references before the amount; "Tax expense:" header row skipped
    assert _search_text("Total tax expense (VIII) 49, 50 & 35,543.6 27,720.3",
                        CORPORATE_LABELS["tax_expense"])[0] == pytest.approx(35543.6)
    assert _search_text("Tax expense: 12 F193\nTotal tax expense 5,239.09 3,762.57",
                        CORPORATE_LABELS["tax_expense"])[0] == pytest.approx(5239.09)


@pytest.mark.parametrize("header,unit", [
    ("(` in ‘000)", "thousands"),
    ("(` in Lakhs)", "lakhs"),
    ("(C in crore)", "crores"),
    ("Notes: (I in crore)", "crores"),
    ("(` in Lakhs) ... a sum of ` 2.54 billion was transferred", "lakhs"),   # earliest declaration wins
])
def test_rupee_glyph_unit_headers(header, unit):
    assert detect_unit(header) == unit


def test_owners_share_with_wrong_sign_is_dropped():
    pl = CONS_PL + "Profit for the year attributable to:\nOwners of the Company (2,810) 4,526\n"
    rec = _extract(_book(CONS_BS, pl, CONS_CF))
    assert rec.net_income == pytest.approx(6000)
    assert rec.net_income_owners is None


def test_llm_guard(monkeypatch):
    from src.common import llm_guard
    monkeypatch.setattr(llm_guard, "_disabled_reason", None)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("FINSENT_USE_LLM", "0")
    assert not llm_guard.gemini_enabled()
    monkeypatch.setenv("FINSENT_USE_LLM", "1")
    assert llm_guard.gemini_enabled()
    assert llm_guard.note_error(RuntimeError("404 NOT_FOUND models/x is not found"), "x")
    assert not llm_guard.gemini_enabled()
