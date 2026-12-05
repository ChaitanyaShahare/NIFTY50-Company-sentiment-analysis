"""Quarterly figures from XBRL: synthetic instances only (invented numbers, no real filings)."""
from datetime import date
from pathlib import Path

import pytest

from src import config
from src.common.fiscal import Period, quarter_dates
from src.extraction.quarterly_results import parse_xbrl, quarter_context, taxonomy_of, _contexts
from src.ingestion.fetcher import ManifestRow, _looks_right, _row
from src.quarterly import financials as fin
from src.quarterly import sentiment_step as ss

NS = ('xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:link="http://www.xbrl.org/2003/linkbase" '
      'xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
      'xmlns:in-capmkt="http://www.sebi.gov.in/xbrl/2025-05-31/in-capmkt"')


def instance(period: Period, facts: dict, basis: str = "Consolidated", ytd: dict = None,
             segment: dict = None) -> str:
    """An NSE-style instance: OneD (quarter), FourD (year to date), OneI (instant), plus a segment context."""
    start, end = quarter_dates(period.fy_end, period.quarter)
    fy_start = date(period.fy_end - 1, 4, 1)
    ctx = f"""
<xbrli:context id="OneD"><xbrli:entity><xbrli:identifier scheme="http://www.nseindia.com">X</xbrli:identifier>
</xbrli:entity><xbrli:period><xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>
</xbrli:period></xbrli:context>
<xbrli:context id="FourD"><xbrli:entity><xbrli:identifier scheme="http://www.nseindia.com">X</xbrli:identifier>
</xbrli:entity><xbrli:period><xbrli:startDate>{fy_start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>
</xbrli:period></xbrli:context>
<xbrli:context id="OneI"><xbrli:entity><xbrli:identifier scheme="http://www.nseindia.com">X</xbrli:identifier>
</xbrli:entity><xbrli:period><xbrli:instant>{end}</xbrli:instant></xbrli:period></xbrli:context>
<xbrli:context id="Seg1D"><xbrli:entity><xbrli:identifier scheme="http://www.nseindia.com">X</xbrli:identifier>
<xbrli:segment><xbrldi:explicitMember dimension="in-capmkt:SegmentsAxis">in-capmkt:Seg1</xbrldi:explicitMember>
</xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>{start}</xbrli:startDate>
<xbrli:endDate>{end}</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
<xbrli:unit id="pure"><xbrli:measure>xbrli:pure</xbrli:measure></xbrli:unit>"""
    body = [f'<in-capmkt:NatureOfReportStandaloneConsolidated contextRef="OneD">{basis}'
            f'</in-capmkt:NatureOfReportStandaloneConsolidated>',
            '<in-capmkt:WhetherResultsAreAuditedOrUnaudited contextRef="OneD">Unaudited'
            '</in-capmkt:WhetherResultsAreAuditedOrUnaudited>']
    for cref, fs in (("FourD", ytd or {}), ("Seg1D", segment or {}), ("OneD", facts)):
        for tag, v in fs.items():
            unit = "pure" if isinstance(v, float) and abs(v) < 1 else "INR"
            body.append(f'<in-capmkt:{tag} contextRef="{cref}" unitRef="{unit}" decimals="-5">{v}</in-capmkt:{tag}>')
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<xbrli:xbrl {NS}>'
            f'<link:schemaRef xlink:type="simple" xlink:href="in-capmkt-ent-2026-01-31.xsd"/>'
            f'{ctx}\n' + "\n".join(body) + "\n</xbrli:xbrl>")


CR = 10_000_000   # rupees in a crore


def corp_facts(revenue_cr, pat_cr, owners_cr=None):
    return {"RevenueFromOperations": int(revenue_cr * CR), "OtherIncome": 50 * CR,
            "Income": int((revenue_cr + 50) * CR), "FinanceCosts": 20 * CR,
            "DepreciationDepletionAndAmortisationExpense": 30 * CR, "ExceptionalItemsBeforeTax": 0,
            "ProfitBeforeTax": int(pat_cr * 1.3 * CR), "ProfitLossForPeriod": int(pat_cr * CR),
            "ProfitOrLossAttributableToOwnersOfParent": int((owners_cr or pat_cr) * CR),
            "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations": 12.5,
            "SomeNewTag": 7 * CR}


def write(dirpath: Path, symbol: str, period: Period, text: str, basis: str = "consolidated") -> Path:
    p = dirpath / symbol / f"{period.key}_results_xbrl_{basis}.xml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


