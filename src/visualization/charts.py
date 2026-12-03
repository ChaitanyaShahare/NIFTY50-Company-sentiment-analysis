"""
Plotly charts for the NIFTY 50 knowledge base.  Values are in ₹ crore and
the x-axis uses Indian fiscal-year labels (FY2024-25).

Charts produced (in config.CHARTS_DIR):
  revenue_trends_<peer_group>.html   Revenue from operations by sector peer group, trigger years starred
  profit_trends_<peer_group>.html    PAT by sector peer group
  cashflow_trends_<peer_group>.html  Operating cash flow by sector peer group
  margin_trends.html                 Net margin % (all constituents)
  yoy_heatmap.html                   YoY % changes heat map (suspect data greyed)
  trigger_summary.html               Trigger years per company
  financial_ratios.html              ROE, ROA, D/E (latest year)
  revenue_cagr.html                  Revenue CAGR over the loaded fiscal years (₹ basis)
"""
import sqlite3
from pathlib import Path
from typing import List

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from .. import config
from ..common.fiscal import fy_label

DB_PATH = config.DB_PATH
CHARTS_DIR = config.CHARTS_DIR

COMPANY_ORDER = config.all_symbols()

_COLORS = px.colors.qualitative.Plotly


def _load(conn: sqlite3.Connection, table: str, cols: str = "*") -> pd.DataFrame:
    df = pd.read_sql_query(f"SELECT {cols} FROM {table} ORDER BY company, year", conn)
    if "year" in df.columns:
        df["fy"] = df["year"].map(lambda y: fy_label(int(y)))
    return df


def _save(fig: go.Figure, name: str) -> Path:
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)
    path = CHARTS_DIR / name
    fig.write_html(str(path), include_plotlyjs="cdn")
    return path


def _line_chart_with_triggers(df: pd.DataFrame, trend: pd.DataFrame,
                               y_col: str, title: str,
                               y_label: str, file_name: str,
                               note: str = "", symbols: List[str] = None) -> go.Figure:
    if symbols:
        df = df[df["company"].isin(symbols)]
    companies = [c for c in COMPANY_ORDER if c in df["company"].unique()]
    companies += [c for c in df["company"].unique() if c not in companies]

    fig = go.Figure()

    for i, company in enumerate(companies):
        sub   = df[df["company"] == company].sort_values("year")
        valid = sub[sub[y_col].notna()]
        if valid.empty:
            continue
        color = _COLORS[i % len(_COLORS)]

        fig.add_trace(go.Scatter(
            x=valid["fy"], y=valid[y_col],
            mode="lines+markers", name=company,
            line=dict(color=color, width=2),
            marker=dict(size=6),
            hovertemplate=f"<b>{company}</b><br>%{{x}}<br>{y_label}: %{{y:,.1f}}<extra></extra>",
        ))

        # Add trigger year markers (stars)
        trig = trend[
            (trend["company"] == company) &
            (trend["is_trigger_year"] == 1) &
            (trend["data_quality_suspect"] == 0)
        ]
        trig_vals = sub[sub["year"].isin(trig["year"].values) & sub[y_col].notna()]
        if not trig_vals.empty:
            fig.add_trace(go.Scatter(
                x=trig_vals["fy"], y=trig_vals[y_col],
                mode="markers", name=f"{company} trigger",
                marker=dict(symbol="star", size=14, color=color,
                            line=dict(color="black", width=1)),
                showlegend=False,
                hovertemplate=f"<b>{company} TRIGGER</b><br>%{{x}}<br>{y_label}: %{{y:,.1f}}<extra></extra>",
            ))

    fig.update_layout(
        title=dict(text=title + "  ⭐ = trigger year", font=dict(size=16)),
        xaxis=dict(title="Fiscal year (April–March)", type="category"),
        yaxis=dict(title=y_label),
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        plot_bgcolor="white", paper_bgcolor="white",
        annotations=[
            dict(text=note, x=0, y=-0.12, xref="paper", yref="paper",
                 showarrow=False, font=dict(size=10, color="grey"))
        ] if note else [],
    )
    _save(fig, file_name)
    return fig


