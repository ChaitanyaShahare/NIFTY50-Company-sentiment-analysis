"""
Knowledge base builder.

Loads every CompanyYearRecord JSON and builds a SQLite database that the
query agent, report generator and dashboard read:

  companies      — one row per NIFTY 50 constituent (symbol, name, sector, template, peer group)
  financials     — one row per company × fiscal year; all monetary columns in ₹ crore
  standalone     — standalone figures kept apart from the consolidated primary basis
  events         — qualitative business events (no personal names)
  india_signals  — SEBI / pledge / RPT / contingent liability / tax / IBC / rating / auditor / KMP signals
  nlp_data       — sentiment, entities and evidence sentences
  operational_kpis — sector KPI values per company-year
  trend_flags    — YoY changes and trigger flags (filled by analysis.trend_analyzer)
  schema_version — one row: the schema version of this database
  quarterly_price_moves — share price per company-quarter with the evidence-based
                   explanation (loaded from data/quarterly/records/)

Every company-year table has `period` ('FY2025') and `period_type` ('annual')
columns, generated from `year`, so annual and quarterly data can be queried
the same way.

Usage:
    from src.knowledge.db_builder import build_knowledge_base
    build_knowledge_base()
"""
import json
import sqlite3
from pathlib import Path

from .. import config
from ..extraction.schema import NUMERIC_FIELDS

SCHEMA_VERSION = 2   # 2: period / period_type columns

# Generated from `year`: no insert code has to fill them.
PERIOD_COLS = ("period TEXT GENERATED ALWAYS AS ('FY' || year) VIRTUAL, "
               "period_type TEXT GENERATED ALWAYS AS ('annual') VIRTUAL")

RECORDS_DIR = config.RECORDS_DIR
KB_DIR = config.KNOWLEDGE_DIR
DB_PATH = config.DB_PATH

_META_COLS = ["company", "year", "fy_label", "statement_template", "basis",
              "currency", "unit", "reported_unit", "extraction_method"]
_BLOB_COLS = ["section_summaries", "risk_themes", "strategic_priorities",
              "missing_values", "validation_flags"]


def _financials_ddl() -> str:
    numeric = ",\n    ".join(f"{f} REAL" for f in NUMERIC_FIELDS)
    blobs = ",\n    ".join(f"{b} TEXT" for b in _BLOB_COLS)
    return f"""
CREATE TABLE IF NOT EXISTS financials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    year INTEGER NOT NULL,            -- fiscal END year (2025 = FY2024-25)
    {PERIOD_COLS},
    fy_label TEXT,
    statement_template TEXT,
    basis TEXT,                       -- consolidated | standalone
    currency TEXT,                    -- INR
    unit TEXT,                        -- crores
    reported_unit TEXT,               -- unit declared in the filing
    extraction_method TEXT,
    {numeric},
    {blobs},
    UNIQUE(company, year)
);"""