# ── Parser ────────────────────────────────────────────────────────────────────

def test_parse_corporate_quarter_context_and_crore(tmp_path):
    q = Period(2027, 2)
    p = write(tmp_path, "TCS", q, instance(q, corp_facts(1000, 200, 190),
                                           ytd={"RevenueFromOperations": 2100 * CR},
                                           segment={"RevenueFromOperations": 400 * CR}))
    r = parse_xbrl(p, template="corporate")
    assert r["period"] == "FY2027Q2" and r["basis"] == "consolidated" and r["audited"] == "Unaudited"
    assert r["quarter_start"] == "2026-07-01" and r["quarter_end"] == "2026-09-30"
    f = r["fields"]
    # the quarter, not the year to date (2,100) or a segment (400)
    assert f["revenue"] == 1000.0 and f["net_income"] == 200.0 and f["net_income_owners"] == 190.0
    assert f["total_income"] == 1050.0 and f["eps_basic"] == 12.5
    assert f["tax"] is None                       # not in the file: not guessed
    assert "SomeNewTag" in r["unmapped"] and "RevenueFromOperations" not in r["unmapped"]


def test_quarter_context_ignores_year_to_date_and_dimensions(tmp_path):
    q = Period(2026, 4)        # Q4: the year to date is the full year
    p = write(tmp_path, "X", q, instance(q, corp_facts(10, 1)))
    import xml.etree.ElementTree as ET
    c = quarter_context(_contexts(ET.parse(p).getroot()))
    assert c.id == "OneD" and (c.start, c.end) == (date(2026, 1, 1), date(2026, 3, 31))


def test_bank_ratios_are_percent_and_zero_is_not_reported(tmp_path):
    q = Period(2027, 2)
    facts = {"InterestEarned": 800 * CR, "InterestExpended": 450 * CR, "OtherIncome": 150 * CR,
             "Income": 950 * CR, "OperatingProfitBeforeProvisionAndContingencies": 300 * CR,
             "ProvisionsOtherThanTaxAndContingencies": 40 * CR,
             "ProfitLossFromOrdinaryActivitiesBeforeTax": 260 * CR, "ProfitLossForThePeriod": 195 * CR,
             "PercentageOfGrossNpa": 0.0125, "PercentageOfNpa": 0.0041, "CET1Ratio": 0.0}
    r = parse_xbrl(write(tmp_path, "BANKX", q, instance(q, facts)), template="bank")
    f = r["fields"]
    assert f["interest_earned"] == 800.0 and f["revenue"] == 950.0 and f["net_income"] == 195.0
    assert f["gross_npa_pct"] == 1.25 and f["net_npa_pct"] == 0.41
    assert f["cet1_pct"] is None


def test_insurer_ratio_scales(tmp_path):
    q = Period(2026, 2)
    facts = {"GrossPremiumIncome": 900 * CR, "NetPremiumIncome": 880 * CR, "Income": 1200 * CR,
             "ProfitLossBeforeTax": 60 * CR, "ProfitLossAfterTaxAndExtraordinaryItems": 55 * CR,
             "SolvencyRatio": 0.0196, "PersistencyRatio13ThMonth": 0.0085}
    f = parse_xbrl(write(tmp_path, "INSX", q, instance(q, facts, basis="Standalone"), "standalone"),
                   template="insurer")["fields"]
    assert f["gross_premium"] == 900.0 and f["net_income"] == 55.0
    assert f["solvency_ratio"] == 1.96 and f["persistency_13m_pct"] == 85.0


@pytest.mark.parametrize("name,tags,expected", [
    ("INTEGRATED_FILING_NBFC_INDAS_1_WEB.xml", None, "nbfc"),
    ("INTEGRATED_FILING_BANKING_1_WEB.xml", None, "bank"),
    ("LI_117_1.xml", None, "insurer"),
    ("INDAS_117_1.xml", None, "corporate"),
    ("FY2027Q2_results_xbrl_consolidated.xml", {"InterestExpended"}, "bank"),
    ("FY2027Q2_results_xbrl_standalone.xml", {"NetPremiumIncome"}, "insurer"),
    ("FY2027Q2_results_xbrl_consolidated.xml", {"ImpairmentOnFinancialInstruments"}, "nbfc"),
    ("FY2027Q2_results_xbrl_consolidated.xml", {"RevenueFromOperations"}, "corporate"),
])
def test_taxonomy_of(name, tags, expected):
    assert taxonomy_of(name, tags) == expected


