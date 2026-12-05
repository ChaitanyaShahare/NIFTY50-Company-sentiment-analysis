"""Query-agent tools against a temporary SQLite knowledge base (no LLM calls)."""
import json

import pytest

from src.agents import query_agent as qa


@pytest.fixture
def tools(knowledge_db, tmp_path, monkeypatch):
    monkeypatch.setattr(qa, "_DB_PATH", knowledge_db)
    out = tmp_path / "agent_runs"
    out.mkdir()
    (out / "RELIANCE_2025.json").write_text(json.dumps({"company": "RELIANCE", "year": 2025,
                                                        "final_summary": "x", "pipeline_messages": ["m"]}))
    monkeypatch.setattr(qa, "_OUTPUT_DIR", out)
    return qa


def test_summary_resolves_names_and_fy_labels(tools):
    by_symbol = tools.get_financial_summary("RELIANCE", 2025)
    by_name = tools.get_financial_summary("Reliance Industries", "FY2024-25")
    assert by_symbol["revenue"] == by_name["revenue"] == 1300
    assert by_symbol["fy"] == "FY2024-25"


def test_unknown_company(tools):
    assert "error" in tools.get_financial_summary("NOPE", 2025)


def test_trigger_years_include_india_rules(tools):
    rows = {r["company"]: r for r in tools.list_trigger_years()}
    rel = " ".join(rows["RELIANCE"]["trigger_reasons"])
    assert "Exceptional items" in rel and "Promoter pledge" in rel and "rating" in rel.lower()
    bank = " ".join(rows["HDFCBANK"]["trigger_reasons"])
    assert "Gross NPA" in bank and "CRAR" in bank


def test_trigger_analysis_file(tools):
    d = tools.get_trigger_analysis("RELIANCE", 2025)
    assert d["final_summary"] == "x" and "pipeline_messages" not in d
    assert "error" in tools.get_trigger_analysis("RELIANCE", 2024)


def test_compare_rejects_unknown_metric(tools):
    assert "error" in tools.compare_companies("revenue; DROP TABLE financials", 2025)[0]
    ranked = tools.compare_companies("net_income", 2025)
    assert {r["company"] for r in ranked} == {"RELIANCE", "HDFCBANK"}


def test_india_signals_and_peers(tools):
    sig = tools.get_india_signals("RELIANCE", 2025)
    assert sig[0]["signal_type"] == "rating_action" and sig[0]["agency"] == "ICRA"
    peers = tools.list_sector_peers("HDFCBANK")
    assert peers["template"] == "bank" and "ICICIBANK" in peers["peers"]


def test_benchmarks_have_repo_rate(tools):
    b = tools.get_benchmarks("FY2024-25")
    assert b["fy"] == "FY2024-25"
    assert b["repo_rate_start_pct"] == pytest.approx(6.5)


def test_search_large_changes_whitelist(tools):
    assert "error" in tools.search_large_changes("revenue) OR 1=1 --")[0]
    hits = tools.search_large_changes("net_income_yoy_pct", 30)
    assert any(h["company"] == "RELIANCE" for h in hits)


def test_answers_are_redacted():
    assert "Mehta" not in qa._finalise("Arvind Mehta, Chief Financial Officer, resigned in FY2024-25.")


def test_parse_action_handles_nested_json():
    tool, args = qa._parse_action('Action: compare_quarter\nActionInput: {"period": "Q2 FY27", "extra": {"a": 1}}')
    assert tool == "compare_quarter"
    assert args == {"period": "Q2 FY27", "extra": {"a": 1}}
