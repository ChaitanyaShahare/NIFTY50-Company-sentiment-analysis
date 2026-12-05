"""
Company report PDF generator — NIFTY 50 annual report analysis.

    python reports/generate_pdf_report.py --company TCS --company "HDFC Bank"
    python reports/generate_pdf_report.py                 # every company with data

One PDF per company in data/output/reports/<SYMBOL>_annual_report_analysis.pdf.
Figures are ₹ crore from the consolidated Ind AS statements (standalone shown
separately), fiscal years April–March, peers = NIFTY 50 sector peer group.
Individuals are never named; Board / KMP changes appear by role only.
"""
from __future__ import annotations

import argparse
import io
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker as mticker  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Frame, Image, KeepTogether,  # noqa: E402
                                NextPageTemplate, PageBreak, PageTemplate, Paragraph, Spacer,
                                Table, TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import report_data as rd  # noqa: E402
from report_data import config, fv, fy_label, kind_of, num  # noqa: E402

from src.common.fiscal import fy_short, parse_period_key  # noqa: E402
from src.common.redact import redact_names  # noqa: E402
from src.common.units import format_axis_crore  # noqa: E402

AUTHOR = "Project maintainers"
OUT_DIR = rd.REPORTS_OUT

# ── Page geometry ─────────────────────────────────────────────────────────────
PAGE_W, PAGE_H = A4
ML = MR = 20 * mm
MT, MB = 24 * mm, 22 * mm
CW = PAGE_W - ML - MR

# ── Palette ───────────────────────────────────────────────────────────────────
INK, BODY, MUTED, RULE, CARD = "#0F172A", "#1E293B", "#64748B", "#E2E8F0", "#F1F5F9"
BLUE, BLUE_L = "#1B4FBE", "#DBEAFE"
GREEN, GRN_L = "#16A34A", "#DCFCE7"
RED, RED_L = "#DC2626", "#FEE2E2"
AMBER, AMB_L = "#D97706", "#FEF3C7"
TEAL, LAV = "#0D9488", "#7C3AED"
TRIG = "#FEF08A"
SECTOR_COLORS = ["#1B4FBE", "#0D9488", "#7C3AED", "#B45309", "#BE123C", "#15803D", "#0369A1",
                 "#9333EA", "#C2410C", "#4D7C0F", "#1D4ED8", "#A21CAF", "#0F766E", "#B91C1C",
                 "#4338CA", "#047857"]


def _c(h: str):
    return colors.HexColor(h)


# ── Fonts (DejaVu ships with matplotlib and has the ₹ glyph; Helvetica does not) ──
FONT, FONT_B, FONT_I = "DejaVu", "DejaVu-Bold", "DejaVu-Oblique"


def _register_fonts() -> None:
    if FONT in pdfmetrics.getRegisteredFontNames():
        return
    ttf = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    pdfmetrics.registerFont(TTFont(FONT, str(ttf / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_B, str(ttf / "DejaVuSans-Bold.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_I, str(ttf / "DejaVuSans-Oblique.ttf")))
    pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=FONT_B, italic=FONT_I, boldItalic=FONT_B)


_register_fonts()


def _s(name, **kw):
    kw.setdefault("fontName", FONT)
    return ParagraphStyle(name, **kw)


T = {
    "h1": _s("h1", fontName=FONT_B, fontSize=16, textColor=_c(INK), leading=21, spaceAfter=6),
    "h2": _s("h2", fontName=FONT_B, fontSize=11, textColor=_c(INK), leading=15, spaceBefore=8, spaceAfter=4),
    "h3": _s("h3", fontName=FONT_B, fontSize=9, textColor=_c(BLUE), leading=13, spaceBefore=6, spaceAfter=3),
    "body": _s("body", fontSize=8.8, textColor=_c(BODY), leading=13.5, alignment=TA_JUSTIFY, spaceAfter=5),
    "bodyl": _s("bodyl", fontSize=8.8, textColor=_c(BODY), leading=13.5, alignment=TA_LEFT, spaceAfter=4),
    "small": _s("small", fontSize=7.2, textColor=_c(MUTED), leading=10, spaceAfter=3),
    "cap": _s("cap", fontName=FONT_I, fontSize=7.2, textColor=_c(MUTED), leading=10, alignment=TA_CENTER,
              spaceAfter=6),
    "quote": _s("quote", fontName=FONT_I, fontSize=8.3, textColor=_c(BODY), leading=12, leftIndent=8,
                spaceAfter=4),
    "th": _s("th", fontName=FONT_B, fontSize=7, textColor=colors.white, alignment=TA_CENTER, leading=9),
    "td": _s("td", fontSize=7, textColor=_c(BODY), alignment=TA_RIGHT, leading=9),
    "tdl": _s("tdl", fontName=FONT_B, fontSize=7, textColor=_c(BODY), alignment=TA_LEFT, leading=9),
    "tdt": _s("tdt", fontSize=7, textColor=_c(BODY), alignment=TA_LEFT, leading=9),
    "knum": _s("knum", fontName=FONT_B, fontSize=13, leading=17, alignment=TA_CENTER),
    "klbl": _s("klbl", fontSize=6.8, textColor=_c(MUTED), leading=9, alignment=TA_CENTER),
}


def P(text, style="body") -> Paragraph:
    """Paragraph with escaped text (use Pm for trusted mark-up)."""
    return Paragraph(escape(str(text)), T[style] if isinstance(style, str) else style)


def Pm(markup, style="body") -> Paragraph:
    return Paragraph(markup, T[style] if isinstance(style, str) else style)


def _clean(text) -> str:
    """Redact personal names from any narrative text before it is printed."""
    return redact_names(str(text or ""), use_spacy=False)


def _head(title: str, color: str = BLUE, toc_level: Optional[int] = 0) -> list:
    tbl = Table([[Pm(f'<font color="white">{escape(title)}</font>', T["h2"])]], colWidths=[CW],
                style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), _c(color)),
                                  ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                  ("TOPPADDING", (0, 0), (-1, -1), 1),
                                  ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    if toc_level is not None:
        tbl._toc_title = title
        tbl._toc_level = toc_level
    return [tbl, Spacer(1, 6)]


def _kpi_row(items: Sequence[Tuple[str, str, Optional[bool]]]) -> Table:
    cells = []
    for label, value, positive in items:
        col = INK if positive is None else (GREEN if positive else RED)
        cells.append([Pm(f'<font color="{col}">{escape(value)}</font>', "knum"), P(label, "klbl")])
    w = CW / max(len(cells), 1)
    t = Table([[c for c in cells]], colWidths=[w] * len(cells))
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), _c(CARD)),
                           ("BOX", (0, 0), (-1, -1), 0.5, _c(RULE)),
                           ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.white),
                           ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return t


def _grid(rows: List[list], widths: List[float], header_color: str = BLUE, zebra: bool = True) -> Table:
    t = Table(rows, colWidths=widths, repeatRows=1)
    style = [("BACKGROUND", (0, 0), (-1, 0), _c(header_color)),
             ("LINEBELOW", (0, 0), (-1, -1), 0.3, _c(RULE)),
             ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
             ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
    if zebra:
        for i in range(1, len(rows)):
            if i % 2 == 0:
                style.append(("BACKGROUND", (0, i), (-1, i), _c("#F8FAFC")))
    t.setStyle(TableStyle(style))
    return t


def _year_table(co_data: Dict[int, dict], fields: Sequence[Tuple[str, str]], years: List[int],
                trig_set=frozenset()) -> Optional[Table]:
    rows = [[P("₹ crore unless stated", "th")] + [P(fy_label(y), "th") for y in years]]
    any_val = False
    for field, label in fields:
        vals = [num(co_data.get(y), field) for y in years]
        if all(v is None for v in vals):
            continue
        any_val = True
        rows.append([P(label, "tdl")] + [P(fv(v, kind_of(field)), "td") for v in vals])
    if not any_val:
        return None
    first = 46 * mm
    t = _grid(rows, [first] + [(CW - first) / len(years)] * len(years))
    for i, y in enumerate(years, start=1):
        if y in trig_set:
            t.setStyle(TableStyle([("BACKGROUND", (i, 1), (i, -1), _c("#FEFCE8"))]))
    return t


# ── Charts ────────────────────────────────────────────────────────────────────

plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 7.5, "axes.titlesize": 8.5,
                     "axes.spines.top": False, "axes.spines.right": False})


def _img(fig, width_mm: float = CW / mm, dpi: int = 170) -> Image:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    w_in, h_in = fig.get_size_inches()
    img = Image(buf, width=width_mm * mm, height=width_mm * mm * h_in / w_in)
    return img


def _shade(ax, years: List[int], trig_set) -> None:
    for i, y in enumerate(years):
        if y in trig_set:
            ax.axvspan(i - 0.45, i + 0.45, color=TRIG, alpha=0.55, zorder=0)


def _crore_axis(ax) -> None:
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda v, _: format_axis_crore(v)))
    ax.set_ylabel("₹ crore")
    ax.axhline(0, color="#94A3B8", lw=0.6)
    ax.grid(axis="y", color=RULE, lw=0.5)


