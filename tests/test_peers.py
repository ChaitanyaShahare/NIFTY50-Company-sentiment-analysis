"""Industry peer & competition selection, online cache persistence, DB loading, and report integration."""
import sqlite3

from src import config
from src.common.fiscal import Period
from src.market import peers


def test_industry_competition_selection_for_banks():
    comp = config.competition_peers("HDFCBANK")
    assert comp["industry"] == "Private Sector Banks"
    assert comp["direct_competitors"][:2] == ["ICICIBANK", "AXISBANK"]
    assert "KOTAKBANK" in comp["direct_competitors"]
    assert config.sector_peers("HDFCBANK")[:3] == ["ICICIBANK", "AXISBANK", "KOTAKBANK"]
    # Fine-grained industry separates consumer NBFCs vs exchange operator in diversified_financials
    assert config.industry_for("BAJFINANCE") != config.industry_for("BSE")


def test_discover_peers_offline_and_online_merge(monkeypatch):
    def fake_gemini(prompt, **kwargs):
        return {
            "data": {
                "industry": "Private Sector & Universal Banks",
                "selection_rationale": "HDFCBANK competes directly with ICICIBANK and AXISBANK in retail & corporate banking.",
                "peers": [
                    {"symbol": "ICICIBANK", "name": "ICICI Bank", "relation": "direct_competitor",
                     "rationale": "Primary private universal bank rival."},
                    {"symbol": "AXISBANK", "name": "Axis Bank", "relation": "direct_competitor",
                     "rationale": "Large private bank peer competing on CASA & retail loans."},
                ],
            },
            "sources": ["https://example.invalid/banks"],
        }

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(peers, "_gemini_grounded", fake_gemini)
    res = peers.discover_peers_and_competitors("HDFCBANK", max_peers=4, use_online=True, use_llm=True)
    assert [p["symbol"] for p in res["peers"]] == ["ICICIBANK", "AXISBANK", "KOTAKBANK", "SBIN"]
    assert res["peers"][0]["relation"] == "direct_competitor"
    assert res["peers"][3]["relation"] == "industry_peer"
    assert res["peers"][0]["rationale"] == "Primary private universal bank rival."
    assert "https://example.invalid/banks" in res["sources"]


def test_sync_load_db_and_report_render(tmp_path, monkeypatch):
    sample_periods = [Period(2027, 1), Period(2027, 2)]

    def fake_yahoo(sym, template="corporate", periods=None, fetch_prices=True, prices_dir=None):
        return {
            "market_data": {"name": sym, "market_cap_cr": 850000.0, "trailing_pe": 19.0,
                            "price_to_book": 2.9, "roe_pct": 16.5, "roa_pct": 2.1},
            "annual_metrics": {
                "2026": {"year": 2026, "fy_label": "FY2025-26", "net_interest_income": 78000.0,
                         "net_income": 46000.0, "nim_pct": 4.2, "gross_npa_pct": 1.8, "roe_pct": 16.5,
                         "source": "Yahoo Finance"},
            },
            "quarterly_metrics": [
                {"period": "FY2027Q2", "fy_end": 2027, "quarter": 2, "label": "Q2 FY2026-27",
                 "net_interest_income": 21000.0, "net_income": 12500.0, "top_line_yoy_pct": 9.5,
                 "core_profit_yoy_pct": 12.1, "nim_pct": 4.1, "return_pct": 4.2,
                 "tone_score": 0.45, "tone_summary": "Stable margins and healthy asset quality.",
                 "source": "Yahoo Finance"},
            ],
            "sources": ["Yahoo Finance"],
        }

    monkeypatch.setattr(peers, "fetch_yahoo_peer", fake_yahoo)
    monkeypatch.setattr(peers, "search_online_peer_intel",
                        lambda *a, **k: {"recent_developments": [{"title": "Strong quarter"}],
                                         "competitive_summary": "Steady loan & deposit growth.",
                                         "sources": ["https://example.invalid/news"]})

    peers_dir = tmp_path / "peers"
    payload = peers.sync_peer_data(
        "HDFCBANK", max_peers=2, periods=sample_periods, latest_fy=2026,
        refresh=True, use_online=True, use_llm=False, peers_dir=peers_dir, verbose=False,
    )
    assert [p["symbol"] for p in payload["peers"]] == ["ICICIBANK", "AXISBANK"]

    db_path = tmp_path / "knowledge.db"
    with sqlite3.connect(db_path) as conn:
        n = peers.load_into_db(conn, peers_dir=peers_dir)
    assert n == 2

    import sys
    sys.path[:0] = [str(config.ROOT_DIR / "reports"), str(config.ROOT_DIR)]
    import report_data as rd
    import generate_sentiment_pdf as gsp

    monkeypatch.setattr(rd, "DB_PATH", db_path)
    loaded = rd.load_peer_competition("HDFCBANK")
    assert [p["symbol"] for p in loaded["peers"]] == ["ICICIBANK", "AXISBANK"]

    sec = gsp.pg_peers(
        config.get_company("HDFCBANK"),
        Period(2027, 2),
        rec={"company": "HDFCBANK", "period": "FY2027Q2", "fy_end": 2027, "quarter": 2,
             "price": {"return_pct": 2.5}, "quarterly": {"tone": {"net_tone": 0.55}}},
        peer_bundle=loaded,
    )
    assert sec
