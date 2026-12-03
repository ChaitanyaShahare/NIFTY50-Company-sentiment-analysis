"""Quarterly share-price feature: prices, move classification, explanations, record store, runner, report."""
import sqlite3
from datetime import date, timedelta

import pytest

from src import config
from src.common.fiscal import Period
from src.market import moves as mv
from src.market import prices as px
from src.quarterly import runner, store


def _series(start: date, end: date, start_px: float, daily_pct: float):
    """Weekday closes growing by a fixed daily percentage."""
    out, d, v = [], start, start_px
    while d <= end:
        if d.weekday() < 5:
            out.append((d, round(v, 4)))
            v *= 1 + daily_pct / 100
        d += timedelta(days=1)
    return out


# ── Prices ────────────────────────────────────────────────────────────────────

def test_read_series_handles_nse_style_export(tmp_path):
    p = tmp_path / "X.csv"
    p.write_text('Date,Open,Close Price\n"31-Mar-2025",1,"1,234.50"\n"28-Mar-2025",1,"1,200.00"\n',
                 encoding="utf-8")
    assert px.read_series(p) == [(date(2025, 3, 28), 1200.0), (date(2025, 3, 31), 1234.5)]


def test_own_export_wins_over_yahoo_cache(tmp_path):
    px.write_series(tmp_path / "yahoo" / "TCS.csv", [(date(2025, 1, 1), 1.0)])
    assert px.load_series("TCS", tmp_path)[1].startswith("Yahoo")
    px.write_series(tmp_path / "TCS.csv", [(date(2025, 1, 1), 2.0)])
    series, source = px.load_series("TCS", tmp_path)
    assert series == [(date(2025, 1, 1), 2.0)] and source.startswith("your export")
    assert px.fetch_yahoo(["TCS"], date(2025, 1, 1), date(2025, 3, 31), tmp_path) == {"TCS": "skipped (own export)"}
    assert px.load_series("NOPE", tmp_path) == ([], "")


def test_yahoo_tickers():
    assert px.yahoo_ticker("TCS") == "TCS.NS"
    assert px.yahoo_ticker(px.INDEX) == "^NSEI"


def test_quarter_price_return_and_completeness():
    s = _series(date(2024, 12, 1), date(2025, 7, 15), 100.0, 0.1)
    q4 = px.quarter_price(s, Period(2025, 4), today=date(2025, 6, 1))     # Jan–Mar 2025
    base = next(v for d, v in reversed(s) if d <= date(2024, 12, 31))
    end = next(v for d, v in reversed(s) if d <= date(2025, 3, 31))
    assert q4.return_pct == round((end / base - 1) * 100, 2)
    assert q4.complete and q4.end_date == "2025-03-31" and q4.max_drawdown_pct == 0.0
    assert len(q4.biggest_moves) == 3 and q4.trading_days > 55
    # A quarter that has not ended is not complete
    assert not px.quarter_price(s, Period(2026, 1), today=date(2025, 6, 1)).complete
    # No data before the quarter → no return
    assert px.quarter_price(s, Period(2025, 2), today=date(2025, 6, 1)).return_pct is None


def test_quarter_price_drawdown():
    s = [(date(2025, 3, 31), 100.0), (date(2025, 4, 30), 120.0), (date(2025, 5, 30), 90.0),
         (date(2025, 6, 30), 110.0)]
    q = px.quarter_price(s, Period(2026, 1), today=date(2025, 8, 1))
    assert q.return_pct == 10.0 and q.max_drawdown_pct == -25.0 and q.high == 120.0 and q.low == 90.0


# ── Classification ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ret,nifty,sector,expected", [
    (1.0, 0.5, None, "flat"),
    (-8.0, -7.0, None, "market"),
    (-16.3, -3.6, -14.9, "sector"),
    (-10.3, -0.5, -16.5, "stock_up"),       # fell, but less than its sector
    (1.5, -5.2, 8.9, "stock_down"),         # beat NIFTY 50, trailed its sector
    (12.0, 2.0, None, "stock_up"),          # no sector peers: judged against NIFTY 50
    (None, 2.0, None, "no_data"),
])
def test_classify(ret, nifty, sector, expected):
    assert mv.classify(ret, nifty, sector) == expected


def test_day_kind():
    assert mv.day_kind(-4.0, -1.5, None) == "market-wide day"
    assert mv.day_kind(5.0, 0.2, 3.0) == "sector-wide day"
    assert mv.day_kind(-6.0, 0.3, 0.1) == "stock-specific day"
    assert mv.day_kind(1.2, 0.3, 0.1) == "day move"


def test_clean_citations_drops_unknown_ids():
    assert mv._clean_citations("Fell 5% [E1] on results [E9].", {"E1", "E2"}) == "Fell 5% [E1] on results ."


def test_explain_rules_only_without_llm():
    item = {"period": "FY2026Q1", "label": "Q1 FY2025-26", "driver": "market",
            "price": {"return_pct": -8.0}, "bench": {"nifty_return_pct": -7.0, "sector_return_pct": None},
            "evidence": [{"id": "E1", "text": "Share price -8.0%"}]}
    text, source = mv.explain("TCS", [item], use_llm=False)["FY2026Q1"]
    assert source == "rules" and text