DDL = f"""
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL, note TEXT);

CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,          -- NSE symbol (kept as 'name' for query compatibility)
    company_name TEXT,
    reporting_entity TEXT,
    sector TEXT,
    statement_template TEXT,
    peer_group TEXT,
    kpi_pack TEXT,
    currency TEXT,
    unit TEXT
);
{_financials_ddl()}

CREATE TABLE IF NOT EXISTS standalone (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    year INTEGER NOT NULL,
    {PERIOD_COLS},
    metric TEXT NOT NULL,
    value REAL,
    UNIQUE(company, year, metric)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    year INTEGER NOT NULL,
    {PERIOD_COLS},
    event_type TEXT,
    description TEXT,
    section TEXT,
    sentiment TEXT,
    financial_links TEXT
);

CREATE TABLE IF NOT EXISTS india_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    year INTEGER NOT NULL,
    {PERIOD_COLS},
    signal_type TEXT,
    description TEXT,
    evidence TEXT,
    section TEXT,
    page INTEGER,
    amount_cr REAL,
    value_pct REAL,
    direction TEXT,
    severity TEXT,
    agency TEXT
);

CREATE TABLE IF NOT EXISTS operational_kpis (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    year INTEGER NOT NULL,
    {PERIOD_COLS},
    kpi TEXT NOT NULL,
    value REAL,
    unit TEXT,
    UNIQUE(company, year, kpi)
);

CREATE TABLE IF NOT EXISTS nlp_data (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    year INTEGER NOT NULL,
    {PERIOD_COLS},
    sentiment_pos REAL,
    sentiment_neg REAL,
    sentiment_neu REAL,
    top_positive TEXT,
    top_negative TEXT,
    entities TEXT,
    evidence TEXT,
    UNIQUE(company, year)
);

CREATE TABLE IF NOT EXISTS trend_flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    year INTEGER NOT NULL,
    {PERIOD_COLS},
    revenue_yoy_pct REAL,
    net_income_yoy_pct REAL,
    operating_income_yoy_pct REAL,
    total_debt_yoy_pct REAL,
    operating_cash_flow_yoy_pct REAL,
    net_margin_delta REAL,
    contingent_liabilities_yoy_pct REAL,
    promoter_pledge_delta_pp REAL,
    gross_npa_delta_pp REAL,
    is_revenue_spike INTEGER DEFAULT 0,
    is_revenue_drop INTEGER DEFAULT 0,
    is_profit_spike INTEGER DEFAULT 0,
    is_profit_drop INTEGER DEFAULT 0,
    is_debt_surge INTEGER DEFAULT 0,
    is_cashflow_concern INTEGER DEFAULT 0,
    is_exceptional_heavy INTEGER DEFAULT 0,
    is_contingent_rise INTEGER DEFAULT 0,
    is_pledge_rise INTEGER DEFAULT 0,
    is_rating_downgrade INTEGER DEFAULT 0,
    is_audit_modified INTEGER DEFAULT 0,
    is_asset_quality_stress INTEGER DEFAULT 0,
    is_trigger_year INTEGER DEFAULT 0,
    trigger_reasons TEXT,
    revenue_cagr_5y REAL,
    net_income_cagr_5y REAL,
    UNIQUE(company, year)
);

CREATE INDEX IF NOT EXISTS idx_financials_company_year ON financials(company, year);
CREATE INDEX IF NOT EXISTS idx_events_company_year     ON events(company, year);
CREATE INDEX IF NOT EXISTS idx_signals_company_year    ON india_signals(company, year);
CREATE INDEX IF NOT EXISTS idx_trend_company_year      ON trend_flags(company, year);
"""


def _ensure_db(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)
    if conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 0:
        conn.execute("INSERT INTO schema_version(version, note) VALUES(?, ?)",
                     (SCHEMA_VERSION, "period / period_type columns on company-year tables"))
    conn.commit()


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False)


def _insert_companies(conn: sqlite3.Connection) -> None:
    for c in config.load_universe().values():
        conn.execute(
            "INSERT OR REPLACE INTO companies(name, company_name, reporting_entity, sector,"
            " statement_template, peer_group, kpi_pack, currency, unit) VALUES(?,?,?,?,?,?,?,?,?)",
            (c.symbol, c.name, c.reporting_entity, c.sector, c.template,
             c.peer_group, c.kpi_pack, config.CURRENCY, config.BASE_UNIT),
        )


def _upsert_financials(conn: sqlite3.Connection, data: dict) -> None:
    cols = list(_META_COLS)
    vals = [data.get(c) for c in _META_COLS]
    for f in NUMERIC_FIELDS:
        cols.append(f)
        vals.append(data.get(f))
    for key in _BLOB_COLS:
        cols.append(key)
        v = data.get(key)
        vals.append(_j(v) if v else None)
    update = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in ("company", "year"))
    conn.execute(
        f"INSERT INTO financials({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})"
        f" ON CONFLICT(company, year) DO UPDATE SET {update}", vals)


