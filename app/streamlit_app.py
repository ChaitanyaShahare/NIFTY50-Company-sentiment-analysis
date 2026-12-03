"""
Streamlit dashboard — NIFTY 50 annual report analysis.

Run from the repository root:
    streamlit run app/streamlit_app.py

All amounts are ₹ crore (consolidated unless stated); fiscal years run April–March.
"""
import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.common.fiscal import fy_label  # noqa: E402
from src.common.units import format_inr  # noqa: E402

st.set_page_config(page_title="NIFTY 50 Annual Report Analysis", page_icon="📊",
                   layout="wide", initial_sidebar_state="expanded")

DB_PATH = config.DB_PATH
AGENT_DIR = config.AGENT_OUTPUT_DIR
UNIVERSE = config.load_universe()

CLASS_COLOR = {"directly_supported": "#1e8e3e", "possible": "#f57c00", "insufficient_evidence": "#9e9e9e"}
CLASS_LABEL = {"directly_supported": "✔ Confirmed", "possible": "~ Possible", "insufficient_evidence": "? No evidence"}


# ── Data loaders ──────────────────────────────────────────────────────────────

def _query(sql: str, params=()) -> pd.DataFrame:
    if not DB_PATH.exists():
        return pd.DataFrame()
    with sqlite3.connect(DB_PATH) as conn:
        try:
            return pd.read_sql(sql, conn, params=params)
        except Exception:  # noqa: BLE001 — table not built yet
            return pd.DataFrame()


@st.cache_data
def load_all_financials() -> pd.DataFrame:
    df = _query("SELECT * FROM financials ORDER BY company, year")
    if not df.empty:
        df["fy"] = df["year"].map(lambda y: fy_label(int(y)))
    return df


@st.cache_data
def load_trigger_years() -> dict:
    df = _query("SELECT company, year, trigger_reasons FROM trend_flags"
                " WHERE is_trigger_year=1 AND data_quality_suspect=0 ORDER BY company, year")
    out: dict = {}
    for r in df.itertuples():
        try:
            reasons = json.loads(r.trigger_reasons or "[]")
        except ValueError:
            reasons = [r.trigger_reasons]
        out.setdefault(r.company, []).append({"year": int(r.year), "reasons": reasons})
    return out


@st.cache_data
def load_signals(company: str) -> pd.DataFrame:
    return _query("SELECT year, signal_type, description, amount_cr, value_pct, direction, severity,"
                  " agency, section, page FROM india_signals WHERE company=? ORDER BY year, signal_type",
                  (company,))


def load_agent_output(company: str, year: int):
    p = AGENT_DIR / f"{company}_{year}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None


# ── Charts ────────────────────────────────────────────────────────────────────

def revenue_pat_chart(df_co: pd.DataFrame, trigger_yrs: list) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(go.Bar(x=df_co["fy"], y=df_co["revenue"], name="Revenue from operations",
                         marker_color="#1a73e8", opacity=0.85))
    fig.add_trace(go.Bar(x=df_co["fy"], y=df_co["net_income"], name="PAT",
                         marker_color="#34a853", opacity=0.85))
    fig.add_trace(go.Scatter(x=df_co["fy"], y=df_co["net_margin_pct"], name="Net margin %", yaxis="y2",
                             mode="lines+markers", line=dict(color="#ea4335", width=2)))
    for t in trigger_yrs:
        fig.add_vline(x=fy_label(t["year"]), line_dash="dot", line_color="#f57c00")
    fig.update_layout(barmode="group", yaxis=dict(title="₹ crore"),
                      yaxis2=dict(title="Net margin %", overlaying="y", side="right", ticksuffix="%"),
                      xaxis=dict(type="category"), legend=dict(orientation="h", y=1.1), height=380,
                      margin=dict(l=0, r=0, t=40, b=0), hovermode="x unified", plot_bgcolor="white")
    return fig


def cashflow_chart(df_co: pd.DataFrame, trigger_yrs: list) -> go.Figure:
    fig = go.Figure()
    for col, name, color in (("operating_cash_flow", "Operating", "#1a73e8"),
                             ("investing_cash_flow", "Investing", "#ea4335"),
                             ("financing_cash_flow", "Financing", "#fbbc04")):
        fig.add_trace(go.Scatter(x=df_co["fy"], y=df_co[col], name=name, mode="lines+markers",
                                 line=dict(color=color, width=2)))
    for t in trigger_yrs:
        fig.add_vline(x=fy_label(t["year"]), line_dash="dot", line_color="#f57c00")
    fig.update_layout(yaxis_title="₹ crore", xaxis=dict(type="category"), height=300,
                      margin=dict(l=0, r=0, t=20, b=0), legend=dict(orientation="h", y=1.08),
                      plot_bgcolor="white", hovermode="x unified")
    return fig


