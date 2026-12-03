"""
Daily closing prices and quarterly price statistics.

Sources, in priority order:

1. **Your own export**: data/prices/<SYMBOL>.csv (or NIFTY50.csv for the index),
   e.g. downloaded from the NSE or BSE website.  Needs a date column ("Date")
   and a close column ("Adj Close", "Close" or "Close Price").  Use prices
   adjusted for splits and bonus issues, or returns around those dates will be
   wrong.
2. **Yahoo Finance** via the optional `yfinance` package (`<SYMBOL>.NS`,
   `^NSEI` for NIFTY 50), adjusted for splits and bonuses.  Downloads are
   cached in data/prices/yahoo/ and only missing dates are fetched again.

Quarter return = last close of the quarter vs last close of the previous
quarter.  Quarters are Indian fiscal quarters (Q1 = Apr–Jun).
"""
from __future__ import annotations

import csv
import math
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .. import config
from ..common.fiscal import Period, prev_quarter, quarter_dates

INDEX = "NIFTY50"                       # pseudo-symbol for the NIFTY 50 index
YAHOO_INDEX_TICKER = "^NSEI"
Series = List[Tuple[date, float]]       # sorted (date, close)

_DATE_COLS = ("date", "Date", "DATE", "Timestamp")
_CLOSE_COLS = ("Adj Close", "adj_close", "Close", "close", "CLOSE", "Close Price", "close_price", "LTP")


def yahoo_ticker(symbol: str) -> str:
    return YAHOO_INDEX_TICKER if symbol == INDEX else f"{symbol}.NS"


# ── Reading and writing series ───────────────────────────────────────────────

def _parse_date(s: str) -> Optional[date]:
    s = s.strip()
    if len(s) >= 10 and s[4:5] == "-":          # ISO date, possibly with a time part
        s = s[:10]
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%b %d, %Y", "%d-%B-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _parse_num(s: str) -> Optional[float]:
    try:
        v = float(str(s).replace(",", "").strip())
        return v if math.isfinite(v) and v > 0 else None
    except ValueError:
        return None