def _insert_children(conn: sqlite3.Connection, data: dict) -> None:
    co, yr = data["company"], data["year"]
    for table in ("events", "india_signals", "standalone", "operational_kpis"):
        conn.execute(f"DELETE FROM {table} WHERE company=? AND year=?", (co, yr))

    for ev in data.get("key_events", []):
        conn.execute(
            "INSERT INTO events(company, year, event_type, description, section, sentiment, financial_links)"
            " VALUES(?,?,?,?,?,?,?)",
            (co, yr, ev.get("event_type"), ev.get("description"), ev.get("section"),
             ev.get("sentiment"), _j(ev.get("financial_links", []))))

    for s in data.get("india_signals", []):
        conn.execute(
            "INSERT INTO india_signals(company, year, signal_type, description, evidence, section, page,"
            " amount_cr, value_pct, direction, severity, agency) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (co, yr, s.get("signal_type"), s.get("description"), s.get("evidence"), s.get("section"),
             s.get("page"), s.get("amount_cr"), s.get("value_pct"), s.get("direction"),
             s.get("severity"), s.get("agency")))

    for metric, value in (data.get("standalone") or {}).items():
        if isinstance(value, (int, float)):
            conn.execute("INSERT OR REPLACE INTO standalone(company, year, metric, value) VALUES(?,?,?,?)",
                         (co, yr, metric, value))

    kpis = data.get("operational_kpis") or {}
    values = kpis.get("values", kpis) if isinstance(kpis, dict) else {}
    units = kpis.get("units", {}) if isinstance(kpis, dict) else {}
    for kpi, value in values.items():
        if isinstance(value, (int, float)):
            conn.execute("INSERT OR REPLACE INTO operational_kpis(company, year, kpi, value, unit)"
                         " VALUES(?,?,?,?,?)", (co, yr, kpi, value, units.get(kpi, "")))


def _upsert_nlp(conn: sqlite3.Connection, data: dict) -> None:
    s = data.get("nlp_sentiment") or {}
    conn.execute(
        "INSERT INTO nlp_data(company, year, sentiment_pos, sentiment_neg, sentiment_neu,"
        " top_positive, top_negative, entities, evidence) VALUES(?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(company, year) DO UPDATE SET sentiment_pos=excluded.sentiment_pos,"
        " sentiment_neg=excluded.sentiment_neg, sentiment_neu=excluded.sentiment_neu,"
        " top_positive=excluded.top_positive, top_negative=excluded.top_negative,"
        " entities=excluded.entities, evidence=excluded.evidence",
        (data["company"], data["year"], s.get("positive"), s.get("negative"), s.get("neutral"),
         _j(s.get("top_positive", [])), _j(s.get("top_negative", [])),
         _j(data.get("nlp_entities") or {}), _j(data.get("nlp_evidence") or [])))


def build_knowledge_base(records_dir: Path = RECORDS_DIR, db_path: Path = DB_PATH,
                         verbose: bool = True) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.unlink(missing_ok=True)           # fresh rebuild

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    _ensure_db(conn)
    _insert_companies(conn)

    files = sorted(Path(records_dir).glob("*.json"))
    if verbose:
        print(f"Building knowledge base from {len(files)} records ...")
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        _upsert_financials(conn, data)
        _insert_children(conn, data)
        _upsert_nlp(conn, data)
    conn.commit()

    # Quarterly history lives in its own append-only record files; reload it every build.
    from ..quarterly.store import load_into_db as _load_quarterly
    _load_quarterly(conn)

    # Discovered industry peers & competition (Yahoo Finance + web search cache)
    from ..market.peers import load_into_db as _load_peers
    _load_peers(conn)

    if verbose:
        for table in ("companies", "financials", "standalone", "events", "india_signals",
                      "operational_kpis", "nlp_data", "quarterly_price_moves", "quarterly_financials", "quarterly_flags",
                      "quarterly_tone", "peer_competitors", "peer_financials", "peer_quarterly"):
            (n,) = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            print(f"  {table:<17} {n} rows")
        print(f"\nKnowledge base saved to: {db_path}\n")
    return conn