# ── Sidebar ───────────────────────────────────────────────────────────────────

lo, hi = config.DEFAULT_FY_RANGE
with st.sidebar:
    st.title("📊 NIFTY 50 Analysis")
    st.caption(f"Annual reports & BRSR · {fy_label(lo)} – {fy_label(hi)} · ₹ crore")
    st.divider()
    symbols = config.all_symbols()
    selected = st.selectbox("Company", symbols, format_func=lambda s: UNIVERSE[s].display,
                            index=symbols.index("RELIANCE") if "RELIANCE" in symbols else 0)
    st.divider()
    page = st.radio("View", ["Company analysis", "Sector peers & NIFTY 50", "Ask the query agent"])

df_all = load_all_financials()
trigger_years = load_trigger_years()
if df_all.empty and page != "Ask the query agent":
    st.warning("The knowledge base is empty. Run the ingestion, extraction and knowledge-base "
               "stages first (see README).")
    st.stop()

company = UNIVERSE[selected]

# ── Company analysis ──────────────────────────────────────────────────────────

if page == "Company analysis":
    df_co = df_all[df_all["company"] == selected].sort_values("year")
    trigs = trigger_years.get(selected, [])
    st.header(company.display)
    st.caption(f"{company.sector} · reporting entity: {company.reporting_entity} · template: {company.template}"
               + (f" · note: {company.notes}" if company.notes else ""))

    if df_co.empty:
        st.info("No extracted records for this company yet.")
        st.stop()

    latest = df_co.iloc[-1]
    bm_return = config.nifty_fy_return_pct(int(latest["year"]))
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric(f"Revenue ({latest['fy']})", format_inr(latest["revenue"]))
    c2.metric("PAT", format_inr(latest["net_income"]))
    c3.metric("Net margin", f"{latest['net_margin_pct']:.1f}%" if pd.notna(latest["net_margin_pct"]) else "n/a")
    c4.metric("NIFTY 50 FY return", f"{bm_return:+.1f}%" if bm_return is not None else "n/a")
    c5.metric("Trigger years", len(trigs))

    st.subheader("Revenue from operations, PAT and margin")
    st.plotly_chart(revenue_pat_chart(df_co, trigs), width="stretch")
    st.subheader("Cash flows")
    st.plotly_chart(cashflow_chart(df_co, trigs), width="stretch")

    if company.template in ("bank", "nbfc"):
        cols = ["fy", "net_interest_income", "net_income", "advances", "gross_npa_pct", "net_npa_pct",
                "capital_adequacy_ratio_pct", "nim_pct"]
        names = ["FY", "NII", "PAT", "Advances", "GNPA %", "NNPA %", "CRAR %", "NIM %"]
    elif company.template == "insurer":
        cols = ["fy", "gross_written_premium", "net_premium", "net_income", "vnb_margin_pct", "solvency_ratio"]
        names = ["FY", "GWP", "Net premium", "PAT", "VNB margin %", "Solvency (x)"]
    else:
        cols = ["fy", "revenue", "ebitda", "exceptional_items", "net_income", "operating_cash_flow",
                "total_debt", "contingent_liabilities", "net_margin_pct"]
        names = ["FY", "Revenue", "EBITDA", "Exceptional", "PAT", "OCF", "Borrowings", "Contingent liab.",
                 "Margin %"]
    st.subheader("Key metrics (₹ crore, consolidated)")
    st.dataframe(df_co[cols].set_axis(names, axis=1).set_index("FY").round(2), width="stretch")

    sig = load_signals(selected)
    st.subheader("Governance & regulatory signals")
    if sig.empty:
        st.info("No India-specific signals detected in the processed filings.")
    else:
        sig["FY"] = sig["year"].map(lambda y: fy_label(int(y)))
        st.dataframe(sig[["FY", "signal_type", "description", "amount_cr", "value_pct", "severity",
                          "agency", "section", "page"]], width="stretch", hide_index=True)

    st.subheader(f"Trigger-year analyses ({len(trigs)})")
    if not trigs:
        st.info("No trigger years detected for the loaded fiscal years.")
    else:
        labels = [f"{fy_label(t['year'])}: {', '.join(t['reasons'][:2])}" for t in trigs]
        idx = st.selectbox("Trigger year", range(len(trigs)), format_func=lambda i: labels[i])
        trig = trigs[idx]
        st.markdown("**Detected signals:** " + " · ".join(f"`{r}`" for r in trig["reasons"]))
        out = load_agent_output(selected, trig["year"])
        if not out:
            st.warning(f"No agent analysis for {selected} {fy_label(trig['year'])}. Run scripts/run/run_agents.py.")
        else:
            if out.get("final_summary"):
                st.info(out["final_summary"])
            for b in out.get("insight_bullets", []):
                st.write(f"• {b}")
            with st.expander("Detailed explanations"):
                for exp in out.get("trigger_explanations", []):
                    cls = exp.get("classification", "insufficient_evidence")
                    color = CLASS_COLOR.get(cls, "#9e9e9e")
                    quote = exp.get("quote") or ""
                    st.markdown(
                        f'<div style="border-left:4px solid {color};padding:8px 14px;margin-bottom:12px;'
                        f'background:#fafafa"><span style="color:{color};font-size:.8em;font-weight:600">'
                        f'{CLASS_LABEL.get(cls, cls)}</span><strong style="display:block;margin:4px 0">'
                        f'{exp.get("change", "")}</strong><p style="font-size:.9em;margin:0 0 6px">'
                        f'{exp.get("narrative") or exp.get("direct_cause", "")}</p>'
                        + (f'<em style="font-size:.8em;color:#666">"{quote}"</em>' if quote else "")
                        + "</div>", unsafe_allow_html=True)
            risks = out.get("risk_flags", [])
            if risks:
                with st.expander(f"Risk flags ({len(risks)})"):
                    for r in risks:
                        st.write(f"**[{r.get('severity')}] {r.get('title')}** — {r.get('evidence', '')}")