# ── Manifest rows ─────────────────────────────────────────────────────────────

def test_manifest_xbrl_rows_go_to_their_own_folder(tmp_path):
    row = _row({"symbol": "TCS", "fy_end": "2027", "quarter": "2", "doc_type": "results_xbrl",
                "url": "https://example.invalid/x.xml", "basis": "standalone"})
    assert row.is_xbrl and row.filename == "FY2027Q2_results_xbrl_standalone.xml"
    assert row.target(tmp_path / "reports", tmp_path / "xbrl") == tmp_path / "xbrl" / "TCS" / row.filename
    with pytest.raises(ValueError):
        _row({"symbol": "TCS", "fy_end": "2027", "quarter": "", "doc_type": "results_xbrl", "url": "u"})
    pdf = ManifestRow("TCS", 2027, "press_release", "u", quarter=2)
    assert pdf.target(tmp_path / "reports") == tmp_path / "reports" / "TCS" / "FY2027Q2_press_release.pdf"


def test_download_content_check():
    assert _looks_right(b'<?xml version="1.0"?><xbrli:xbrl', True)
    assert _looks_right(b"\xef\xbb\xbf<?xml version", True)
    assert not _looks_right(b"<!DOCTYPE html><html>", True)
    assert _looks_right(b"%PDF-1.7", False) and not _looks_right(b"<?xml", False)


# ── Store, growth and the cross-check ─────────────────────────────────────────

@pytest.fixture
def xdirs(tmp_path):
    return tmp_path / "xbrl", tmp_path / "financials"


def _file_quarters(xdir, symbol, figures):
    for p, (rev, pat) in figures.items():
        write(xdir, symbol, p, instance(p, corp_facts(rev, pat)))


def test_growth_from_stored_quarters(xdirs):
    xdir, fdir = xdirs
    cur, pq, ly = Period(2027, 2), Period(2027, 1), Period(2026, 2)
    _file_quarters(xdir, "TCS", {cur: (1100, 220), pq: (1050, 200), ly: (1000, 200)})
    fin.build_all(["TCS"], [ly, Period(2026, 3), Period(2026, 4), pq, cur], xdir, fdir)
    r = fin.results_block("TCS", cur, fdir)
    assert r["source"] == "xbrl" and r["this_quarter"]["revenue"] == 1100.0
    assert r["revenue_yoy_pct"] == 10.0 and r["net_income_yoy_pct"] == 10.0
    assert r["revenue_qoq_pct"] == pytest.approx(4.8) and r["net_income_qoq_pct"] == 10.0
    assert r["files"]["same_quarter_last_year"] == "FY2026Q2_results_xbrl_consolidated.xml"
    # no comparatives on file: no growth, but the quarter's own figures
    r0 = fin.results_block("TCS", ly, fdir)
    assert r0["this_quarter"]["revenue"] == 1000.0 and r0["revenue_yoy_pct"] is None


def test_build_is_incremental(xdirs):
    xdir, fdir = xdirs
    q = Period(2027, 2)
    _file_quarters(xdir, "TCS", {q: (1000, 200)})
    a = fin.build("TCS", q, xdir, fdir)
    b = fin.build("TCS", q, xdir, fdir)
    assert a["built_at"] == b["built_at"]                     # unchanged files: kept
    write(xdir, "TCS", q, instance(q, corp_facts(1001, 200)))  # a revised filing
    import os
    os.utime(xdir / "TCS" / f"{q.key}_results_xbrl_consolidated.xml", (2_000_000_000, 2_000_000_000))
    c = fin.build("TCS", q, xdir, fdir)
    assert c["figures"]["consolidated"]["fields"]["revenue"] == 1001.0


def test_bank_ratios_come_from_standalone(xdirs, monkeypatch):
    xdir, fdir = xdirs
    monkeypatch.setattr(config, "template_for", lambda s: "bank")
    q = Period(2027, 2)
    con = {"InterestEarned": 900 * CR, "InterestExpended": 500 * CR, "Income": 1200 * CR,
           "ProfitLossForThePeriod": 210 * CR, "PercentageOfGrossNpa": 0.0}
    sa = {"InterestEarned": 800 * CR, "InterestExpended": 450 * CR, "Income": 950 * CR,
          "ProfitLossForThePeriod": 195 * CR, "PercentageOfGrossNpa": 0.0125, "CET1Ratio": 0.17}
    write(xdir, "BANKX", q, instance(q, con))
    write(xdir, "BANKX", q, instance(q, sa, basis="Standalone"), "standalone")
    fin.build("BANKX", q, xdir, fdir)
    cur = fin.results_block("BANKX", q, fdir)["this_quarter"]
    assert cur["net_income"] == 210.0 and cur["net_interest_income"] == 400.0     # consolidated
    assert cur["gross_npa_pct"] == 1.25 and cur["cet1_pct"] == 17.0              # standalone book