def _yoy_heatmap(df: pd.DataFrame) -> go.Figure:
    metric_cols = [
        ("revenue_yoy_pct",             "Revenue from operations"),
        ("net_income_yoy_pct",          "PAT"),
        ("operating_income_yoy_pct",    "EBIT"),
        ("total_debt_yoy_pct",          "Borrowings"),
        ("operating_cash_flow_yoy_pct", "Operating cash flow"),
    ]

    companies = [c for c in COMPANY_ORDER if c in df["company"].unique()]
    years     = sorted(df["year"].unique())
    year_labels = [fy_label(int(y)) for y in years]

    # Mask suspect data with None so it shows as grey
    df2 = df.copy()
    for col, _ in metric_cols:
        df2.loc[df2["data_quality_suspect"] == 1, col] = None

    fig = make_subplots(
        rows=len(metric_cols), cols=1,
        subplot_titles=[m[1] + " YoY % Change" for m in metric_cols],
        vertical_spacing=0.06,
    )

    for row_idx, (col, label) in enumerate(metric_cols, start=1):
        pivot = df2.pivot(index="company", columns="year", values=col).reindex(companies)
        z = pivot.values.tolist()

        fig.add_trace(go.Heatmap(
            z=z,
            x=year_labels, y=companies,
            colorscale=[
                [0.0, "#d73027"], [0.35, "#fee090"], [0.5, "#ffffbf"],
                [0.65, "#e0f3f8"], [1.0, "#1a9850"],
            ],
            zmid=0, zmin=-60, zmax=60,
            text=[[f"{v:.1f}%" if v is not None else "?" for v in r] for r in z],
            texttemplate="%{text}", textfont=dict(size=9),
            showscale=(row_idx == 1),
            colorbar=dict(title="%", len=0.15, y=0.92) if row_idx == 1 else None,
            hovertemplate="<b>%{y}</b> %{x}<br>YoY: %{z:.1f}%<extra></extra>",
            name=label,
        ), row=row_idx, col=1)

    fig.update_layout(
        title="Year-over-Year % Changes — NIFTY 50 (? = data-quality suspect)",
        height=max(250, 18 * len(companies)) * len(metric_cols),
        paper_bgcolor="white",
    )
    _save(fig, "yoy_heatmap.html")
    return fig


def _trigger_bar(df: pd.DataFrame) -> go.Figure:
    summary = (
        df[df["data_quality_suspect"] == 0]
        .groupby("company")["is_trigger_year"].sum()
        .reset_index()
        .rename(columns={"is_trigger_year": "trigger_years"})
        .sort_values("trigger_years", ascending=True)
    )
    fig = px.bar(
        summary, x="trigger_years", y="company", orientation="h",
        title="Trigger years per company (financial + governance triggers, clean data only)",
        labels={"trigger_years": "Trigger Years", "company": ""},
        color="trigger_years", color_continuous_scale="Reds",
    )
    fig.update_layout(plot_bgcolor="white", paper_bgcolor="white", height=max(450, 18 * len(summary)),
                      coloraxis_showscale=False, xaxis=dict(dtick=1))
    _save(fig, "trigger_summary.html")
    return fig


def _financial_ratios_chart(df_fin: pd.DataFrame, df_trend: pd.DataFrame) -> go.Figure:
    # Use most-recent year for each company
    merged = df_fin.merge(df_trend[["company","year","roe","roa","debt_to_equity"]],
                          on=["company","year"])
    most_recent = merged.sort_values("year").groupby("company").last().reset_index()

    fig = make_subplots(
        rows=1, cols=3,
        subplot_titles=["ROE (Return on Equity)", "ROA (Return on Assets)", "Debt-to-Equity"],
        horizontal_spacing=0.12,
    )

    companies_sorted = most_recent.sort_values("roe", ascending=False)["company"].tolist()
    colors = {c: _COLORS[i % len(_COLORS)] for i, c in enumerate(companies_sorted)}

    # ROE
    roe_data = most_recent.dropna(subset=["roe"]).sort_values("roe", ascending=True)
    fig.add_trace(go.Bar(
        x=(roe_data["roe"] * 100).round(1), y=roe_data["company"],
        orientation="h", marker_color=[colors[c] for c in roe_data["company"]],
        text=(roe_data["roe"] * 100).round(1).astype(str) + "%",
        textposition="outside", showlegend=False,
        hovertemplate="<b>%{y}</b><br>ROE: %{x:.1f}%<extra></extra>",
    ), row=1, col=1)

    # ROA
    roa_data = most_recent.dropna(subset=["roa"]).sort_values("roa", ascending=True)
    fig.add_trace(go.Bar(
        x=(roa_data["roa"] * 100).round(1), y=roa_data["company"],
        orientation="h", marker_color=[colors[c] for c in roa_data["company"]],
        text=(roa_data["roa"] * 100).round(1).astype(str) + "%",
        textposition="outside", showlegend=False,
        hovertemplate="<b>%{y}</b><br>ROA: %{x:.1f}%<extra></extra>",
    ), row=1, col=2)

    # D/E ratio
    de_data = most_recent.dropna(subset=["debt_to_equity"]).sort_values("debt_to_equity", ascending=True)
    fig.add_trace(go.Bar(
        x=de_data["debt_to_equity"].round(2), y=de_data["company"],
        orientation="h", marker_color=[colors[c] for c in de_data["company"]],
        text=de_data["debt_to_equity"].round(2), textposition="outside",
        showlegend=False,
        hovertemplate="<b>%{y}</b><br>D/E: %{x:.2f}<extra></extra>",
    ), row=1, col=3)

    fig.update_layout(
        title="Financial ratios — latest fiscal year per company (D/E excludes lenders' deposits)",
        height=max(500, 18 * len(most_recent)), paper_bgcolor="white", plot_bgcolor="white",
    )
    _save(fig, "financial_ratios.html")
    return fig