def ch_bars(co_data, years, series: Sequence[Tuple[str, str, str]], trig_set, line=None,
            title="", height=2.5) -> Optional[Image]:
    """Grouped bars for money series; optional (field, label, color) % line on a right axis."""
    data = [(f, lbl, col, [num(co_data.get(y), f) for y in years]) for f, lbl, col in series]
    data = [d for d in data if any(v is not None for v in d[3])]
    if not data:
        return None
    fig, ax = plt.subplots(figsize=(7.2, height))
    _shade(ax, years, trig_set)
    n = len(data)
    w = 0.8 / n
    for i, (_, lbl, col, vals) in enumerate(data):
        xs = [k - 0.4 + w * (i + 0.5) for k in range(len(years))]
        ax.bar(xs, [v or 0 for v in vals], width=w, color=col, label=lbl, zorder=2)
    _crore_axis(ax)
    ax.set_xticks(range(len(years)))
    ax.set_xticklabels([fy_short(y) for y in years])
    if line:
        f, lbl, col = line
        vals = [num(co_data.get(y), f) for y in years]
        if any(v is not None for v in vals):
            ax2 = ax.twinx()
            ax2.plot(range(len(years)), vals, color=col, marker="o", lw=1.6, label=lbl)
            ax2.set_ylabel("%")
            ax2.spines["right"].set_visible(True)
            h1, l1 = ax.get_legend_handles_labels()
            h2, l2 = ax2.get_legend_handles_labels()
            ax.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=6.5, frameon=False, ncol=4)
        else:
            ax.legend(loc="upper left", fontsize=6.5, frameon=False, ncol=4)
    else:
        ax.legend(loc="upper left", fontsize=6.5, frameon=False, ncol=4)
    if title:
        ax.set_title(title, loc="left", fontweight="bold")
    return _img(fig)


def ch_lines(co_data, years, series: Sequence[Tuple[str, str, str]], trig_set, ylabel="%",
             title="", height=2.3) -> Optional[Image]:
    data = [(lbl, col, [num(co_data.get(y), f) for y in years]) for f, lbl, col in series]
    data = [d for d in data if any(v is not None for v in d[2])]
    if not data:
        return None
    fig, ax = plt.subplots(figsize=(7.2, height))
    _shade(ax, years, trig_set)
    for lbl, col, vals in data:
        ax.plot(range(len(years)), vals, marker="o", lw=1.6, color=col, label=lbl)
    ax.set_xticks(range(len(years)))
    ax.set_xticklabels([fy_short(y) for y in years])
    ax.set_ylabel(ylabel)
    ax.grid(axis="y", color=RULE, lw=0.5)
    ax.legend(loc="best", fontsize=6.5, frameon=False, ncol=3)
    if title:
        ax.set_title(title, loc="left", fontweight="bold")
    return _img(fig)


def ch_vs_index(co_data, trend_co, years) -> Optional[Image]:
    rev = [num(trend_co.get(y), "revenue_yoy_pct") for y in years]
    pat = [num(trend_co.get(y), "net_income_yoy_pct") for y in years]
    nifty = [config.nifty_fy_return_pct(y) for y in years]
    if all(v is None for v in rev + pat + nifty):
        return None
    fig, ax = plt.subplots(figsize=(7.2, 2.4))
    x = range(len(years))
    ax.bar([i - 0.2 for i in x], [v or 0 for v in rev], 0.4, color=BLUE, label="Revenue YoY %")
    ax.bar([i + 0.2 for i in x], [v or 0 for v in pat], 0.4, color=TEAL, label="PAT YoY %")
    ax.plot(list(x), nifty, color=AMBER, marker="D", lw=1.6, label="NIFTY 50 FY price return %")
    ax.axhline(0, color="#94A3B8", lw=0.6)
    ax.set_xticks(list(x))
    ax.set_xticklabels([fy_short(y) for y in years])
    ax.set_ylabel("%")
    ax.grid(axis="y", color=RULE, lw=0.5)
    ax.legend(fontsize=6.5, frameon=False, ncol=3, loc="upper left")
    return _img(fig)


# ── Page decoration ───────────────────────────────────────────────────────────

def _sector_color(company) -> str:
    groups = sorted({c.peer_group for c in config.load_universe().values()})
    return SECTOR_COLORS[groups.index(company.peer_group) % len(SECTOR_COLORS)] if company else BLUE


def _draw_cover(canvas, doc, company, years, n_triggers, as_of: Optional[str] = None,
                q_summary: Optional[str] = None, cover_tag: str = "NIFTY 50 · COMPANY & SENTIMENT ANALYSIS") -> None:
    accent = _sector_color(company)
    canvas.saveState()
    canvas.setFillColor(_c("#0B1220"))
    canvas.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
    canvas.setFillColor(_c(accent))
    canvas.rect(0, PAGE_H * 0.58, PAGE_W, 6 * mm, stroke=0, fill=1)
    canvas.setFillColor(colors.white)
    canvas.setFont(FONT, 10)
    canvas.drawString(ML, PAGE_H - 30 * mm, cover_tag)
    canvas.setFont(FONT_B, 26)
    canvas.drawString(ML, PAGE_H * 0.58 + 20 * mm, company.name[:38])
    canvas.setFont(FONT, 12)
    canvas.drawString(ML, PAGE_H * 0.58 + 11 * mm, f"NSE: {company.symbol}  ·  {company.sector}")
    canvas.setFont(FONT, 9.5)
    y = PAGE_H * 0.58 - 14 * mm
    rng = f"{fy_label(years[0])} – {fy_label(years[-1])}" if years else "quarterly disclosures only"
    lines = [f"Reporting entity: {company.reporting_entity}",
             f"Fiscal years covered: {rng}",
             "Basis: Ind AS consolidated financial statements (standalone shown separately)",
             "All amounts in ₹ crore unless stated"]
    if years:
        lines.append(f"Trigger years detected: {n_triggers}")
    if as_of:
        lines.append(f"Quarterly update as of {as_of} (8-quarter window)")
    if q_summary:
        lines.append(q_summary)
    for line in lines:
        canvas.drawString(ML, y, line[:110])
        y -= 6.5 * mm
    canvas.setFont(FONT, 7.5)
    canvas.setFillColor(_c("#94A3B8"))
    canvas.drawString(ML, 18 * mm, f"Generated {datetime.now():%d %B %Y} from annual reports, BRSRs and quarterly "
                                   "disclosures filed with NSE/BSE. Analysis only — not investment advice.")
    canvas.restoreState()


