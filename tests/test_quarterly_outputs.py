"""Phase 5 outputs: summary views, the quarterly_tone table and the query-agent tools. Invented records only."""
import sqlite3

import pytest

from src import config
from src.agents import query_agent as qa
from src.common.fiscal import Period
from src.quarterly import store, views

Q1, Q2 = Period(2027, 1), Period(2027, 2)


def block(net, change=None, topics=(), flags=(), rank=None, core=None):
    b = {"documents": [{"doc_type": "press_release", "file": "x.pdf", "parts": {"all": {"net_tone": net}}}],
         "tone": {"net_tone": net, "change_qoq": change, "coverage": "full", "release_minus_call": -0.1,
                  "answers_minus_remarks": -0.2, "uncertainty_per_1k": 4.0, "method": "FinBERT"},
         "topics": [{"topic": t, "score": s, "reason": f"{t} reason", "quote": f"{t} quote", "source": "call"}
                    for t, s in topics],
         "flags": [{"flag": f, "label": f.replace("_", " ").capitalize(), "severity": "medium", "value": -0.3,
                    "threshold": -0.2, "detail": f"{f} detail",
                    "evidence": [{"kind": "quote", "text": "Demand was softer.", "file": "x.pdf"}]} for f in flags],
         "peer_rank": rank, "summary": "A steady quarter."}
    if core is not None:
        b["results"] = {"source": "xbrl", "comparable": {
            "top_line": {"label": "net interest income", "yoy_pct": 10.0},
            "core_profit": {"label": "core operating profit", "yoy_pct": core}}}
    return b


@pytest.fixture
def kb(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "QUARTERLY_RECORDS_DIR", tmp_path / "records")
    monkeypatch.setattr(config, "QUARTERLY_FINANCIALS_DIR", tmp_path / "financials")
    store.save_quarterly_block("HDFCBANK", Q1, block(0.6, topics=[("asset quality", 2), ("margins", 1)]))
    store.save_quarterly_block("HDFCBANK", Q2, block(0.4, -0.2, topics=[("asset quality", 0), ("margins", 1)],
                                                     flags=["tone_drop"], rank={"rank": 2, "of": 2,
                                                                                "percentile": 0.0,
                                                                                "median_tone": 0.5},
                                                     core=-12.0))
    store.save_quarterly_block("ICICIBANK", Q1, block(0.5, topics=[("asset quality", 1)]))
    store.save_quarterly_block("ICICIBANK", Q2, block(0.6, 0.1, topics=[("asset quality", 1)]))
    store.save_quarterly_block("TCS", Q2, block(0.7, topics=[("deal wins", 2)]))
    db = tmp_path / "kb.db"
    with sqlite3.connect(db) as conn:
        store.load_into_db(conn)
    monkeypatch.setattr(qa, "_DB_PATH", db)
    return db


def test_summary_rows_and_history(kb):
    h = views.history("HDFCBANK", Q2)
    assert [r["period"] for r in h] == ["FY2027Q1", "FY2027Q2"]
    r = h[-1]
    assert r["net_tone"] == 0.4 and r["peer_rank"] == 2 and r["core_profit_yoy_pct"] == -12.0
    assert r["flags"] == ["tone_drop"] and r["peer_group"] == "banks"
    assert [p["company"] for p in views.peers(Q2)] == ["TCS", "ICICIBANK", "HDFCBANK"]
    assert views.latest_period_with_tone("ICICIBANK") == Q2


def test_quarterly_tone_table(kb):
    with sqlite3.connect(kb) as conn:
        assert conn.execute("SELECT COUNT(*) FROM quarterly_tone").fetchone()[0] == 5
        with sqlite3.connect(kb) as c2:              # reloading replaces, not duplicates
            store.load_into_db(c2)
        assert conn.execute("SELECT COUNT(*) FROM quarterly_tone").fetchone()[0] == 5


def test_get_quarterly_sentiment(kb):
    r = qa.get_quarterly_sentiment("HDFC Bank", "Q2 FY27")
    assert r["net_tone"] == 0.4 and r["flags"] == ["tone_drop"]
    assert {t["topic"] for t in r["topics"]} == {"asset quality", "margins"}
    assert r["signals"][0]["evidence"][0]["text"] == "Demand was softer."
    assert [h["period"] for h in r["tone_history"]] == ["FY2027Q1", "FY2027Q2"]
    assert qa.get_quarterly_sentiment("HDFCBANK")["period"] == "FY2027Q2"          # latest by default
    assert "error" in qa.get_quarterly_sentiment("HDFCBANK", "Q3 FY26")
    assert "error" in qa.get_quarterly_sentiment("INFY")