def read_series(path: Path) -> Series:
    """Read a price CSV (any common NSE/BSE/Yahoo export layout) into sorted (date, close)."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        cols = {c.strip(): c for c in (reader.fieldnames or [])}
        dcol = next((cols[c] for c in _DATE_COLS if c in cols), None)
        ccol = next((cols[c] for c in _CLOSE_COLS if c in cols), None)
        if not dcol or not ccol:
            raise ValueError(f"{path.name}: need a date column and a close column, found {list(cols)}")
        out: Dict[date, float] = {}
        for row in reader:
            d, v = _parse_date(row.get(dcol) or ""), _parse_num(row.get(ccol) or "")
            if d and v:
                out[d] = v
    return sorted(out.items())


def write_series(path: Path, series: Series) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Date", "Close"])
        for d, v in series:
            w.writerow([d.isoformat(), f"{v:.4f}"])


def _manual_path(symbol: str, prices_dir: Path) -> Path:
    return prices_dir / f"{symbol.replace('&', 'and')}.csv"


def _cache_path(symbol: str, prices_dir: Path) -> Path:
    return prices_dir / "yahoo" / f"{symbol.replace('&', 'and')}.csv"


def load_series(symbol: str, prices_dir: Optional[Path] = None) -> Tuple[Series, str]:
    """(series, source) from your export if present, else the Yahoo cache; ([], '') if neither."""
    prices_dir = Path(prices_dir) if prices_dir else config.PRICES_DIR
    manual = _manual_path(symbol, prices_dir)
    if manual.exists():
        return read_series(manual), f"your export ({manual.name})"
    cache = _cache_path(symbol, prices_dir)
    if cache.exists():
        return read_series(cache), "Yahoo Finance (adjusted)"
    return [], ""


# ── Yahoo Finance ─────────────────────────────────────────────────────────────

def fetch_yahoo(symbols: Iterable[str], start: date, end: date,
                prices_dir: Optional[Path] = None) -> Dict[str, str]:
    """
    Download adjusted daily closes for `symbols` (plus nothing else) between
    `start` and `end` and merge them into the cache.  Symbols with your own
    export are skipped.  Returns {symbol: 'ok' | 'skipped (own export)' | error}.
    """
    prices_dir = Path(prices_dir) if prices_dir else config.PRICES_DIR
    status: Dict[str, str] = {}
    todo = []
    for s in symbols:
        if _manual_path(s, prices_dir).exists():
            status[s] = "skipped (own export)"
            continue
        cached = read_series(_cache_path(s, prices_dir)) if _cache_path(s, prices_dir).exists() else []
        have = {d for d, _ in cached}
        # Fetch only if the cache does not already cover the range (allowing for holidays)
        if cached and cached[0][0] <= start + timedelta(days=7) and cached[-1][0] >= end - timedelta(days=7):
            status[s] = "cached"
            continue
        todo.append((s, cached, have))
    if not todo:
        return status
    try:
        import yfinance as yf
    except ImportError:
        for s, _, _ in todo:
            status[s] = ("yfinance is not installed: pip install yfinance, or put an export in "
                         f"{_manual_path(s, prices_dir)}")
        return status

    tickers = {yahoo_ticker(s): s for s, _, _ in todo}
    df = yf.download(list(tickers), start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
                     auto_adjust=True, progress=False, threads=True, group_by="column")
    close = df["Close"] if "Close" in df else df
    for ticker, sym in tickers.items():
        s_cached = next(c for s, c, _ in todo if s == sym)
        try:
            col = close[ticker] if hasattr(close, "columns") and ticker in close.columns else close
            new = [(ts.date(), float(v)) for ts, v in col.dropna().items()]
        except Exception as exc:  # noqa: BLE001
            status[sym] = f"download failed: {exc}"
            continue
        if not new:
            status[sym] = "no data returned"
            continue
        merged = dict(s_cached)
        merged.update(new)
        write_series(_cache_path(sym, prices_dir), sorted(merged.items()))
        status[sym] = "ok"
    return status


# ── Quarter statistics ────────────────────────────────────────────────────────

@dataclass
class QuarterPrice:
    period: str
    start_date: str = ""            # last trading day of the previous quarter
    end_date: str = ""              # last trading day of this quarter
    start_close: Optional[float] = None
    end_close: Optional[float] = None
    return_pct: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    volatility_pct: Optional[float] = None       # annualised, from daily returns
    trading_days: int = 0
    biggest_moves: List[Dict] = field(default_factory=list)   # [{date, change_pct}]
    complete: bool = False                      # the quarter has ended and data reaches its end

    def to_dict(self) -> dict:
        return asdict(self)


def _last_on_or_before(series: Series, d: date) -> Optional[Tuple[date, float]]:
    best = None
    for dd, v in series:
        if dd <= d:
            best = (dd, v)
        else:
            break
    return best


def quarter_price(series: Series, period: Period, today: Optional[date] = None,
                  n_moves: int = 3) -> QuarterPrice:
    """Price statistics for one fiscal quarter."""
    today = today or date.today()
    q_start, q_end = quarter_dates(period.fy_end, period.quarter)
    _, prev_end = quarter_dates(*prev_quarter(period))
    out = QuarterPrice(period=period.key)
    base = _last_on_or_before(series, prev_end)
    inside = [(d, v) for d, v in series if q_start <= d <= q_end]
    if not base or not inside or base[0] < prev_end - timedelta(days=10):
        return out
    end = inside[-1]
    out.start_date, out.start_close = base[0].isoformat(), round(base[1], 4)
    out.end_date, out.end_close = end[0].isoformat(), round(end[1], 4)
    out.return_pct = round((end[1] / base[1] - 1) * 100, 2)
    out.high = round(max(v for _, v in inside), 4)
    out.low = round(min(v for _, v in inside), 4)
    peak, dd = base[1], 0.0
    for _, v in inside:
        peak = max(peak, v)
        dd = min(dd, v / peak - 1)
    out.max_drawdown_pct = round(dd * 100, 2)
    path = [base] + inside
    daily = [(path[i][0], path[i][1] / path[i - 1][1] - 1) for i in range(1, len(path))]
    out.trading_days = len(inside)
    if len(daily) > 1:
        mean = sum(r for _, r in daily) / len(daily)
        var = sum((r - mean) ** 2 for _, r in daily) / (len(daily) - 1)
        out.volatility_pct = round(math.sqrt(var) * math.sqrt(250) * 100, 1)
    out.biggest_moves = [{"date": d.isoformat(), "change_pct": round(r * 100, 2)}
                         for d, r in sorted(daily, key=lambda x: -abs(x[1]))[:n_moves]]
    out.complete = q_end < today and end[0] >= q_end - timedelta(days=7)
    return out


def latest_close_on_or_before(series: Series, d: date) -> Optional[float]:
    hit = _last_on_or_before(series, d)
    return hit[1] if hit else None