def _deco(company, as_of: Optional[str] = None):
    accent = _sector_color(company)
    subtitle = f"Company & quarterly sentiment · {as_of}" if as_of else "Company & quarterly sentiment · ₹ crore · Ind AS"

    def draw(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(_c(accent))
        canvas.setLineWidth(1.2)
        canvas.line(ML, PAGE_H - 15 * mm, PAGE_W - MR, PAGE_H - 15 * mm)
        canvas.setFont(FONT_B, 8)
        canvas.setFillColor(_c(INK))
        canvas.drawString(ML, PAGE_H - 13 * mm, f"{company.name} (NSE: {company.symbol})")
        canvas.setFont(FONT, 7.5)
        canvas.setFillColor(_c(MUTED))
        canvas.drawRightString(PAGE_W - MR, PAGE_H - 13 * mm, subtitle)
        canvas.setStrokeColor(_c(RULE))
        canvas.line(ML, 14 * mm, PAGE_W - MR, 14 * mm)
        canvas.drawString(ML, 10 * mm, "Source: public disclosures filed with NSE/BSE or company IR. Not investment advice.")
        canvas.drawRightString(PAGE_W - MR, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()
    return draw


# ── Pages ─────────────────────────────────────────────────────────────────────

_TEMPLATE_TEXT = {
    "corporate": "Schedule III (Division II) corporate format",
    "nbfc": "Schedule III (Division III) NBFC format",
    "bank": "Third Schedule to the Banking Regulation Act, 1949 (bank format)",
    "insurer": "IRDAI financial-statement formats (insurer)",
}


def pg_overview(company, years, co_data, trigs, q_records: Optional[List[tuple]] = None,
                peer_bundle: Optional[dict] = None) -> list:
    s = _head("About this report")
    s.append(P(
        "This unified report combines quarterly management-sentiment analysis (last 8 quarters) with "
        "annual Ind AS financial and governance analysis across all available fiscal years. Quarterly "
        "disclosures (earnings-call transcripts, press releases, investor presentations and results filings) "
        "are scored with FinBERT, Indian phrase rules and optional Gemini topic analysis alongside NSE XBRL "
        "figures and share-price attribution. Annual reports and BRSRs are split into sections, parsed in ₹ crore, "
        "checked for India-specific signals and explained with retrieved evidence."))
    s.append(Spacer(1, 4))
    q_labels = ", ".join(p.label for p, _ in reversed(q_records or [])) or "none on file"
    comp = config.competition_peers(company.symbol)
    pb_peers = (peer_bundle or {}).get("peers") or []
    direct = [p["symbol"] for p in pb_peers if p.get("relation") == "direct_competitor"] or comp["direct_competitors"]
    other_p = [p["symbol"] for p in pb_peers if p.get("symbol") not in direct] or [
        x for x in comp["sector_peers"] if x not in direct
    ]
    peer_text = (f"Direct competitors: {', '.join(direct)}" if direct else "Direct competitors: none") + (
        f" · Industry peers: {', '.join(other_p)}" if other_p else ""
    )
    ind_label = (peer_bundle or {}).get("industry") or comp.get("industry") or company.sector
    facts = [
        ["NSE symbol", company.symbol], ["Company", company.name],
        ["Reporting entity", company.reporting_entity],
        ["Sector / industry", f"{company.sector} · {ind_label}"],
        ["Statement format", _TEMPLATE_TEXT.get(company.template, company.template)],
        ["Peers & competition", peer_text],
        ["Quarterly disclosures (8Q window)", q_labels],
        ["Fiscal years covered", ", ".join(fy_label(y) for y in years) or "none loaded"],
        ["Trigger years", ", ".join(fy_label(t["year"]) for t in trigs) or "none detected"],
    ]
    if company.notes:
        facts.append(["Comparability notes", company.notes])
    rows = [[P("Item", "th"), P("Detail", "th")]] + [[P(k, "tdl"), P(v, "tdt")] for k, v in facts]
    s.append(_grid(rows, [50 * mm, CW - 50 * mm]))
    s.append(Spacer(1, 6))
    s.append(P("Key managerial personnel, directors and call speakers are referred to by role only; this report "
               "does not name individuals.", "small"))
    return s


def pg_summary(company, years, co_data, trigs, trend_co) -> list:
    if not years:
        return []
    s = _head("Executive summary")
    y = years[-1]
    rec = co_data[y]
    tf = trend_co.get(y, {})
    if company.template in ("bank", "nbfc"):
        kpis = [("Net interest income", fv(num(rec, "net_interest_income")), None),
                ("PAT", fv(num(rec, "net_income")), (num(rec, "net_income") or 0) >= 0),
                ("Gross NPA", fv(num(rec, "gross_npa_pct"), "pct"), None),
                ("CRAR", fv(num(rec, "capital_adequacy_ratio_pct"), "pct"), None)]
    elif company.template == "insurer":
        kpis = [("Net premium", fv(num(rec, "net_premium")), None),
                ("PAT", fv(num(rec, "net_income")), (num(rec, "net_income") or 0) >= 0),
                ("VNB margin", fv(num(rec, "vnb_margin_pct"), "pct"), None),
                ("Solvency", fv(num(rec, "solvency_ratio"), "ratio"), None)]
    else:
        kpis = [("Revenue from operations", fv(num(rec, "revenue")), None),
                ("PAT", fv(num(rec, "net_income")), (num(rec, "net_income") or 0) >= 0),
                ("Net margin", fv(num(rec, "net_margin_pct"), "pct"), None),
                ("Operating cash flow", fv(num(rec, "operating_cash_flow")),
                 (num(rec, "operating_cash_flow") or 0) >= 0)]
    s.append(P(f"Latest fiscal year: {fy_label(y)} ({rec.get('basis') or 'consolidated'} basis)", "h3"))
    s.append(_kpi_row(kpis))
    s.append(Spacer(1, 6))
    growth = []
    for field, label in (("revenue_yoy_pct", "Revenue"), ("net_income_yoy_pct", "PAT")):
        v = num(tf, field)
        if v is not None:
            growth.append(f"{label} {v:+.1f}% YoY")
    nifty = config.nifty_fy_return_pct(y)
    if nifty is not None:
        growth.append(f"NIFTY 50 price return {nifty:+.1f}% over {fy_label(y)}")
    if growth:
        s.append(P(" · ".join(growth), "bodyl"))

    latest_out = None
    for t in reversed(trigs):
        latest_out = rd.load_agent_output(company.symbol, t["year"])
        if latest_out:
            s.append(P(f"Analyst view — {fy_label(t['year'])}", "h3"))
            if latest_out.get("final_summary"):
                s.append(P(_clean(latest_out["final_summary"])))
            for b in latest_out.get("insight_bullets", [])[:4]:
                s.append(P(f"• {_clean(b)}", "bodyl"))
            break
    summaries = rec.get("section_summaries") or {}
    if isinstance(summaries, dict):
        for key, label in (("mda", "Management Discussion & Analysis"), ("directors_report", "Board's Report")):
            if summaries.get(key):
                s.append(P(label, "h3"))
                s.append(P(_clean(summaries[key])))
    if trigs:
        s.append(P("Trigger years", "h3"))
        rows = [[P("Fiscal year", "th"), P("Why the year was flagged", "th")]]
        rows += [[P(fy_label(t["year"]), "tdl"), P("; ".join(t["reasons"]), "tdt")] for t in trigs]
        s.append(_grid(rows, [28 * mm, CW - 28 * mm], header_color=AMBER))
    return s


def pg_financials(company, years, co_data, trig_set) -> list:
    s = _head("Financial performance")
    s.append(P("Yellow shading marks trigger years. Bars are ₹ crore; lines are percentages.", "small"))
    t = company.template
    if t in ("bank", "nbfc"):
        blocks = [
            (ch_bars(co_data, years, [("net_interest_income", "Net interest income", BLUE),
                                      ("operating_profit", "Pre-provision operating profit", LAV),
                                      ("net_income", "PAT", GREEN)], trig_set,
                     line=("nim_pct", "NIM %", AMBER), title="Earnings"),
             [("interest_earned", "Interest earned"), ("interest_expended", "Interest expended"),
              ("net_interest_income", "Net interest income"), ("other_income", "Other income"),
              ("operating_expenses", "Operating expenses"), ("provisions_contingencies", "Provisions & contingencies"),
              ("impairment_on_financial_instruments", "Impairment on financial instruments"),
              ("net_income", "PAT"), ("eps_diluted", "Diluted EPS (₹)")]),
            (ch_bars(co_data, years, [("advances", "Advances / loans", BLUE), ("deposits", "Deposits", TEAL),
                                      ("total_debt", "Borrowings", AMBER)], trig_set, title="Balance sheet"),
             [("advances", "Advances / loans"), ("deposits", "Deposits"), ("aum", "AUM"),
              ("total_debt", "Borrowings"), ("total_assets", "Total assets"), ("total_equity", "Net worth")]),
            (ch_lines(co_data, years, [("gross_npa_pct", "Gross NPA / Stage 3 %", RED),
                                       ("net_npa_pct", "Net NPA %", AMBER),
                                       ("capital_adequacy_ratio_pct", "CRAR %", BLUE),
                                       ("casa_ratio_pct", "CASA %", TEAL)], trig_set,
                      title="Asset quality and capital"),
             [("gross_npa_pct", "Gross NPA %"), ("net_npa_pct", "Net NPA %"),
              ("capital_adequacy_ratio_pct", "CRAR %"), ("casa_ratio_pct", "CASA %"), ("nim_pct", "NIM %")]),
        ]
    elif t == "insurer":
        blocks = [
            (ch_bars(co_data, years, [("gross_written_premium", "Gross written premium", BLUE),
                                      ("net_premium", "Net premium", TEAL), ("net_income", "PAT", GREEN)],
                     trig_set, line=("vnb_margin_pct", "VNB margin %", AMBER), title="Premium and profit"),
             [("gross_written_premium", "Gross written premium"), ("net_premium", "Net premium"),
              ("vnb", "Value of new business"), ("embedded_value", "Embedded value"),
              ("profit_before_tax", "PBT"), ("net_income", "PAT"), ("eps_diluted", "Diluted EPS (₹)")]),
            (ch_lines(co_data, years, [("vnb_margin_pct", "VNB margin %", BLUE),
                                       ("persistency_13m_pct", "13th-month persistency %", TEAL)], trig_set,
                      title="Insurance KPIs"),
             [("vnb_margin_pct", "VNB margin %"), ("persistency_13m_pct", "13th-month persistency %"),
              ("solvency_ratio", "Solvency ratio (x)")]),
        ]
    else:
        blocks = [
            (ch_bars(co_data, years, [("revenue", "Revenue from operations", BLUE), ("ebitda", "EBITDA", LAV),
                                      ("net_income", "PAT", GREEN)], trig_set,
                     line=("net_margin_pct", "Net margin %", AMBER), title="Revenue and profit"),
             [("revenue", "Revenue from operations"), ("other_income", "Other income"),
              ("employee_benefits_expense", "Employee benefits expense"), ("ebitda", "EBITDA"),
              ("interest_expense", "Finance costs"), ("depreciation_amortization", "Depreciation & amortisation"),
              ("exceptional_items", "Exceptional items"), ("profit_before_tax", "PBT"),
              ("tax_expense", "Tax expense"), ("net_income", "PAT"),
              ("net_income_owners", "PAT attributable to owners"), ("eps_diluted", "Diluted EPS (₹)")]),
            (ch_bars(co_data, years, [("operating_cash_flow", "Operating cash flow", BLUE),
                                      ("capex", "Capex", RED), ("free_cash_flow", "Free cash flow", TEAL)],
                     trig_set, title="Cash flows"),
             [("operating_cash_flow", "Operating cash flow"), ("investing_cash_flow", "Investing cash flow"),
              ("financing_cash_flow", "Financing cash flow"), ("capex", "Capex (PPE purchases)"),
              ("free_cash_flow", "Free cash flow")]),
            (ch_lines(co_data, years, [("gross_margin_pct", "Gross margin %", BLUE),
                                       ("operating_margin_pct", "EBIT margin %", LAV),
                                       ("net_margin_pct", "Net margin %", GREEN)], trig_set,
                      title="Margins"),
             [("gross_margin_pct", "Gross margin %"), ("operating_margin_pct", "EBIT margin %"),
              ("net_margin_pct", "Net margin %")]),
            (ch_bars(co_data, years, [("total_assets", "Total assets", BLUE), ("total_equity", "Net worth", GREEN),
                                      ("total_debt", "Borrowings", RED)], trig_set, title="Balance sheet"),
             [("total_assets", "Total assets"), ("equity_share_capital", "Equity share capital"),
              ("other_equity", "Other equity"), ("total_equity", "Net worth"),
              ("non_controlling_interest", "Non-controlling interest"), ("total_debt", "Borrowings"),
              ("cash_and_equivalents", "Cash & cash equivalents"),
              ("contingent_liabilities", "Contingent liabilities")]),
        ]
    for chart, fields in blocks:
        tbl = _year_table(co_data, fields, years, trig_set)
        if chart is None and tbl is None:
            continue
        part = [chart] if chart else []
        if tbl:
            part += [Spacer(1, 3), tbl]
        s.append(KeepTogether(part))
        s.append(Spacer(1, 10))
    return s


def pg_kpis(company, years) -> list:
    kp = rd.load_kpis(company.symbol)
    if not kp:
        return []
    names = sorted({k for yr in kp.values() for k in yr})
    yrs = [y for y in years if y in kp] or sorted(kp)
    s = _head(f"Sector KPIs ({company.kpi_pack.replace('_', ' ')} pack)")
    s.append(P("Operational KPIs extracted by regex from the MD&A, Board's Report and BRSR. Units are as "
               "reported; blanks mean the KPI was not found in that year's filing.", "small"))
    rows = [[P("KPI", "th"), P("Unit", "th")] + [P(fy_label(y), "th") for y in yrs]]
    for k in names:
        unit = next((kp[y][k][1] for y in yrs if k in kp.get(y, {})), "")
        rows.append([P(k.replace("_", " "), "tdl"), P(unit, "tdt")]
                    + [P(f"{kp[y][k][0]:,.2f}" if k in kp.get(y, {}) else "—", "td") for y in yrs])
    s.append(_grid(rows, [50 * mm, 22 * mm] + [(CW - 72 * mm) / len(yrs)] * len(yrs)))
    return s


def pg_segments(company, years, seg_all) -> list:
    seg = (seg_all or {}).get(company.symbol)
    if not seg or not seg.get("segments"):
        return []
    s = _head("Segment information (Ind AS 108)")
    s.append(P("Segment revenue as disclosed in the operating-segment note of the consolidated statements, "
               "₹ crore. Segment definitions can change between years.", "small"))
    segs = seg["segments"]
    yrs = sorted(int(y) for y in segs)
    names = sorted({n for y in segs.values() for n in y})
    rows = [[P("Segment", "th")] + [P(fy_label(y), "th") for y in yrs]]
    for n in names:
        rows.append([P(n, "tdl")] + [P(fv(segs[str(y)].get(n)), "td") for y in yrs])
    s.append(_grid(rows, [55 * mm] + [(CW - 55 * mm) / len(yrs)] * len(yrs)))
    return s


_SIGNAL_LABEL = {
    "sebi_action": "SEBI / exchange action", "promoter_pledge": "Promoter pledge / encumbrance",
    "related_party": "Related-party transactions", "contingent_liability": "Contingent liabilities",
    "tax_dispute": "GST / income-tax dispute", "insolvency_proceeding": "IBC / NCLT proceeding",
    "rating_action": "Credit rating action", "auditor_qualification": "Auditor's report",
    "board_kmp_change": "Board / KMP change (by role)", "exceptional_item": "Exceptional item",
    "restatement": "Restatement (Ind AS 8)", "scheme_of_arrangement": "Scheme of arrangement",
}
_SEV_COLOR = {"high": RED, "medium": AMBER, "low": GREEN}


def pg_governance(company, years, co_data, trig_set) -> list:
    s = _head("Governance & regulatory signals", LAV)
    s.append(P("Rule-based detection over the Board's Report, Corporate Governance Report, auditor's report, "
               "BRSR and notes to accounts. Each signal keeps the sentence it came from and, where known, the "
               "PDF page. Names of individuals are withheld."))
    chart = ch_bars(co_data, years, [("contingent_liabilities", "Contingent liabilities", AMBER)], trig_set,
                    line=("promoter_pledge_pct", "Promoter pledge %", RED),
                    title="Contingent liabilities and promoter pledge", height=2.1)
    if chart:
        s += [chart, Spacer(1, 6)]
    signals = rd.load_signals(company.symbol).get(company.symbol, [])
    if not signals:
        return s + [P("No governance or regulatory signals were detected in the processed filings.", "bodyl")]
    counts: Dict[str, int] = {}
    for sg in signals:
        counts[sg["signal_type"]] = counts.get(sg["signal_type"], 0) + 1
    rows = [[P("Signal", "th"), P("Count", "th")]]
    rows += [[P(_SIGNAL_LABEL.get(k, k), "tdl"), P(str(v), "td")] for k, v in sorted(counts.items())]
    s.append(_grid(rows, [80 * mm, 20 * mm], header_color=LAV))
    s.append(Spacer(1, 8))
    for y in sorted({int(sg["year"]) for sg in signals}):
        s.append(CondPageBreak(30 * mm))
        s.append(P(fy_label(y), "h3"))
        rows = [[P("Signal", "th"), P("Detail", "th"), P("Amount / %", "th"), P("Evidence", "th")]]
        for sg in [x for x in signals if int(x["year"]) == y]:
            sev = (sg.get("severity") or "medium").lower()
            amount = fv(sg["amount_cr"]) if sg.get("amount_cr") is not None else (
                fv(sg["value_pct"], "pct") if sg.get("value_pct") is not None else "—")
            where = f" [{sg.get('section', '')}" + (f", p.{sg['page']}" if sg.get("page") else "") + "]"
            rows.append([
                Pm(f'<font color="{_SEV_COLOR.get(sev, AMBER)}">■</font> '
                   f'{escape(_SIGNAL_LABEL.get(sg["signal_type"], sg["signal_type"]))}', "tdt"),
                P(_clean(sg.get("description")), "tdt"), P(amount, "td"),
                P(_clean(sg.get("evidence"))[:320] + where, "tdt")])
        s.append(_grid(rows, [36 * mm, 42 * mm, 22 * mm, CW - 100 * mm], header_color=LAV))
        s.append(Spacer(1, 6))
    return s


def _ch_peer_annual(company, peer_rows: List[tuple]) -> Optional[Image]:
    """Compare target company vs direct competitors & industry peers on latest annual scale metrics."""
    if len(peer_rows) < 2:
        return None
    syms = [p for p, _ in peer_rows]
    if company.template in ("bank", "nbfc"):
        f1, l1 = ("net_interest_income", "Net interest income")
        f2, l2 = ("net_income", "PAT")
    elif company.template == "insurer":
        f1, l1 = ("net_premium", "Net premium")
        f2, l2 = ("net_income", "PAT")
    else:
        f1, l1 = ("revenue", "Revenue")
        f2, l2 = ("net_income", "PAT")
    v1 = [num(r, f1) or 0 for _, r in peer_rows]
    v2 = [num(r, f2) or 0 for _, r in peer_rows]
    if not any(v1) and not any(v2):
        return None
    fig, ax = plt.subplots(figsize=(7.2, 2.35))
    x = list(range(len(syms)))
    w = 0.36
    ax.bar([k - w / 2 for k in x], v1, width=w, color=BLUE, label=l1, zorder=2)
    ax.bar([k + w / 2 for k in x], v2, width=w, color=TEAL, label=l2, zorder=2)
    _crore_axis(ax)
    ax.set_xticks(x)
    ax.set_xticklabels([f"{s}*" if s == company.symbol else s for s in syms])
    ax.legend(loc="best", fontsize=6.5, frameon=False, ncol=2)
    ax.set_title(f"{company.symbol} vs industry peers & competition ({l1} & {l2}, ₹ crore)", loc="left", fontweight="bold")
    return _img(fig)


def pg_context(company, years, co_data, trend_co, fin_all, peer_bundle: Optional[dict] = None) -> list:
    s = _head("Market, macro, peer group & competition context", TEAL)
    if years:
        chart = ch_vs_index(co_data, trend_co, years)
        if chart:
            s += [chart, P("Company growth against the NIFTY 50 price return for the same fiscal year "
                           "(31 March to 31 March).", "cap")]
        rows = [[P("Fiscal year", "th"), P("NIFTY 50 FY price return", "th"), P("Repo rate, 1 April", "th"),
                 P("Repo rate, 31 March", "th"), P("Revenue YoY", "th"), P("PAT YoY", "th")]]
        from datetime import date
        for y in years:
            rows.append([P(fy_label(y), "tdl"), P(fv(config.nifty_fy_return_pct(y), "pct"), "td"),
                         P(fv(config.repo_rate_on(date(y - 1, 4, 1)), "pct"), "td"),
                         P(fv(config.repo_rate_on(date(y, 3, 31)), "pct"), "td"),
                         P(fv(num(trend_co.get(y), "revenue_yoy_pct"), "pct"), "td"),
                         P(fv(num(trend_co.get(y), "net_income_yoy_pct"), "pct"), "td")])
        s.append(_grid(rows, [CW / 6] * 6, header_color=TEAL))
        s.append(P("NIFTY 50 closes and RBI policy repo rates come from config/benchmarks; each row there cites "
                   "its source. '—' means the value could not be verified and is not shown.", "small"))

    pb = peer_bundle if peer_bundle is not None else rd.load_peer_competition(company.symbol)
    pb_by_sym = {p["symbol"]: p for p in (pb.get("peers") or []) if p.get("symbol")}
    ordered_peers = [p["symbol"] for p in (pb.get("peers") or []) if p.get("symbol")]
    for sp in config.sector_peers(company.symbol):
        if sp not in ordered_peers:
            ordered_peers.append(sp)
    peers = [company.symbol] + ordered_peers

    y = years[-1] if years else None
    if company.template in ("bank", "nbfc"):
        metrics = [("net_income", "PAT"), ("net_interest_income", "NII"), ("gross_npa_pct", "GNPA %"),
                   ("capital_adequacy_ratio_pct", "CRAR %"), ("nim_pct", "NIM %"), ("roe_pct", "ROE %")]
    elif company.template == "insurer":
        metrics = [("net_premium", "Net premium"), ("net_income", "PAT"), ("vnb_margin_pct", "VNB margin %"),
                   ("solvency_ratio", "Solvency (x)"), ("roe_pct", "ROE %")]
    else:
        metrics = [("revenue", "Revenue"), ("net_income", "PAT"), ("operating_margin_pct", "EBIT margin %"),
                   ("net_margin_pct", "Net margin %"), ("roe_pct", "ROE %")]

    peer_rows: List[tuple] = []
    for p in peers:
        rec = dict(fin_all.get(p, {}).get(y) or {}) if y else {}
        p_info = pb_by_sym.get(p) or {}
        ann = p_info.get("annual_metrics") or {}
        online_rec = None
        if y and str(y) in ann:
            online_rec = ann[str(y)]
        elif ann:
            online_rec = ann[max(ann, key=int)]
        if not rec and online_rec:
            rec = dict(online_rec)
        elif rec and online_rec:
            for k, v in online_rec.items():
                if rec.get(k) is None and v is not None:
                    rec[k] = v
        # Backfill ROE from live market_data when annual balance sheet ratio is absent
        md = p_info.get("market_data") or {}
        if rec and rec.get("roe_pct") is None and md.get("roe_pct") is not None:
            rec["roe_pct"] = md["roe_pct"]
        if p == company.symbol and rec and rec.get("roe_pct") is None:
            eq, pat_v = num(rec, "total_equity"), num(rec, "net_income")
            if eq and eq > 0 and pat_v is not None:
                rec["roe_pct"] = round(pat_v / eq * 100, 2)
        if not rec and md.get("market_cap_cr") is not None:
            rec = {"roe_pct": md.get("roe_pct"), "source": "Yahoo Finance market data"}
        if rec:
            rec["_relation"] = ("Target" if p == company.symbol else
                                "Direct competitor" if p_info.get("relation") == "direct_competitor" else "Industry peer")
            rec["_fy_used"] = rec.get("fy_label") or (fy_label(y) if y else "latest")
            peer_rows.append((p, rec))

    ind_lbl = (pb.get("industry") or config.industry_for(company.symbol) or company.peer_group).strip()
    fy_tag = fy_label(y) if y else "latest available year"
    s.append(P(f"Industry peers & competition — {ind_lbl}, {fy_tag}", "h3"))
    if len(peer_rows) < 2:
        s.append(P("Fewer than two peers have data for this fiscal year; peer comparison is not shown.", "bodyl"))
        return s

    chart_p = _ch_peer_annual(company, peer_rows)
    if chart_p:
        s += [chart_p, Spacer(1, 4)]

    hdr = ["Symbol", "Role", "FY"] + [lbl for _, lbl in metrics]
    rows = [[P(h, "th") for h in hdr]]
    col_w = [23 * mm, 24 * mm, 19 * mm] + [(CW - 66 * mm) / len(metrics)] * len(metrics)
    for p, r in peer_rows:
        style = "tdl" if p == company.symbol else "tdt"
        rows.append(
            [P(p, style), P(r.get("_relation", "Peer"), "tdt"), P(r.get("_fy_used", ""), "tdt")]
            + [P(fv(num(r, f), kind_of(f)), "td") for f, _ in metrics]
        )
    tbl = _grid(rows, col_w, header_color=TEAL)
    idx = [i for i, (p, _) in enumerate(peer_rows, start=1) if p == company.symbol]
    if idx:
        tbl.setStyle(TableStyle([("BACKGROUND", (0, idx[0]), (-1, idx[0]), _c("#CCFBF1"))]))
    s.append(tbl)
    s.append(P("Target company figures come from local Ind AS / XBRL filings where available; direct competitors "
               "and industry peers without local filings are populated via online Yahoo Finance & web search.", "small"))

    # Competitive positioning & online industry findings
    intel_peers = [pb_by_sym[p] for p, _ in peer_rows if p in pb_by_sym and (
        pb_by_sym[p].get("competitive_summary") or pb_by_sym[p].get("rationale") or pb_by_sym[p].get("recent_developments")
    )]
    if intel_peers:
        s.append(P("Competitive positioning & online peer intelligence", "h3"))
        for pe in intel_peers:
            md = pe.get("market_data") or {}
            stats = []
            if md.get("market_cap_cr") is not None:
                stats.append(f"Mkt cap ₹{md['market_cap_cr']:,.0f} cr")
            if md.get("trailing_pe") is not None:
                stats.append(f"P/E {md['trailing_pe']:.1f}x")
            if md.get("price_to_book") is not None:
                stats.append(f"P/B {md['price_to_book']:.2f}x")
            role_lbl = "Direct competitor" if pe.get("relation") == "direct_competitor" else "Industry peer"
            head_txt = (f'<b>{escape(pe["symbol"])}</b> ({escape(pe.get("name") or "")}) · '
                        f'<font color="{TEAL}">{role_lbl}</font>'
                        + (f" · {' · '.join(stats)}" if stats else ""))
            blk = [Pm(head_txt, "bodyl")]
            summary_txt = pe.get("competitive_summary") or pe.get("rationale") or ""
            if summary_txt:
                blk.append(P(_clean(summary_txt), "body"))
            devs = pe.get("recent_developments") or []
            if devs:
                headlines = "; ".join(_clean(d.get("title", "")) for d in devs[:2] if d.get("title"))
                if headlines:
                    blk.append(P(f"Recent coverage: {headlines}", "small"))
            srcs = [x for x in (pe.get("sources") or []) if x]
            if srcs:
                blk.append(P(f"Sources: {', '.join(srcs[:3])}", "small"))
            s.append(KeepTogether(blk))
            s.append(Spacer(1, 3))
    return s


_CLS = {"directly_supported": (GREEN, "Confirmed by filing"), "possible": (AMBER, "Possible"),
        "insufficient_evidence": (MUTED, "Insufficient evidence")}


def pg_triggers(company, trigs) -> list:
    if not trigs:
        return []
    s = _head("Trigger-year analysis", AMBER)
    s.append(P("For each trigger year the agent workflow retrieves passages from the annual report, checks "
               "them against the detected changes, and writes an explanation. Classification shows how well "
               "the filing supports each explanation."))
    for t in trigs:
        out = rd.load_agent_output(company.symbol, t["year"])
        s.append(CondPageBreak(40 * mm))
        s.append(P(f"{fy_label(t['year'])}: " + "; ".join(t["reasons"]), "h2"))
        if not out:
            s.append(P("Agent analysis has not been run for this year (scripts/run/run_agents.py).", "small"))
            continue
        if out.get("final_summary"):
            s.append(P(_clean(out["final_summary"])))
        for exp in out.get("trigger_explanations", []):
            col, lbl = _CLS.get(exp.get("classification"), (MUTED, exp.get("classification", "")))
            text = exp.get("narrative") or " ".join(
                x for x in (exp.get("direct_cause"), exp.get("business_implication"), exp.get("so_what")) if x)
            block = [Pm(f'<b>{escape(_clean(exp.get("change", "")))}</b>  '
                        f'<font color="{col}" size="7">● {escape(lbl)} · confidence '
                        f'{escape(str(exp.get("confidence_pct", "—")))}%</font>', "bodyl"),
                     P(_clean(text))]
            if exp.get("peer_context"):
                block.append(P(_clean(exp["peer_context"]), "small"))
            if exp.get("quote"):
                block.append(P(f"“{_clean(exp['quote'])}” — {exp.get('source_section', 'Annual Report')}", "quote"))
            s.append(KeepTogether(block))
            s.append(Spacer(1, 4))
        risks = out.get("risk_flags", [])
        if risks:
            rows = [[P("Severity", "th"), P("Risk", "th"), P("Evidence", "th"), P("What to watch", "th")]]
            rows += [[P(r.get("severity", ""), "tdl"), P(_clean(r.get("title")), "tdt"),
                      P(_clean(r.get("evidence")), "tdt"), P(_clean(r.get("mitigation_watch")), "tdt")]
                     for r in risks]
            s.append(_grid(rows, [18 * mm, 38 * mm, CW - 104 * mm, 48 * mm], header_color=RED))
        for c in out.get("contradictions", [])[:3]:
            s.append(P(f"Possible inconsistency ({c.get('severity', '')}): {_clean(c.get('explanation'))}", "small"))
        s.append(Spacer(1, 8))
    return s


def pg_sentiment(company, years, nlp_co, co_data) -> list:
    yrs = [y for y in years if y in nlp_co
           and ((num(nlp_co[y], "sentiment_pos") or 0) + (num(nlp_co[y], "sentiment_neg") or 0)) > 0]
    themes = {y: co_data[y].get("risk_themes") for y in years if co_data[y].get("risk_themes")}
    if not yrs and not themes:
        return []
    s = _head("Tone and risk themes")
    if yrs:
        fig, ax = plt.subplots(figsize=(7.2, 2.0))
        x = range(len(yrs))
        pos = [num(nlp_co[y], "sentiment_pos") or 0 for y in yrs]
        neg = [num(nlp_co[y], "sentiment_neg") or 0 for y in yrs]
        ax.bar(list(x), pos, color=GREEN, label="Positive share")
        ax.bar(list(x), [-v for v in neg], color=RED, label="Negative share")
        ax.set_xticks(list(x))
        ax.set_xticklabels([fy_short(y) for y in yrs])
        ax.axhline(0, color="#94A3B8", lw=0.6)
        ax.legend(fontsize=6.5, frameon=False)
        ax.set_title("FinBERT sentence sentiment of the MD&A", loc="left", fontweight="bold")
        s.append(_img(fig))
        y = yrs[-1]
        for key, label in (("top_negative", "Most negative sentences"), ("top_positive", "Most positive sentences")):
            items = nlp_co[y].get(key) or []
            if items:
                s.append(P(f"{label} — {fy_label(y)}", "h3"))
                for it in items[:3]:
                    txt = it.get("text") if isinstance(it, dict) else it
                    s.append(P(f"“{_clean(txt)[:260]}”", "quote"))
    if themes:
        s.append(P("Risk themes named in the filing", "h3"))
        rows = [[P("Fiscal year", "th"), P("Themes", "th")]]
        rows += [[P(fy_label(y), "tdl"), P(", ".join(v) if isinstance(v, list) else str(v), "tdt")]
                 for y, v in themes.items()]
        s.append(_grid(rows, [28 * mm, CW - 28 * mm]))
    return s


# ── Share price: last 8 quarters ──────────────────────────────────────────────

_DRIVER_COLOR = {"flat": MUTED, "market": BLUE, "sector": LAV, "stock_up": GREEN, "stock_down": RED,
                 "no_data": MUTED}


def _qshort(key: str) -> str:
    """'FY2027Q2' → 'Q2 FY27'."""
    return f"{key[-2:]} FY{key[4:6]}"


def ch_price_quarters(moves: List[dict], name: str) -> Optional[Image]:
    """Rebased price path (start = 100) and quarterly returns: stock vs NIFTY 50 vs sector peers."""
    if not moves:
        return None
    labels = [_qshort(m["period"]) for m in moves]
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(7.2, 4.4), gridspec_kw={"height_ratios": [1.1, 1]})
    for key, lbl, col in (("return_pct", name, BLUE), ("nifty_return_pct", "NIFTY 50", "#94A3B8"),
                          ("sector_return_pct", "Sector peers", TEAL)):
        lvl, path = 100.0, [100.0]
        for m in moves:
            r = m.get(key)
            lvl = lvl * (1 + r / 100) if r is not None else lvl
            path.append(lvl)
        if any(m.get(key) is not None for m in moves):
            a1.plot(range(len(path)), path, marker="o", ms=3, lw=1.8 if key == "return_pct" else 1.2,
                    color=col, label=lbl)
    a1.axhline(100, color="#CBD5E1", lw=0.6)
    a1.set_xticks(range(len(labels) + 1))
    a1.set_xticklabels(["start"] + labels)
    a1.set_ylabel("Rebased (start = 100)")
    a1.grid(axis="y", color=RULE, lw=0.5)
    a1.legend(loc="best", fontsize=6.5, frameon=False, ncol=3)
    a1.set_title("Share price over the last 8 quarters", loc="left", fontweight="bold")
    w = 0.27
    for i, (key, lbl, col) in enumerate((("return_pct", name, None), ("nifty_return_pct", "NIFTY 50", "#94A3B8"),
                                         ("sector_return_pct", "Sector peers", TEAL))):
        vals = [m.get(key) for m in moves]
        cols = col or [(_DRIVER_COLOR.get(m.get("driver"), BLUE)) for m in moves]
        a2.bar([k + (i - 1) * w for k in range(len(moves))], [v or 0 for v in vals], width=w, color=cols,
               label=lbl, zorder=2)
    a2.axhline(0, color="#94A3B8", lw=0.6)
    a2.set_xticks(range(len(labels)))
    a2.set_xticklabels(labels)
    a2.set_ylabel("Quarter return %")
    a2.grid(axis="y", color=RULE, lw=0.5)
    from matplotlib.patches import Patch
    a2.legend(handles=[Patch(color=INK, label=f"{name} (coloured by driver)"), Patch(color="#94A3B8", label="NIFTY 50"),
                       Patch(color=TEAL, label="Sector peers")], loc="best", fontsize=6.5, frameon=False, ncol=3)
    fig.tight_layout(h_pad=1.2)
    return _img(fig)


def _pct(v) -> str:
    return "—" if v is None else f"{v:+.1f}%"


def _pp(v) -> str:
    return "—" if v is None else f"{v:+.1f} pp"


def pg_share_price(company, moves: List[dict]) -> list:
    if not moves:
        return []
    first, last = moves[0], moves[-1]
    s = _head(f"Share price: {_qshort(first['period'])} to {_qshort(last['period'])}")
    cum = {k: 1.0 for k in ("return_pct", "nifty_return_pct", "sector_return_pct")}
    for m in moves:
        for k in cum:
            if m.get(k) is not None:
                cum[k] *= 1 + m[k] / 100
    stock_c, nifty_c = (cum["return_pct"] - 1) * 100, (cum["nifty_return_pct"] - 1) * 100
    s.append(_kpi_row([
        (f"Share price, {len(moves)} quarters", _pct(stock_c), stock_c >= 0),
        ("NIFTY 50, same period", _pct(nifty_c), nifty_c >= 0),
        ("Difference", _pp(stock_c - nifty_c), stock_c >= nifty_c),
        (f"Latest quarter ({_qshort(last['period'])})", _pct(last.get("return_pct")),
         (last.get("return_pct") or 0) >= 0),
    ]))
    s.append(Spacer(1, 4))
    img = ch_price_quarters(moves, company.symbol)
    if img:
        s.append(img)
        s.append(P("The stock's bars are coloured by the main driver: blue market, purple sector, green or red "
                   "company-specific out- or under-performance, grey little change.", "cap"))
    peers = sorted({p for m in moves for p in (m.get("sector_peers") or [])})
    rows = [[P(h, "th") for h in ("Quarter", "Share price", "NIFTY 50", "Sector peers", "vs NIFTY 50",
                                  "Max fall in quarter", "Main driver")]]
    for m in moves:
        rows.append([P(m.get("label") or m["period"], "tdl"), P(_pct(m.get("return_pct")), "td"),
                     P(_pct(m.get("nifty_return_pct")), "td"), P(_pct(m.get("sector_return_pct")), "td"),
                     P(_pp(m.get("excess_vs_nifty_pp")), "td"), P(_pct(m.get("max_drawdown_pct")), "td"),
                     Pm(f'<font color="{_DRIVER_COLOR.get(m.get("driver"), BODY)}">'
                        f'{escape(rd_driver_text(m.get("driver")))}</font>', "tdt")])
    s.append(_grid(rows, [26 * mm, 18 * mm, 18 * mm, 20 * mm, 20 * mm, 22 * mm, CW - 124 * mm]))
    s.append(P("Quarter return = last close of the quarter vs last close of the previous quarter, adjusted for "
               "splits and bonus issues. Sector peers = average of the other NIFTY 50 constituents in the same "
               f"peer group ({', '.join(peers) or 'none'}). Main driver: within ±3 percentage points of NIFTY 50 "
               "counts as moving with the market, within ±3 points of the sector peers as moving with the sector; "
               "otherwise the move is company-specific, and out- or under-performance is measured against the "
               "sector peers (against NIFTY 50 when the company has no NIFTY 50 sector peers).", "small"))

    s.append(P("Why the share price moved, quarter by quarter", "h3"))
    s.append(P("Each explanation uses only the evidence listed under it: price data, results from the "
               "filings and, when processed, the quarterly earnings call. Where the evidence does not explain "
               "a company-specific move, the text says so rather than guessing.", "small"))
    for m in reversed(moves):
        block = [Pm(f'<b>{escape(m.get("label") or m["period"])}</b> &nbsp;'
                    f'<font color="{_DRIVER_COLOR.get(m.get("driver"), BODY)}">'
                    f'{escape(rd_driver_text(m.get("driver")))} · {escape(_pct(m.get("return_pct")))}</font>',
                    "bodyl"),
                 P(_clean(m.get("explanation") or ""), "body")]
        ev = m.get("evidence") or []
        if ev:
            block.append(P("Evidence: " + "  ".join(f"[{e['id']}] {e['text']}" for e in ev), "small"))
        src = "Gemini, from the evidence above" if m.get("explanation_source") == "gemini" else "rule-based"
        block.append(P(f"Explanation: {src}. Prices: {m.get('price_source') or 'n/a'}.", "small"))
        block.append(Spacer(1, 4))
        s.append(KeepTogether(block))
    s.append(P("Analysis of past share price moves only; not investment advice or a recommendation.", "small"))
    return s


# ── Quarterly tone ────────────────────────────────────────────────────────────

def _tone_s(v) -> str:
    return "—" if v is None else f"{v:+.2f}"


def ch_quarterly_tone(rows: List[dict], name: str) -> Optional[Image]:
    """Net tone per quarter (line, left axis) against comparable top-line and core-profit growth YoY (bars)."""
    if not any(r.get("net_tone") is not None for r in rows):
        return None
    labels = [_qshort(r["period"]) for r in rows]
    x = list(range(len(rows)))
    fig, a1 = plt.subplots(figsize=(7.2, 3.0))
    a2 = a1.twinx()
    w = 0.36
    for i, (key, lbl, col) in enumerate((("top_line_yoy_pct", "Top line YoY %", "#94A3B8"),
                                          ("core_profit_yoy_pct", "Core profit YoY %", TEAL))):
        vals = [r.get(key) for r in rows]
        a2.bar([k + (i - 0.5) * w for k in x], [v if v is not None else 0 for v in vals], width=w, color=col,
               alpha=0.55, label=lbl, zorder=1)
    a2.axhline(0, color="#CBD5E1", lw=0.6)
    a2.set_ylabel("Growth YoY %")
    tone = [r.get("net_tone") for r in rows]
    pts = [(k, t) for k, t in zip(x, tone) if t is not None]
    a1.plot([k for k, _ in pts], [t for _, t in pts], marker="o", ms=4, lw=2, color=BLUE, label="Net tone", zorder=3)
    for k, r in zip(x, rows):
        if r.get("n_flags"):
            a1.annotate(str(r["n_flags"]), (k, r["net_tone"]), textcoords="offset points", xytext=(0, 7),
                        ha="center", fontsize=6.5, color=RED, fontweight="bold")
    a1.set_zorder(a2.get_zorder() + 1)
    a1.patch.set_visible(False)
    a1.set_ylim(-1, 1)
    a1.set_ylabel("Net tone (−1 to +1)")
    a1.set_xticks(x)
    a1.set_xticklabels(labels)
    a1.grid(axis="y", color=RULE, lw=0.5)
    h1, l1 = a1.get_legend_handles_labels()
    h2, l2 = a2.get_legend_handles_labels()
    a1.legend(h1 + h2, l1 + l2, loc="upper center", bbox_to_anchor=(0.5, -0.1), fontsize=6.5, frameon=False,
              ncol=3)
    a1.set_title(f"{name}: management tone vs comparable growth", loc="left", fontweight="bold")
    fig.tight_layout()
    return _img(fig)


def pg_quarterly_tone(company, as_of=None) -> list:
    """Last 8 quarters of tone against comparable growth, the signals, and the latest quarter's topics."""
    from src.quarterly import store as qstore
    from src.quarterly import views
    rows = views.history(company.symbol, as_of)
    if not any(r.get("net_tone") is not None for r in rows):
        return []
    latest = max((r for r in rows if r.get("net_tone") is not None), key=lambda r: r["period"])
    s = _head(f"Quarterly tone: {_qshort(rows[0]['period'])} to {_qshort(rows[-1]['period'])}")
    rank = (f"{latest['peer_rank']} of {latest['peer_group_size']}" if latest.get("peer_rank") else "—")
    s.append(_kpi_row([
        (f"Net tone, {_qshort(latest['period'])}", _tone_s(latest["net_tone"]), latest["net_tone"] >= 0),
        ("Change vs previous quarter", _tone_s(latest.get("change_qoq")),
         None if latest.get("change_qoq") is None else latest["change_qoq"] >= 0),
        ("Tone rank among peers", rank, None),
        ("Signals in the window", str(sum(r.get("n_flags") or 0 for r in rows)), None),
    ]))
    s.append(Spacer(1, 4))
    img = ch_quarterly_tone(rows, company.symbol)
    if img:
        s.append(img)
        s.append(P("Line: combined net tone of the call, press release and results text. Bars: comparable growth "
                   "year on year (see the table). Red numbers: signals that quarter.", "cap"))
    top_lbl = next((r["top_line_label"] for r in reversed(rows) if r.get("top_line_label")), "top line")
    core_lbl = next((r["core_profit_label"] for r in reversed(rows) if r.get("core_profit_label")), "core profit")
    hdr = ("Quarter", "Net tone", "Change", "Rank", f"{top_lbl.capitalize()} YoY", "Core profit YoY",
           "Share price", "Signals")
    t = [[P(h, "th") for h in hdr]]
    for r in rows:
        t.append([P(r["label"], "tdl"),
                  Pm(f'<font color="{GREEN if (r.get("net_tone") or 0) >= 0.5 else AMBER if r.get("net_tone") is not None and r["net_tone"] < 0.35 else BODY}">'
                     f'{_tone_s(r.get("net_tone"))}</font>', "td"),
                  P(_tone_s(r.get("change_qoq")), "td"),
                  P(f"{r['peer_rank']}/{r['peer_group_size']}" if r.get("peer_rank") else "—", "td"),
                  P(_pct(r.get("top_line_yoy_pct")), "td"), P(_pct(r.get("core_profit_yoy_pct")), "td"),
                  P(_pct(r.get("return_pct")), "td"),
                  P(", ".join(f.replace("_", " ") for f in r.get("flags") or []) or "—", "tdt")])
    s.append(_grid(t, [24 * mm, 15 * mm, 14 * mm, 12 * mm, 24 * mm, 20 * mm, 17 * mm, CW - 126 * mm]))
    s.append(P(f"Core profit = {core_lbl}. Growth from the XBRL results filed with NSE; beyond ±100% it is shown as "
               "— (a low base or one-off). Rank: 1 = most positive tone among sector peers (once ≥ 4 have data) "
               "or all companies analysed that quarter. Quarters without documents have growth but no tone.", "small"))

    flags = []
    for r in reversed(rows):
        rec = qstore.load_record(company.symbol, parse_period_key(r["period"])) or {}
        for f in (rec.get("quarterly") or {}).get("flags") or []:
            flags.append((r["label"], f))
    if flags:
        s.append(P("Signals", "h3"))
        for label, f in flags:
            col = RED if f.get("severity") == "high" else AMBER
            quote = next((e for e in f.get("evidence") or [] if e.get("kind") in ("quote", "reason")), None)
            s.append(Pm(f'<b>{escape(label)}</b> · <font color="{col}"><b>{escape(f["label"])}</b></font> — '
                        f'{escape(_clean(f.get("detail") or ""))}'
                        + (f' <i>“{escape(_clean(quote["text"]))[:220]}”</i>' if quote else ""), "bodyl"))
    rec = qstore.load_record(company.symbol, parse_period_key(latest["period"])) or {}
    topics = (rec.get("quarterly") or {}).get("topics") or []
    if topics:
        s.append(P(f"Topics in {latest['label']}", "h3"))
        tt = [[P(h, "th") for h in ("Topic", "Score", "Reason")]]
        for tp in topics:
            sc = tp.get("score")
            tt.append([P(tp.get("topic") or "", "tdl"),
                       Pm(f'<font color="{GREEN if (sc or 0) > 0 else RED if (sc or 0) < 0 else MUTED}">'
                          f'{"—" if sc is None else f"{sc:+d}" if sc else "0"}</font>', "td"),
                       P(_clean(tp.get("reason") or ""), "tdt")])
        s.append(_grid(tt, [34 * mm, 14 * mm, CW - 48 * mm]))
        s.append(P("Topic scores (−2 to +2) by Gemini from the quarter's documents; the sentiment report for the "
                   "quarter has the supporting quotes.", "small"))
    s.append(P("Tone is measured with FinBERT and phrase rules for Indian results commentary; signals are rules "
               "with thresholds set on the pilot companies. Analysis only; not investment advice.", "small"))
    return s


def rd_driver_text(driver) -> str:
    from src.market.moves import DRIVER_TEXT
    return DRIVER_TEXT.get(driver or "no_data", str(driver))


def pg_appendix(company, years, co_data) -> list:
    from src.extraction.schema import MONEY_FIELDS, PER_SHARE_FIELDS, RATIO_FIELDS
    s = _head("Appendix A — all extracted values (consolidated)", MUTED)
    fields = [(f, f.replace("_", " ")) for f in MONEY_FIELDS + PER_SHARE_FIELDS + RATIO_FIELDS]
    tbl = _year_table(co_data, fields, years)
    s.append(tbl if tbl else P("No values extracted.", "bodyl"))
    st = rd.load_standalone(company.symbol)
    if st:
        s.append(PageBreak())
        s += _head("Appendix B — standalone figures", MUTED)
        s.append(P("Standalone statements of the listed entity, kept separate from the consolidated primary "
                   "basis and never mixed with it.", "small"))
        names = sorted({k for v in st.values() for k in v})
        tbl = _year_table({y: v for y, v in st.items()}, [(n, n.replace("_", " ")) for n in names],
                          [y for y in years if y in st] or sorted(st))
        if tbl:
            s.append(tbl)
    flags = [(y, co_data[y].get("validation_flags"), co_data[y].get("missing_values")) for y in years]
    flags = [f for f in flags if f[1] or f[2]]
    if flags:
        s.append(P("Data-quality notes", "h3"))
        for y, vf, mv in flags:
            if vf:
                s.append(P(f"{fy_label(y)} — checks: {'; '.join(vf) if isinstance(vf, list) else vf}", "small"))
            if mv:
                s.append(P(f"{fy_label(y)} — not found: {', '.join(mv) if isinstance(mv, list) else mv}", "small"))
    return s


_GLOSSARY = [
    ("Net tone", "Confidence-weighted sentence balance (positive − negative) / (positive + negative) from −1 to +1."),
    ("Combined tone", "Weighted mean of call (50%), press release/presentation (30%) and results text (20%)."),
    ("Uncertainty rate", "Count of hedging words per 1,000 words in management disclosures."),
    ("XBRL", "Machine-readable quarterly financial results filed with NSE (preferred over PDF reading)."),
    ("Revenue from operations", "Ind AS top line: sales of products and services plus other operating revenue."),
    ("PAT", "Profit after tax — 'Profit for the year' in the Statement of Profit and Loss."),
    ("Other equity", "Reserves and surplus, OCI reserves and other components of equity besides share capital."),
    ("Net worth", "Equity share capital + other equity (attributable to owners)."),
    ("Exceptional items", "Material, non-recurring items shown separately before tax (e.g. impairments, "
                          "gains on divestment)."),
    ("Consolidated / standalone", "Group statements including subsidiaries vs. statements of the listed "
                                  "entity alone. This report uses consolidated as the primary basis."),
    ("EBITDA", "PBT before exceptional items + finance costs + depreciation − other income."),
    ("Contingent liabilities", "Claims not acknowledged as debts (tax demands, guarantees, litigation), "
                               "disclosed in the notes."),
    ("Promoter pledge", "Share of promoter holding pledged or encumbered (SEBI SAST Reg. 31 disclosures)."),
    ("Related-party transactions", "Transactions with related parties under Ind AS 24 / SEBI LODR Reg. 23."),
    ("KMP", "Key managerial personnel: MD/CEO, whole-time directors, CFO and Company Secretary."),
    ("NII / NIM", "Net interest income; net interest margin = NII / average interest-earning assets."),
    ("GNPA / NNPA", "Gross / net non-performing assets as % of advances (Stage 3 for NBFCs under Ind AS)."),
    ("CRAR", "Capital to risk-weighted assets ratio (capital adequacy)."),
    ("CASA", "Current and savings account deposits as % of total deposits."),
    ("VNB margin", "Value of new business as % of annualised premium equivalent (life insurers)."),
    ("Solvency ratio", "Available to required solvency margin (IRDAI minimum 1.5x)."),
    ("Crore / lakh", "1 crore = 10 million = 100 lakh; 1 lakh crore = 1 trillion."),
    ("FY2024-25", "Indian fiscal year from 1 April 2024 to 31 March 2025."),
]


def pg_method(company, q_records: Optional[List[tuple]] = None,
              q_docs_section: Optional[list] = None) -> list:
    s: list = []
    if q_docs_section:
        s += q_docs_section + [Spacer(1, 10)]
    s += _head("Glossary", MUTED)
    rows = [[P("Term", "th"), P("Meaning", "th")]] + [[P(k, "tdl"), P(v, "tdt")] for k, v in _GLOSSARY]
    s.append(_grid(rows, [42 * mm, CW - 42 * mm], header_color=MUTED))
    s.append(Spacer(1, 10))
    s += _head("Data sources, method and limitations", MUTED)
    for text in (
        "Sources: quarterly earnings-call transcripts, press releases, investor presentations, NSE XBRL results, "
        "and annual reports/BRSRs listed in config/filings_manifest.csv or placed in inbox/<SYMBOL>/. "
        "Constituents follow config/nifty50.csv (and config/companies_extra.csv). Benchmarks: RBI policy-rate "
        "press releases, NIFTY 50 closes, and Yahoo Finance / user-exported daily share prices.",
        "Method: quarterly sentences are filtered for non-opinion text, matched against Indian phrase rules and "
        "direction pairs, scored with FinBERT (with optional Gemini routing below 0.70 confidence), and paired "
        "with XBRL growth and rule-based flags. Annual statements use rule-based Ind AS extraction with PDF-table "
        "and Gemini fallbacks, converted to ₹ crore; trigger narratives cite retrieved filing passages.",
        "Limitations: PDF layouts vary and scanned image-only PDFs cannot be read without OCR. FinBERT is "
        "calibrated on Indian commentary via phrase rules but remains imperfect. Mergers, demergers and recent "
        "listings break comparability. Name redaction is best-effort. Analysis of public disclosures only, not "
        "investment advice.",
    ):
        s.append(P(text))
    return s


# ── Build ─────────────────────────────────────────────────────────────────────

class _IndexedDocTemplate(BaseDocTemplate):
    """DocTemplate that captures tagged section headings for the Table of Index."""

    def handle_documentBegin(self):
        super().handle_documentBegin()
        self._toc_seq = 0

    def afterFlowable(self, flowable):
        title = getattr(flowable, "_toc_title", None)
        if title:
            level = getattr(flowable, "_toc_level", 0)
            seq = getattr(self, "_toc_seq", 0)
            self._toc_seq = seq + 1
            key = f"toc_{seq}"
            self.canv.bookmarkPage(key)
            self.notify("TOCEntry", (level, escape(title), self.page, key))


def pg_index() -> list:
    """Table of index placed immediately after the second page (About this report)."""
    s = _head("Table of index", color=INK, toc_level=None)
    s.append(P("Contents of this report with page numbers. Click any entry to jump directly to that section.", "small"))
    s.append(Spacer(1, 4))
    toc = TableOfContents(dotsMinLevel=-1)
    toc.levelStyles = [
        _s("toc0", fontName=FONT_B, fontSize=8.5, textColor=_c(INK), leading=12, leftIndent=0),
        _s("toc1", fontName=FONT, fontSize=8.0, textColor=_c(BODY), leading=11, leftIndent=12),
    ]
    toc.tableStyle = TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LINEBELOW", (0, 0), (-1, -1), 0.3, _c(RULE)),
    ])
    s.append(toc)
    return s


