"""Drop-folder intake, transcript parsing, quarterly sentiment, storage and the sentiment PDF (offline)."""
import sqlite3
from pathlib import Path

import pytest

from src import config
from src.common.fiscal import Period
from src.ingestion.transcript_parser import parse_transcript, part_texts
from src.quarterly import intake as ib
from src.quarterly import sentiment as sm
from src.quarterly import store

TRANSCRIPT = """Example Ltd Q2 FY27 Earnings Conference Call
Moderator: Good day and welcome to the call for the quarter ended September 30, 2026.
This call may contain forward-looking statements.
Asha Menon: Thank you. Revenue grew strongly and margins improved to a record level this quarter.
Our order book is robust and demand remains healthy across segments.
Moderator: We will now begin the question-and-answer session. The first question is from the line of Rahul Jain from Alpha Securities.
Rahul Jain: Why did margins decline in the export business, and is the weakness likely to persist?
Asha Menon: Export margins fell because of a one-off cost. We expect them to recover next quarter.
Moderator: The next question is from the line of Priya Das from Beta Capital.
Priya Das: Is there a risk that demand slows down given the uncertain global environment?
Vikas Rao: Demand could moderate, but our pipeline gives us confidence in steady growth.
Moderator: Thank you. That concludes the call.
"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ── Transcript parser ─────────────────────────────────────────────────────────

def test_transcript_split_into_remarks_and_qa_with_roles_only():
    parsed = parse_transcript(TRANSCRIPT)
    assert parsed["structured"] and parsed["qa_found"]
    assert parsed["analysts"] == 2 and parsed["management_speakers"] == 2
    parts = part_texts(parsed)
    assert "Revenue grew strongly" in parts["remarks"]
    assert "Export margins fell" in parts["qa_management"] and "steady growth" in parts["qa_management"]
    assert "Why did margins decline" in parts["qa_analyst"]
    assert "forward-looking" not in " ".join(parts.values())          # moderator / safe harbour dropped
    assert all("speaker" not in s for s in parsed["segments"])        # no names kept


def test_unstructured_transcript_is_one_block():
    parsed = parse_transcript("Revenue grew. Margins improved. Demand is strong across the board this year.")
    assert not parsed["structured"] and list(part_texts(parsed)) == ["all"]


# ── Intake ────────────────────────────────────────────────────────────────────

def test_quarter_detection():
    assert ib.detect_quarter("Results for the quarter ended 31 December 2025") == Period(2026, 3)
    assert ib.detect_quarter("Q2 FY27 earnings call; Q2 FY27 highlights") == Period(2027, 2)
    assert ib.detect_quarter("Annual report 2025") is None
    # Column headers split over lines, as in TCS's interim statements
    split = "Note Three months Three months Six months\nended ended ended\nSeptember 30, 2026 September 30, 2025 " * 3
    assert ib.detect_quarter(split + "As at March 31, 2026") == Period(2027, 2)
    assert ib._type_from_name("TCS_Q2FY27_Consolidated") == "quarterly_results"


def test_quarter_detection_heading_forms_seen_in_nifty_filings():
    # HDFC Bank call title
    assert ib.detect_quarter("HDFC Bank Limited Q4 & Full Year FY 2026 Earnings Conference Call") == Period(2026, 4)
    # Reliance: fiscal year written out in full
    assert ib.detect_quarter("RIL Q2 FY2026 - 2027 Media & Analyst Meet Transcript") == Period(2027, 2)
    # SBI Life: cumulative months
    assert ib.detect_quarter("Performance Update | 6M FY27 Investor Presentation") == Period(2027, 2)
    assert ib.detect_quarter("Performance Update | 9M FY26") == Period(2026, 3)
    # Tata Steel: ordinal quarter in the call text
    assert ib.detect_quarter("our results for the second quarter of FY2027.") == Period(2027, 2)
    # Results heading beats notes that cite other quarters (Sun Pharma, Bajaj Finance)
    notes = " Note: for the quarter ended June 30, 2025 ... quarter ended June 30, 2025 ... quarter ended 31 December 2025"
    assert ib.detect_quarter("Results for the Quarter and Nine Months ended December 31, 2025" + notes) == Period(2026, 3)
    assert ib.detect_quarter("Statement for the Quarter and Financial year ended 31 March 2026" + notes) == Period(2026, 4)
    # Airtel: an exchange-rate note lists several quarters once each; the latest is the report's
    rates = "".join(f" Rs {r} for the quarter ended {d}," for r, d in
                    [(87, "September 30, 2025"), (89, "December 31, 2025"), (91, "March 31, 2026"),
                     (94, "June 30, 2026"), (95, "September 30, 2026")])
    safe_harbor = "Supplemental Disclosures. Safe Harbor: forward-looking statements ... " * 30
    assert ib.detect_quarter(safe_harbor + rates) == Period(2027, 2)
    # TCS deck: Roman-numeral title beats the comparison quarters repeated on every slide
    slides = " Q2 FY26 Q3 FY26 Q4 FY26 Q1 FY27 Q2 FY27" * 5 + " Q2 FY26 Q1 FY27" * 5
    assert ib.detect_quarter("TCS Financial Results\nQuarter II FY 2026-27\n" + slides) == Period(2027, 2)
    # A "quarter and year ended" phrase deep in the notes is not a heading (Sun Pharma Q1)
    body = "Results for the quarter ended June 30, 2026. " + "x" * 5000
    assert ib.detect_quarter(body + " a tax credit in the quarter and year ended March 31, 2026") == Period(2027, 1)
    # A call that also names the coming quarters: the first-named wins a tie (Tata Steel Q4)
    assert ib.detect_quarter("Q4 FY26 was strong; we expect Q1 FY27 to be soft and Q2 FY27 to recover") == Period(2026, 4)


def test_collect_classifies_by_folder_and_name_and_files_documents(tmp_path):
    inbox, reports = tmp_path / "inbox", tmp_path / "reports"
    d = ib.init_inbox("TCS", inbox)
    assert all((d / g).is_dir() for g in ib.GROUP_DIRS)
    _write(d / "1_earnings_call" / "call.txt", TRANSCRIPT)
    _write(d / "2_press_release_and_presentation" / "q2_press_release.txt",
           "Results for Q2 FY27. Revenue grew 6% year on year on strong deal wins.")
    _write(d / "investor_presentation_q2.txt", "Q2 FY27 investor presentation. Segment growth was broad based.")
    _write(d / "3_quarterly_results" / "results.txt", "Statement of results for the quarter ended 30.09.2026")
    _write(d / "random_notes.txt", "nothing useful")
    _write(d / "image.png", "x")

    found = ib.collect("TCS", inbox)
    types = {f.path.name: f.doc_type for f in found.files}
    assert types == {"call.txt": "earnings_call", "q2_press_release.txt": "press_release",
                     "investor_presentation_q2.txt": "investor_presentation", "results.txt": "quarterly_results",
                     "random_notes.txt": None}
    assert any("image.png" in p for p in found.problems)
    assert found.detected_period() == Period(2027, 2)

    filed = ib.file_documents(found, Period(2027, 2), reports)
    assert sorted(p.name for v in filed.values() for p in v) == [
        "FY2027Q2_earnings_call.txt", "FY2027Q2_investor_presentation.txt", "FY2027Q2_press_release.txt",
        "FY2027Q2_quarterly_results.txt"]
    assert ib.filed_documents("TCS", Period(2027, 2), reports).keys() == filed.keys()

    dest = ib.archive(found, Period(2027, 2), inbox)
    assert (dest / "1_earnings_call" / "call.txt").exists()
    assert [f.path.name for f in ib.collect("TCS", inbox).files] == ["random_notes.txt"]   # unknown stays


def test_select_keeps_this_quarter_and_skips_others(tmp_path):
    d = ib.init_inbox("TCS", tmp_path / "inbox")
    _write(d / "1_earnings_call" / "call.txt", TRANSCRIPT)                                     # Q2 FY27
    _write(d / "2_press_release_and_presentation" / "fact_sheet.txt",                        # lists 3 quarters
           "Q1 FY26 revenue. Q1 FY26 margin. Q4 FY26 revenue. Q2 FY27 revenue. Q1 FY26 deals.")
    _write(d / "2_press_release_and_presentation" / "q1_press_release.txt",
           "Results for the quarter ended 30 June 2026. Revenue grew.")                       # Q1 FY27
    found = ib.collect("TCS", tmp_path / "inbox")
    period = found.detected_period()
    skipped = found.select(period)
    assert period == Period(2027, 2)
    assert [f.path.name for f in skipped] == ["q1_press_release.txt"]
    assert sorted(f.path.name for f in found.usable) == ["call.txt", "fact_sheet.txt"]
    ib.archive(found, period, tmp_path / "inbox")
    assert (d / "2_press_release_and_presentation" / "q1_press_release.txt").exists()       # left for later


def test_second_file_of_a_type_gets_its_own_name(tmp_path):
    d = ib.init_inbox("ITC", tmp_path / "inbox")
    _write(d / "1_earnings_call" / "a.txt", TRANSCRIPT)
    _write(d / "1_earnings_call" / "b.txt", TRANSCRIPT)
    filed = ib.file_documents(ib.collect("ITC", tmp_path / "inbox"), Period(2027, 2), tmp_path / "reports")
    assert [p.name for p in filed["earnings_call"]] == ["FY2027Q2_earnings_call.txt",
                                                       "FY2027Q2_part2_earnings_call.txt"]


# ── Scoring ───────────────────────────────────────────────────────────────────

def test_word_list_score_and_uncertainty():
    s = sm.score_text("Revenue grew strongly and margins improved this quarter. Exports declined sharply on "
                      "weak demand in Europe. The board met on Tuesday to approve the accounts.", use_finbert=False)
    assert s["method"] == "word list" and s["n_sentences"] == 3
    assert s["pos"] == pytest.approx(1 / 3, abs=0.01) and s["net_tone"] == 0.0
    assert sm.uncertainty_per_1k("short") is None
    assert sm.uncertainty_per_1k(("We remain cautious given uncertain demand. " + "word " * 100)) > 0


def test_analyse_weights_and_partial_coverage(tmp_path):
    call = _write(tmp_path / "FY2027Q2_earnings_call.txt", TRANSCRIPT)
    pr = _write(tmp_path / "FY2027Q2_press_release.txt",
                "Revenue grew 12% and profit increased to a record high on strong demand. Margins improved "
                "across all segments this quarter.")
    q = sm.analyse("TCS", Period(2027, 2), {"earnings_call": [call], "press_release": [pr]},
                   lambda p: [p.read_text(encoding="utf-8")], use_llm=False, use_finbert=False,
                   previous={"tone": {"net_tone": 0.1}})
    t = q["tone"]
    assert t["coverage"] == "partial" and q["missing_groups"] == ["Results filing"]
    assert t["weights_used"] == {"call": 0.62, "release": 0.37}
    expected = (0.5 * t["groups"]["call"] + 0.3 * t["groups"]["release"]) / 0.8
    assert t["net_tone"] == pytest.approx(expected, abs=0.002)
    assert t["change_qoq"] == pytest.approx(t["net_tone"] - 0.1, abs=0.001)
    call_doc = q["documents"][0]
    assert set(call_doc["parts"]) == {"remarks", "qa_management", "qa_analyst", "all"}
    assert q["topics"] == [] and q["results"] is None and not q["llm_used"]


def test_full_financial_statements_stay_out_of_combined_tone(tmp_path):
    pr = _write(tmp_path / "FY2027Q2_press_release.txt", "Revenue grew 12% and profit increased to a record high.")
    fs = _write(tmp_path / "FY2027Q2_quarterly_results.txt", "Losses on hedges and impairment of receivables.")
    pages = lambda p: [p.read_text(encoding="utf-8")] * (sm.FULL_STATEMENTS_PAGES if p == fs else 1)  # noqa: E731
    q = sm.analyse("TCS", Period(2027, 2), {"press_release": [pr], "quarterly_results": [fs]}, pages,
                   use_llm=False, use_finbert=False)
    doc = next(d for d in q["documents"] if d["doc_type"] == "quarterly_results")
    assert doc["in_combined"] is False and doc["parts"]["all"]["net_tone"] is not None
    t = q["tone"]
    assert t["groups"]["results"] is None and t["weights_used"] == {"release": 1.0}
    assert t["net_tone"] == t["groups"]["release"]
    assert q["missing_groups"] == ["Earnings call"]


def test_topics_follow_the_peer_group():
    assert "asset quality" in sm.topics_for("HDFCBANK")
    assert "deal wins" in sm.topics_for("TCS")
    assert sm.topics_for("NOPE") == sm.TOPIC_PACKS["_base"]


def test_llm_figures_growth(monkeypatch):
    reply = ('{"basis": "consolidated", "this_quarter": {"revenue": 110, "net_income": 20}, '
             '"same_quarter_last_year": {"revenue": 100, "net_income": 25}, "previous_quarter": {"revenue": 105}}')
    monkeypatch.setattr(sm, "gemini", lambda *a, **k: reply)
    f = sm.llm_figures("TCS", Period(2027, 2), "results text")
    assert f["revenue_yoy_pct"] == 10.0 and f["net_income_yoy_pct"] == -20.0 and f["revenue_qoq_pct"] == 4.8


def test_consolidated_statement_goes_first():
    text = "STANDALONE results ... " * 3 + "UNAUDITED CONSOLIDATED FINANCIAL RESULTS FOR THE QUARTER ... table"
    out = sm._consolidated_first(text)
    assert out.startswith("UNAUDITED CONSOLIDATED") and "STANDALONE results" in out
    assert sm._consolidated_first("no such heading") == "no such heading"


def test_bank_nii_and_excise_adjustment(monkeypatch):
    bank = ('{"basis": "consolidated", "this_quarter": {"revenue": 130, "interest_earned": 95, "interest_expended": 50},'
            ' "same_quarter_last_year": {"revenue": 120, "interest_earned": 87, "interest_expended": 47},'
            ' "previous_quarter": {}}')
    monkeypatch.setattr(sm, "gemini", lambda *a, **k: bank)
    f = sm.llm_figures("HDFCBANK", Period(2027, 2), "results")
    assert f["this_quarter"]["net_interest_income"] == 45 and f["net_interest_income_yoy_pct"] == 12.5
    itc = ('{"basis": "consolidated", "this_quarter": {"revenue": 30578.4, "excise_duty": 10309.77},'
           ' "same_quarter_last_year": {"revenue": 21255.86, "excise_duty": 1754.23}, "previous_quarter": {},'
           ' "company_stated": {"revenue_growth_yoy_pct": 19, "quote": "Revenue up 19% YoY"}}')
    monkeypatch.setattr(sm, "gemini", lambda *a, **k: itc)
    f = sm.llm_figures("ITC", Period(2027, 2), "results", release_text="press release")
    assert f["revenue_yoy_pct"] == 43.9 and f["revenue_net_of_excise_yoy_pct"] == 3.9
    assert f["excise_change_note"] and f["company_stated"]["revenue_growth_yoy_pct"] == 19


# ── Storage and report ────────────────────────────────────────────────────────

@pytest.fixture
def analysed(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "QUARTERLY_DIR", tmp_path / "quarterly")
    monkeypatch.setattr(config, "QUARTERLY_RECORDS_DIR", tmp_path / "quarterly" / "records")
    monkeypatch.setattr(config, "REPORTS_OUT_DIR", tmp_path / "out")
    docs = {"earnings_call": [_write(tmp_path / "c.txt", TRANSCRIPT)],
            "quarterly_results": [_write(tmp_path / "r.txt", "Results for the quarter ended 30.09.2026. "
                                                             "Profit increased on higher volumes.")]}
    q = sm.analyse("TCS", Period(2027, 2), docs, lambda p: [p.read_text(encoding="utf-8")], use_llm=False,
                   use_finbert=False)
    q["topics"] = [{"topic": "demand", "score": 1, "reason": "Healthy demand.", "quote": "demand remains healthy",
                    "source": "call"}]
    store.save_quarterly_block("TCS", Period(2027, 2), q)
    return tmp_path


def test_block_saved_and_loaded_into_db(analysed):
    rec = store.load_record("TCS", Period(2027, 2))
    assert rec["quarterly"]["tone"]["net_tone"] is not None and rec["complete"] is False
    assert store.periods_on_file("TCS") == []          # the price run still treats the quarter as missing
    conn = sqlite3.connect(":memory:")
    store.load_into_db(conn)
    store.load_into_db(conn)
    rows = conn.execute("SELECT doc_type, part FROM quarterly_sentiment ORDER BY 1, 2").fetchall()
    assert ("combined", "all") in rows and ("earnings_call", "qa_analyst") in rows and len(rows) == len(set(rows))
    assert conn.execute("SELECT topic, score FROM topic_sentiment").fetchall() == [("demand", 1)]


def test_sentiment_pdf_builds(analysed):
    from generate_sentiment_pdf import build_sentiment_pdf
    out = build_sentiment_pdf("TCS", Period(2027, 2))
    assert out == analysed / "out" / "FY2027Q2" / "TCS_sentiment_FY2027Q2.pdf" and out.stat().st_size > 20_000
    with pytest.raises(ValueError):
        build_sentiment_pdf("TCS", Period(2027, 1))


def test_command_runs_end_to_end(tmp_path, monkeypatch):
    import importlib
    import sys
    sys.path.insert(0, str(config.ROOT_DIR / "scripts" / "run"))
    for attr, val in (("INBOX_DIR", tmp_path / "inbox"), ("REPORTS_DIR", tmp_path / "reports"),
                      ("QUARTERLY_DIR", tmp_path / "q"), ("QUARTERLY_RECORDS_DIR", tmp_path / "q" / "records"),
                      ("REPORTS_OUT_DIR", tmp_path / "out"), ("DB_PATH", tmp_path / "none.db")):
        monkeypatch.setattr(config, attr, val)
    cmd = importlib.import_module("run_company_sentiment")
    assert cmd.main(["TCS", "--init"]) == 0
    _write(tmp_path / "inbox" / "TCS" / "1_earnings_call" / "call.txt", TRANSCRIPT)
    assert cmd.main(["TCS", "--fast", "--no-llm", "--no-prices"]) == 0
    assert (tmp_path / "out" / "FY2027Q2" / "TCS_sentiment_FY2027Q2.pdf").exists()
    assert (tmp_path / "reports" / "TCS" / "FY2027Q2_earnings_call.txt").exists()
    assert (tmp_path / "inbox" / "TCS" / "_processed" / "FY2027Q2" / "1_earnings_call" / "call.txt").exists()
    # Nothing new dropped: rerun on the filed documents
    assert cmd.main(["TCS", "--quarter", "FY2027Q2", "--reanalyse", "--fast", "--no-llm", "--no-prices"]) == 0
    assert cmd.main(["TCS", "--quarter", "FY2026Q4", "--fast", "--no-llm", "--no-prices"]) == 1


# Layouts copied from real Indian call transcripts (names and figures invented)

def _fixture(name):
    return (Path(__file__).resolve().parent / "fixtures" / name).read_text(encoding="utf-8")


def test_bank_layout_transcript():
    """Upper-case management block, IR hand-over, multi-part questions, an answer passed to a colleague."""
    parsed = parse_transcript(_fixture("transcript_bank_layout.txt"))
    assert parsed["structured"] and parsed["qa_found"]
    assert parsed["analysts"] == 2 and parsed["management_speakers"] == 3
    parts = part_texts(parsed)
    assert "Deposit growth was strong" in parts["remarks"]
    assert "sizable agri book" in parts["qa_analyst"] and "slippages there" in parts["qa_analyst"]
    assert "monsoon shortfall" in parts["qa_management"]
    assert "listen-only" not in " ".join(parts.values())
    assert "closing comments" not in " ".join(parts.values())   # moderator lines are dropped


def test_it_layout_transcript():
    """Clock time in the header, one-initial names, roll-call greetings, IR announcing Q&A, ligature artefacts."""
    parsed = parse_transcript(_fixture("transcript_it_layout.txt"))
    assert parsed["structured"] and parsed["qa_found"]
    assert parsed["analysts"] == 2 and parsed["management_speakers"] == 4
    parts = part_texts(parsed)
    assert "three distinct demand patterns" in parts["remarks"]
    assert "Discretionary spend still looks weak" in parts["qa_analyst"]
    assert "attrition and hiring" in parts["qa_analyst"]
    assert "early signs of stabilisation" in parts["qa_management"]
    assert "open the line for questions" in parts["remarks"]


def test_new_topic_packs():
    assert "order book" in sm.topics_for("LT")
    assert "occupancy" in sm.topics_for("APOLLOHOSP")
    assert "plant load factor" in sm.topics_for("NTPC")
    from src import config as cfg
    for c in cfg.load_universe():
        sym = c if isinstance(c, str) else c.symbol
        assert len(sm.topics_for(sym)) == 6
    assert all(len(v) == 6 for v in sm.TOPIC_PACKS.values())