def test_build_notes_a_file_for_the_wrong_quarter(xdirs):
    xdir, fdir = xdirs
    filed_as, actual = Period(2027, 2), Period(2027, 1)
    write(xdir, "TCS", filed_as, instance(actual, corp_facts(1000, 200)))
    rec = fin.build("TCS", filed_as, xdir, fdir)
    assert any("FY2027Q1" in n for n in rec["notes"])


@pytest.mark.parametrize("gem_rev,gem_pat,flagged", [
    (1000, 200, []),                  # same
    (1005, 199, []),                  # within 1%
    (1050, 200, []),                  # total income (revenue + other income)
    (1000, 190, []),                  # the owners' share
    (620, 200, ["revenue"]),          # a standalone or net-revenue reading
    (1000, 380, ["net_income"]),
])
def test_cross_check(gem_rev, gem_pat, flagged):
    x = {"this_quarter": {"revenue": 1000.0, "total_income": 1050.0, "net_income": 200.0, "net_income_owners": 190.0}}
    g = {"this_quarter": {"revenue": gem_rev, "net_income": gem_pat}}
    assert [c["field"] for c in fin.cross_check(x, g)] == flagged


def test_merge_prefers_xbrl_and_keeps_gemini_notes():
    x = {"source": "xbrl", "this_quarter": {"revenue": 1000.0, "net_income": 200.0},
         "same_quarter_last_year": {"revenue": 900.0}, "previous_quarter": {}}
    g = {"source": "gemini", "this_quarter": {"revenue": 620.0, "net_income": 200.0},
         "company_stated": {"revenue_growth_yoy_pct": 11.0}, "check": "unit?"}
    m = fin.merge(x, g)
    assert m["source"] == "xbrl" and m["this_quarter"]["revenue"] == 1000.0
    assert m["company_stated"]["revenue_growth_yoy_pct"] == 11.0 and "check" not in m
    assert [c["field"] for c in m["gemini_check"]] == ["revenue"]
    assert fin.merge(None, g) is g and fin.merge(x, None)["source"] == "xbrl"


def test_apply_figures_updates_an_analysed_quarter_once(xdirs, monkeypatch):
    xdir, fdir = xdirs
    q = Period(2027, 2)
    gem = {"source": "gemini", "this_quarter": {"revenue": 1000.0, "net_income": 200.0}}
    block = {"documents": [{"file": "a.pdf"}], "results": dict(gem)}
    assert ss.apply_figures("TCS", q, block, fdir) is True         # no XBRL: Gemini's stay, growth added
    assert block["results"]["source"] == "gemini" and "comparable" in block["results"]
    assert ss.apply_figures("TCS", q, block, fdir) is False
    _file_quarters(xdir, "TCS", {q: (1000, 200)})
    fin.build("TCS", q, xdir, fdir)
    assert ss.apply_figures("TCS", q, block, fdir) is True
    assert block["results"]["source"] == "xbrl" and block["results_gemini"] == gem
    assert block["results"]["gemini_check"] == []
    assert ss.apply_figures("TCS", q, block, fdir) is False        # second run: nothing new


def test_quarterly_financials_table(xdirs):
    import sqlite3
    xdir, fdir = xdirs
    q = Period(2027, 2)
    _file_quarters(xdir, "TCS", {q: (1000, 200)})
    fin.build("TCS", q, xdir, fdir)
    conn = sqlite3.connect(":memory:")
    assert fin.load_into_db(conn, fdir) == 1
    assert fin.load_into_db(conn, fdir) == 1                       # reloading does not duplicate
    rows = dict(conn.execute("SELECT field, value FROM quarterly_financials WHERE company='TCS'").fetchall())
    assert rows["revenue"] == 1000.0 and rows["eps_basic"] == 12.5
    (unit,) = conn.execute("SELECT unit FROM quarterly_financials WHERE field='revenue'").fetchone()
    assert unit == "₹ crore"