def build_company_pdf(symbol: str, fin_all: dict, triggers: dict, out_path: Path,
                      nlp_all: Optional[dict] = None, trend_all: Optional[dict] = None,
                      seg_all: Optional[dict] = None, as_of=None,
                      cover_tag: str = "NIFTY 50 · COMPANY & SENTIMENT ANALYSIS") -> Path:
    """Build the unified PDF report combining all quarterly (8Q) and annual sections."""
    company = config.get_company(symbol)
    if company is None:
        raise ValueError(f"Unknown NSE symbol: {symbol}")
    import generate_sentiment_pdf as gsp  # lazy import to avoid circular dependency

    co_data = fin_all.get(symbol, {})
    years = sorted(co_data)
    trigs = triggers.get(symbol, [])
    trig_set = {t["year"] for t in trigs}
    trend_co = (trend_all or {}).get(symbol, {})
    nlp_co = (nlp_all or {}).get(symbol, {})
    q_records = gsp.analysed_quarter_records(symbol, upto=as_of)
    eff_as_of = as_of or (q_records[0][0] if q_records else None)
    moves = rd.load_price_moves(symbol, as_of=eff_as_of.key if eff_as_of else None)
    if not moves:
        from src.quarterly import store as qstore
        recs = [r for r in qstore.company_records(symbol) if r.get("complete") and r.get("price")]
        if eff_as_of:
            recs = [r for r in recs if tuple(parse_period_key(r["period"])) <= tuple(eff_as_of)]
        recs.sort(key=lambda r: tuple(parse_period_key(r["period"])))
        moves = [
            {
                "period": r["period"], "label": r.get("label"),
                **(r.get("price") or {}), **(r.get("benchmarks") or {}), **(r.get("move") or {}),
                "price_source": (r.get("price") or {}).get("source"),
            }
            for r in recs[-8:]
        ]

    q_cover = None
    if q_records:
        lp, lr = q_records[0]
        lt = ((lr.get("quarterly") or {}).get("tone") or {}).get("net_tone")
        q_cover = (f"Latest analysed quarter: {lp.label}"
                   + (f" (combined tone {lt:+.2f})" if lt is not None else ""))

    peer_bundle = rd.load_peer_competition(symbol)
    story: list = [NextPageTemplate("body"), PageBreak()]
    sections = [
        pg_overview(company, years, co_data, trigs, q_records=q_records, peer_bundle=peer_bundle),
        pg_index(),
        pg_summary(company, years, co_data, trigs, trend_co),
        pg_share_price(company, moves),
        pg_quarterly_tone(company, eff_as_of),
        *gsp.quarterly_detail_sections(company, q_records, peer_bundle=peer_bundle),
        pg_financials(company, years, co_data, trig_set) if years else [],
        pg_kpis(company, years),
        pg_segments(company, years, seg_all),
        pg_governance(company, years, co_data, trig_set) if years else [],
        pg_context(company, years, co_data, trend_co, fin_all, peer_bundle=peer_bundle)
        if (years or peer_bundle.get("peers")) else [],
        pg_triggers(company, trigs),
        pg_sentiment(company, years, nlp_co, co_data),
        pg_appendix(company, years, co_data) if years else [],
        pg_method(company, q_records=q_records, q_docs_section=gsp.pg_quarterly_documents(q_records)),
    ]
    first = True
    for sec in sections:
        if not sec:
            continue
        if not first:
            story.append(PageBreak())
        story += sec
        first = False

    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = _IndexedDocTemplate(
        str(out_path), pagesize=A4, leftMargin=ML, rightMargin=MR, topMargin=MT,
        bottomMargin=MB, title=f"{company.name} — company & sentiment analysis",
        author=AUTHOR, subject="NIFTY 50 company & quarterly sentiment analysis (Ind AS, ₹ crore)",
        creator="NIFTY 50 analysis pipeline",
    )
    cover = Frame(0, 0, PAGE_W, PAGE_H, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    body = Frame(ML, MB, CW, PAGE_H - MT - MB, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    as_of_lbl = eff_as_of.label if eff_as_of else None
    doc.addPageTemplates([
        PageTemplate(id="cover", frames=[cover],
                     onPage=lambda c, d: _draw_cover(c, d, company, years, len(trigs),
                                                     as_of=as_of_lbl, q_summary=q_cover, cover_tag=cover_tag)),
        PageTemplate(id="body", frames=[body], onPage=_deco(company, as_of=as_of_lbl)),
    ])
    doc.multiBuild(story)
    return out_path


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--company", action="append", dest="companies",
                    help="NSE symbol or company name (repeatable). Default: every company with data.")
    args = ap.parse_args(argv)

    fin_all = rd.load_financials()
    if args.companies:
        symbols = []
        for q in args.companies:
            c = config.resolve_company(q)
            if not c:
                sys.exit(f"Unknown company '{q}'. Use an NSE symbol from config/nifty50.csv.")
            symbols.append(c.symbol)
    else:
        symbols = sorted(fin_all)
    if not symbols:
        sys.exit("The knowledge base has no records. Run the extraction and knowledge-base stages first.")

    triggers, nlp_all, trend_all, seg_all = rd.load_triggers(), rd.load_nlp(), rd.load_trend_flags(), rd.load_segments()
    for i, sym in enumerate(symbols, 1):
        out = OUT_DIR / f"{sym}_annual_report_analysis.pdf"
        print(f"  [{i}/{len(symbols)}] {sym} ...", end=" ", flush=True)
        try:
            build_company_pdf(sym, fin_all, triggers, out, nlp_all=nlp_all, trend_all=trend_all, seg_all=seg_all)
            print(f"done ({out.stat().st_size // 1024} KB) -> {out}")
        except Exception as exc:  # noqa: BLE001
            import traceback
            print(f"ERROR: {exc}")
            traceback.print_exc()
    print(f"\nReports in: {OUT_DIR}")


if __name__ == "__main__":
    main()