# ── Sector peers & NIFTY 50 ───────────────────────────────────────────────────

elif page == "Sector peers & NIFTY 50":
    peers = [selected] + config.sector_peers(selected)
    st.header(f"Sector peers — {company.peer_group.replace('_', ' ')}")
    years = sorted(df_all["year"].unique())
    year = st.select_slider("Fiscal year", options=years, value=years[-1], format_func=lambda y: fy_label(int(y)))
    df_y = df_all[(df_all["year"] == year) & (df_all["company"].isin(peers))]
    snap = df_y[["company", "revenue", "net_income", "operating_cash_flow", "net_margin_pct"]].copy()
    snap.columns = ["Symbol", "Revenue (₹ cr)", "PAT (₹ cr)", "OCF (₹ cr)", "Net margin %"]
    st.dataframe(snap.set_index("Symbol").round(1), width="stretch")

    st.subheader("Revenue indexed to the first loaded year (= 100)")
    fig = go.Figure()
    for sym in peers:
        d = df_all[df_all["company"] == sym].sort_values("year").dropna(subset=["revenue"])
        if d.empty or not d["revenue"].iloc[0]:
            continue
        fig.add_trace(go.Scatter(x=d["fy"], y=d["revenue"] / d["revenue"].iloc[0] * 100, name=sym,
                                 mode="lines+markers"))
    fig.add_hline(y=100, line_dash="dot", line_color="gray")
    fig.update_layout(yaxis_title="Index", xaxis=dict(type="category"), height=400,
                      plot_bgcolor="white", hovermode="x unified")
    st.plotly_chart(fig, width="stretch")

    st.subheader("Macro context")
    rows = []
    for y in years:
        y = int(y)
        rows.append({"FY": fy_label(y), "NIFTY 50 price return %": config.nifty_fy_return_pct(y),
                     "Repo rate at 31 March %": config.repo_rate_on(pd.Timestamp(y, 3, 31).date())})
    st.dataframe(pd.DataFrame(rows).set_index("FY"), width="stretch")
    st.caption("Sources: config/benchmarks (see docs/DATA_SOURCES.md). Blank = not verified.")

    st.subheader("Trigger years per constituent")
    counts = {s: len(trigger_years.get(s, [])) for s in config.all_symbols()}
    fig_bar = go.Figure(go.Bar(x=list(counts), y=list(counts.values()), marker_color="#1a73e8"))
    fig_bar.update_layout(yaxis_title="Trigger years", height=350, xaxis_tickangle=-60, plot_bgcolor="white")
    st.plotly_chart(fig_bar, width="stretch")

# ── Query agent ───────────────────────────────────────────────────────────────

else:
    st.header("Query agent")
    st.caption("Ask about NIFTY 50 financials, triggers, governance signals and peers. Answers are analysis, "
               "not investment advice.")
    query = st.text_input("Your question", placeholder="e.g. Which IT services company had the highest "
                                                        "PAT growth in FY2024-25?")
    if st.button("Ask", type="primary") and query:
        with st.spinner("Thinking..."):
            try:
                from dotenv import load_dotenv
                load_dotenv(ROOT / ".env")
                from src.agents.query_agent import QueryAgent
                st.markdown(QueryAgent().ask(query))
            except Exception as exc:  # noqa: BLE001
                st.error(f"Query agent error: {exc}")
                st.info("Set GEMINI_API_KEY in .env")