def test_compare_quarter_by_tone_and_sector(kb):
    rows = qa.compare_quarter("FY2027Q2")
    assert [r["company"] for r in rows] == ["TCS", "ICICIBANK", "HDFCBANK"]
    banks = qa.compare_quarter("Q2 FY27", sector="banks")
    assert [r["company"] for r in banks] == ["ICICIBANK", "HDFCBANK"]
    assert [r["company"] for r in qa.compare_quarter(None, sector="HDFC Bank")] == ["ICICIBANK", "HDFCBANK"]
    assert [r["company"] for r in qa.compare_quarter(None, sector="bank")] == ["ICICIBANK", "HDFCBANK"]
    assert "error" in qa.compare_quarter(None, sector="shipbuilding")[0]


def test_compare_quarter_topic_turns(kb):
    rows = qa.compare_quarter("Q2 FY27", sector="banks", topic="Asset quality")
    assert rows[0]["company"] == "HDFCBANK" and rows[0]["change"] == -2 and rows[0]["previous_score"] == 2
    assert rows[1]["company"] == "ICICIBANK" and rows[1]["change"] == 0
    assert "message" in qa.compare_quarter("Q2 FY27", topic="spectrum")[0]


def test_tools_registered_and_documented():
    assert {"get_quarterly_sentiment", "compare_quarter"} <= set(qa._TOOLS)
    assert "compare_quarter" in qa._system_prompt() and "Q2 FY27" in qa._system_prompt()


def test_report_pages_render(kb, tmp_path, monkeypatch):
    """The annual report's Quarterly tone page and the sentiment report's peer page build from the records."""
    import sys
    sys.path[:0] = [str(config.ROOT_DIR / "reports"), str(config.ROOT_DIR)]
    import generate_pdf_report as gpr
    import generate_sentiment_pdf as gsp
    from reportlab.platypus import SimpleDocTemplate
    company = config.get_company("HDFCBANK")
    page = gpr.pg_quarterly_tone(company, Q2)
    peers = gsp.pg_peers(company, Q2)
    assert page and peers
    SimpleDocTemplate(str(tmp_path / "t.pdf")).build(page + peers)
    assert (tmp_path / "t.pdf").stat().st_size > 5000
    assert gpr.pg_quarterly_tone(config.get_company("INFY"), Q2) == []


def test_unified_company_and_sentiment_pdfs_include_multi_quarter_details(kb, tmp_path, monkeypatch):
    """Both build_company_pdf and build_sentiment_pdf include annual + 8-quarter detail sections."""
    import sys
    sys.path[:0] = [str(config.ROOT_DIR / "reports"), str(config.ROOT_DIR)]
    import generate_pdf_report as gpr
    import generate_sentiment_pdf as gsp
    import report_data as rd

    monkeypatch.setattr(rd, "DB_PATH", kb)
    q_recs = gsp.analysed_quarter_records("HDFCBANK", upto=Q2)
    assert [p for p, _ in q_recs] == [Q2, Q1]
    details = gsp.quarterly_detail_sections(config.get_company("HDFCBANK"), q_recs)
    assert len(details) >= 4  # headline, topics, peers across Q2 & Q1

    fin_all = {
        "HDFCBANK": {
            2025: {
                "company": "HDFCBANK", "year": 2025, "basis": "consolidated",
                "interest_earned": 280000.0, "interest_expended": 150000.0,
                "net_interest_income": 130000.0, "net_income": 65000.0,
                "gross_npa_pct": 1.2, "capital_adequacy_ratio_pct": 19.0, "nim_pct": 3.4,
            }
        }
    }
    triggers = {"HDFCBANK": [{"year": 2025, "reasons": ["PAT +25.0% YoY"]}]}
    comp_pdf = gpr.build_company_pdf(
        "HDFCBANK", fin_all, triggers, tmp_path / "HDFCBANK_company.pdf",
    )
    sent_pdf = gsp.build_sentiment_pdf("HDFCBANK", Q2, out_path=tmp_path / "HDFCBANK_sentiment.pdf")
    assert comp_pdf.exists() and comp_pdf.stat().st_size > 25_000
    assert sent_pdf.exists() and sent_pdf.stat().st_size > 25_000
    import pymupdf
    for pdf_file, has_annual in ((comp_pdf, True), (sent_pdf, False)):
        doc = pymupdf.open(pdf_file)
        assert "About this report" in doc[1].get_text()
        idx_text = doc[2].get_text()
        assert "Table of index" in idx_text and "Sentiment in " in idx_text
        if has_annual:
            assert "Executive summary" in idx_text
        doc.close()