@pytest.mark.parametrize("reply", [
    '{"quarters": [{"period": "FY2026Q1", "explanation": "Moved with the market [E1] [E7]."}]}',
    '[{"period": "FY2026Q1", "explanation": "Moved with the market [E1] [E7]."}]',
])
def test_explain_accepts_both_reply_shapes(monkeypatch, reply):
    monkeypatch.setattr(mv, "gemini", lambda *a, **k: reply)
    item = {"period": "FY2026Q1", "label": "Q1 FY2025-26", "driver": "market",
            "price": {"return_pct": -8.0}, "bench": {"nifty_return_pct": -7.0, "sector_return_pct": None},
            "evidence": [{"id": "E1", "text": "Share price -8.0%"}]}
    text, source = mv.explain("TCS", [item], use_llm=True)["FY2026Q1"]
    assert source == "gemini" and text == "Moved with the market [E1] ."


# ── Store ─────────────────────────────────────────────────────────────────────

def _rec(period: str, complete=True):
    p = Period(int(period[2:6]), int(period[-1]))
    return {"company": "TCS", "period": period, "fy_end": p.fy_end, "quarter": p.quarter, "label": p.label,
            "complete": complete, "price": {"return_pct": 1.0, "biggest_moves": []},
            "benchmarks": {"nifty_return_pct": 0.5}, "move": {"driver": "flat", "evidence": []}}


def test_store_keeps_created_at_and_lists_complete_periods(tmp_path):
    store.save_record(_rec("FY2026Q2"), tmp_path)
    created = store.load_record("TCS", Period(2026, 2), tmp_path)["created_at"]
    store.save_record(_rec("FY2026Q1"), tmp_path)
    store.save_record(_rec("FY2026Q3", complete=False), tmp_path)
    store.save_record(_rec("FY2026Q2"), tmp_path)
    assert store.load_record("TCS", Period(2026, 2), tmp_path)["created_at"] == created
    assert store.periods_on_file("TCS", tmp_path) == ["FY2026Q1", "FY2026Q2"]
    assert store.periods_on_file("TCS", tmp_path, complete_only=False)[-1] == "FY2026Q3"

    conn = sqlite3.connect(":memory:")
    assert store.load_into_db(conn, tmp_path) == 3
    assert store.load_into_db(conn, tmp_path) == 3          # upsert, no duplicates
    assert conn.execute("SELECT COUNT(*) FROM quarterly_price_moves").fetchone()[0] == 3


# ── Runner ────────────────────────────────────────────────────────────────────

def test_latest_ended_quarter_and_window():
    assert runner.latest_ended_quarter(date(2026, 12, 3)) == Period(2027, 2)
    assert runner.latest_ended_quarter(date(2026, 4, 1)) == Period(2026, 4)
    w = runner.window(Period(2027, 2))
    assert len(w) == 8 and w[0].key == "FY2025Q3" and w[-1].key == "FY2027Q2"
    assert runner.results_deadline(Period(2026, 4)) == date(2026, 5, 30)


@pytest.fixture
def offline_dirs(tmp_path, monkeypatch):
    prices = tmp_path / "prices"
    monkeypatch.setattr(config, "PRICES_DIR", prices)
    monkeypatch.setattr(config, "QUARTERLY_DIR", tmp_path / "quarterly")
    monkeypatch.setattr(config, "QUARTERLY_RECORDS_DIR", tmp_path / "quarterly" / "records")
    span = (date(2024, 6, 1), date(2026, 10, 15))
    for sym, drift in [("TCS", 0.15), (px.INDEX, 0.02)] + [(s, -0.03) for s in config.sector_peers("TCS")]:
        px.write_series(prices / f"{sym}.csv", _series(*span, 100.0, drift))
    return tmp_path


def test_runner_appends_only_missing_quarters(offline_dirs):
    kw = dict(companies=["TCS"], fetch=False, use_llm=False, db_path=offline_dirs / "none.db", verbose=False)
    first = runner.run_quarterly(target=Period(2027, 1), today=date(2026, 12, 3), **kw)
    assert first.added["TCS"] == [p.key for p in runner.window(Period(2027, 1))]
    rec = store.load_record("TCS", Period(2026, 3))
    assert rec["move"]["driver"] == "stock_up" and rec["move"]["explanation_source"] == "rules"

    # Next quarter: only the new one is built; the rest are kept
    second = runner.run_quarterly(target=Period(2027, 2), today=date(2026, 12, 3), **kw)
    assert second.added == {"TCS": ["FY2027Q2"]} and len(second.kept["TCS"]) == 7

    again = runner.run_quarterly(target=Period(2027, 2), today=date(2026, 12, 3), **kw)
    assert again.n_added == 0
    redo = runner.run_quarterly(target=Period(2027, 2), today=date(2026, 12, 3), refresh_latest=True, **kw)
    assert redo.added == {"TCS": ["FY2027Q2"]}
    assert (offline_dirs / "quarterly" / "runs.csv").exists()


def test_runner_refuses_quarter_not_ended(offline_dirs):
    with pytest.raises(ValueError):
        runner.run_quarterly(target=Period(2027, 3), companies=["TCS"], fetch=False, use_llm=False,
                             today=date(2026, 12, 3), verbose=False)


# ── Report section ────────────────────────────────────────────────────────────

def test_share_price_section_builds(offline_dirs):
    import generate_pdf_report as gpr

    runner.run_quarterly(target=Period(2027, 2), companies=["TCS"], fetch=False, use_llm=False,
                         today=date(2026, 12, 3), db_path=offline_dirs / "none.db", verbose=False)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    store.load_into_db(conn)
    rows = [dict(r) for r in conn.execute("SELECT * FROM quarterly_price_moves ORDER BY fy_end, quarter")]
    import json
    for r in rows:
        for k in ("evidence", "biggest_moves", "sector_peers"):
            r[k] = json.loads(r[k])
    flow = gpr.pg_share_price(config.get_company("TCS"), rows)
    assert len(flow) > 5
    assert gpr.pg_share_price(config.get_company("TCS"), []) == []
