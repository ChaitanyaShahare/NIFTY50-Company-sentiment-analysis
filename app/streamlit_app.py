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


@st.cache_data
def load_quarterly_tone() -> pd.DataFrame:
    df = _query("SELECT * FROM quarterly_tone ORDER BY company, period")
    if not df.empty:
        df["flags"] = df["flags"].map(lambda v: ", ".join(f.replace("_", " ") for f in json.loads(v or "[]")))
    return df


@st.cache_data
def load_topics(company: str, period: str) -> pd.DataFrame:
    return _query("SELECT topic, score, reason, evidence FROM topic_sentiment WHERE company=? AND period=?",
                  (company, period))


@st.cache_data
def load_flags(company: str, period: str) -> pd.DataFrame:
    return _query("SELECT label, severity, detail, evidence FROM quarterly_flags WHERE company=? AND period=?",
                  (company, period))


def tone_heatmap(tone: pd.DataFrame, periods: list, labels: dict) -> go.Figure:
    """Company × quarter, coloured by net tone, with the signal count in the cell."""
    companies = sorted(tone["company"].unique())
    z, text = [], []
    for c in companies:
        zr, tr = [], []
        for p in periods:
            r = tone[(tone["company"] == c) & (tone["period"] == p)]
            if r.empty:
                zr.append(None)
                tr.append("")
            else:
                r = r.iloc[0]
                zr.append(r["net_tone"])
                tr.append(f"{r['net_tone']:+.2f}" + (f" · {int(r['n_flags'])}" if r["n_flags"] else ""))
        z.append(zr)
        text.append(tr)
    fig = go.Figure(go.Heatmap(z=z, x=[labels[p] for p in periods], y=companies, text=text,
                               texttemplate="%{text}", colorscale="RdYlGn", zmin=-0.2, zmax=0.9,
                               colorbar=dict(title="Net tone"), hoverongaps=False))
    fig.update_layout(height=60 + 36 * len(companies), xaxis=dict(type="category"), plot_bgcolor="white",
                      yaxis=dict(autorange="reversed"), margin=dict(t=20))
    return fig


def tone_growth_chart(hist: pd.DataFrame) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(go.Bar(x=hist["label"], y=hist["core_profit_yoy_pct"], name="Core profit YoY %",
                         marker_color="#0D9488", opacity=0.5, yaxis="y2"))
    fig.add_trace(go.Bar(x=hist["label"], y=hist["top_line_yoy_pct"], name="Top line YoY %",
                         marker_color="#94A3B8", opacity=0.5, yaxis="y2"))
    fig.add_trace(go.Scatter(x=hist["label"], y=hist["net_tone"], name="Net tone", mode="lines+markers",
                             line=dict(color="#1B4FBE", width=3)))
    fig.update_layout(yaxis=dict(title="Net tone", range=[-1, 1]),
                      yaxis2=dict(title="Growth YoY %", overlaying="y", side="right"),
                      xaxis=dict(type="category"), height=360, plot_bgcolor="white", hovermode="x unified",
                      legend=dict(orientation="h", y=-0.2))
    return fig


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
    page = st.radio("View", ["Company analysis", "Quarterly tone", "Sector peers & NIFTY 50",
                             "Ask the query agent"])

df_all = load_all_financials()
trigger_years = load_trigger_years()
if df_all.empty and page not in ("Ask the query agent", "Quarterly tone"):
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

# ── Quarterly tone ────────────────────────────────────────────────────────────

elif page == "Quarterly tone":
    tone = load_quarterly_tone()
    st.header("Quarterly management tone")
    st.caption("Net tone from −1 to +1: FinBERT with phrase rules over the earnings call, press release and "
               "results text (call 50%, releases 30%, results 20%). Topic scores from −2 to +2 by Gemini, from "
               "the documents only. Covers the companies analysed so far. Analysis only; not investment advice.")
    if tone.empty:
        st.info("No quarterly sentiment yet. Run scripts/run/run_quarterly.py with documents filed under "
                "data/reports/<SYMBOL>/.")
        st.stop()
    periods = sorted(tone["period"].unique())
    labels = dict(zip(tone["period"], tone["label"]))
    st.subheader("Tone by company and quarter")
    st.plotly_chart(tone_heatmap(tone, periods, labels), width="stretch")
    st.caption("A number after the tone is the count of signals that quarter (sharp tone change, release vs "
               "call, Q&A vs remarks, uncertainty, tone vs growth, topic turn, lowest tone).")

    period = st.select_slider("Quarter", options=periods, value=periods[-1], format_func=lambda k: labels[k])
    q = tone[tone["period"] == period].sort_values("net_tone", ascending=False)
    cols = {"company": "Company", "net_tone": "Net tone", "change_qoq": "Change", "peer_rank": "Rank",
            "release_minus_call": "Release − call", "answers_minus_remarks": "Answers − remarks",
            "top_line_yoy_pct": "Top line YoY %", "core_profit_yoy_pct": "Core profit YoY %", "flags": "Signals"}
    st.subheader(f"Companies in {labels[period]}")
    st.dataframe(q[list(cols)].rename(columns=cols).set_index("Company").round(2), width="stretch")

    st.subheader("Company drill-down")
    analysed = sorted(q["company"])
    pick = st.selectbox("Company", analysed, index=analysed.index(selected) if selected in analysed else 0)
    hist = tone[tone["company"] == pick].sort_values("period")
    st.plotly_chart(tone_growth_chart(hist), width="stretch")
    row = q[q["company"] == pick].iloc[0]
    if row.get("summary"):
        st.info(row["summary"])
    topics = load_topics(pick, period)
    if not topics.empty:
        st.markdown(f"**Topics in {labels[period]}**")
        for t in topics.itertuples():
            color = "#16A34A" if (t.score or 0) > 0 else "#DC2626" if (t.score or 0) < 0 else "#64748B"
            st.markdown(f'<div style="border-left:4px solid {color};padding:6px 12px;margin-bottom:8px">'
                        f'<b>{t.topic}</b> <span style="color:{color}">'
                        f'{"—" if t.score is None or pd.isna(t.score) else f"{int(t.score):+d}"}</span><br>'
                        f'<span style="font-size:.9em">{t.reason or ""}</span>'
                        + (f'<br><em style="font-size:.8em;color:#666">“{t.evidence}”</em>' if t.evidence else "")
                        + "</div>", unsafe_allow_html=True)
    flags = load_flags(pick, period)
    if not flags.empty:
        st.markdown("**Signals**")
        for f in flags.itertuples():
            st.warning(f"**{f.label}** — {f.detail}")
            for e in [e for e in json.loads(f.evidence or "[]") if e.get("kind") in ("quote", "reason")][:2]:
                st.caption(f"“{e['text']}”" + (f" ({e['file']})" if e.get("file") else ""))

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
    st.caption("Ask about NIFTY 50 financials, triggers, governance signals, peers and quarterly tone. Answers are "
               "analysis, "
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
                st.info("Set GEMINI_API_KEY or ANTHROPIC_API_KEY in .env")