def _revenue_cagr_chart(df_trend: pd.DataFrame) -> go.Figure:
    cagr_data = (
        df_trend.dropna(subset=["revenue_cagr_5y"])
        .sort_values("year").groupby("company").last()
        .reset_index()
        .sort_values("revenue_cagr_5y", ascending=True)
    )

    colors = ["#d73027" if v < 0 else "#1a9850" if v > 10 else "#4393c3"
              for v in cagr_data["revenue_cagr_5y"]]

    fig = go.Figure(go.Bar(
        x=cagr_data["revenue_cagr_5y"].round(1),
        y=cagr_data["company"],
        orientation="h",
        marker_color=colors,
        text=cagr_data["revenue_cagr_5y"].round(1).astype(str) + "%",
        textposition="outside",
        hovertemplate="<b>%{y}</b><br>Revenue CAGR: %{x:.1f}%<extra></extra>",
    ))
    fig.update_layout(
        title="Revenue from operations CAGR over the loaded fiscal years (₹ basis)",
        xaxis_title="CAGR %",
        plot_bgcolor="white", paper_bgcolor="white",
        height=max(450, 18 * len(cagr_data)),
    )
    fig.add_vline(x=0, line_dash="dash", line_color="grey", opacity=0.5)
    _save(fig, "revenue_cagr.html")
    return fig


def generate_all_charts(db_path: Path = DB_PATH, verbose: bool = True) -> List[Path]:
    conn = sqlite3.connect(db_path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "trend_flags" not in tables:
        conn.close()
        if verbose:
            print("No trend data yet: run extraction and trend analysis first. No charts written.")
        return []
    fin = _load(conn, "financials",
                "company, year, revenue, net_income, net_margin_pct, operating_cash_flow")
    trend = _load(conn, "trend_flags")
    conn.close()

    files: List[Path] = []
    groups: dict = {}
    for c in config.load_universe().values():
        groups.setdefault(c.peer_group, []).append(c.symbol)

    for group, symbols in sorted(groups.items()):
        if not fin["company"].isin(symbols).any():
            continue
        title_group = group.replace("_", " ").title()
        for col, stem, title, label in (
            ("revenue", "revenue_trends", "Revenue from operations", "₹ crore"),
            ("net_income", "profit_trends", "PAT", "₹ crore"),
            ("operating_cash_flow", "cashflow_trends", "Operating cash flow", "₹ crore"),
        ):
            name = f"{stem}_{group}.html"
            _line_chart_with_triggers(fin, trend, col, f"{title} — {title_group}", f"{title} ({label})",
                                      name, note="Consolidated, ₹ crore", symbols=symbols)
            files.append(CHARTS_DIR / name)

    _line_chart_with_triggers(fin, trend, "net_margin_pct", "Net margin — NIFTY 50", "Net margin (%)",
                              "margin_trends.html")
    files.append(CHARTS_DIR / "margin_trends.html")

    if not trend.empty:
        _yoy_heatmap(trend)
        _trigger_bar(trend)
        _financial_ratios_chart(fin[["company", "year"]], trend)
        _revenue_cagr_chart(trend)
        files += [CHARTS_DIR / n for n in ("yoy_heatmap.html", "trigger_summary.html",
                                            "financial_ratios.html", "revenue_cagr.html")]

    if verbose:
        print(f"Charts saved to: {CHARTS_DIR}")
        for f in files:
            print(f"  {f.name}")
    return files
