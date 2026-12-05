"""
Quarterly sentiment report for one company-quarter (PDF).

Built from the company-quarter record (data/quarterly/records/<SYMBOL>_<period>.json)
written by scripts/run/run_company_sentiment.py.  Pages:

1. cover;
2. headline: combined tone, change vs last quarter, uncertainty, coverage,
   summary, tone by source, tone over the quarters on file;
3. earnings call: remarks vs management answers vs analyst questions, with
   the most positive and negative sentences;
4. topics: score, reason and supporting quote per topic;
5. peers: the quarter's tone for every company analysed, with gaps, growth and signals;
6. results and share price: key figures with YoY / QoQ, and how the share
   moved in the quarter;
7. documents analysed and method.

    python reports/generate_sentiment_pdf.py --company TCS --quarter FY2027Q2
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Dict, List, Optional
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "reports"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import generate_pdf_report as g  # noqa: E402
from generate_pdf_report import (AMBER, BLUE, CW, GREEN, LAV, MUTED, RED, P, Pm, _clean, _grid,  # noqa: E402
                                 _head, _img, _kpi_row, plt)
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import Spacer  # noqa: E402

from src import config  # noqa: E402
from src.common.fiscal import Period, parse_period_key  # noqa: E402
from src.quarterly import store  # noqa: E402
from src.quarterly.runner import WINDOW, latest_ended_quarter, window  # noqa: E402
from src.quarterly.sentiment import GROUP_LABEL, GROUP_WEIGHTS, PART_LABEL  # noqa: E402

DOC_LABEL = {"earnings_call": "Earnings-call transcript", "press_release": "Results press release",
             "investor_presentation": "Investor presentation", "quarterly_results": "Quarterly financial results"}


def _tone(v) -> str:
    return "—" if v is None else f"{v:+.2f}"


def _tone_word(v) -> str:
    if v is None:
        return "n/a"
    return ("strongly positive" if v >= 0.5 else "positive" if v >= 0.15 else "neutral" if v > -0.15
            else "negative" if v > -0.5 else "strongly negative")


def _tone_color(v) -> str:
    return MUTED if v is None else GREEN if v >= 0.15 else RED if v <= -0.15 else AMBER


def _pct(v) -> str:
    return "—" if v is None else f"{v:+.1f}%"


def _cr(v) -> str:
    try:
        return "—" if v is None else f"₹{float(v):,.0f} cr"
    except (TypeError, ValueError):
        return "—"


def _history(symbol: str, upto: Period, n: int = 8) -> List[Dict]:
    """Company-quarters with a tone on file, oldest first, ending at `upto`."""
    rows = []
    for r in store.all_records():
        tone = ((r.get("quarterly") or {}).get("tone") or {}).get("net_tone")
        if r.get("company") != symbol or tone is None:
            continue
        p = parse_period_key(r["period"])
        if tuple(p) <= tuple(upto):
            rows.append(r)
    rows.sort(key=lambda r: tuple(parse_period_key(r["period"])))
    return rows[-n:]


# ── Charts ────────────────────────────────────────────────────────────────────

def ch_sources(q: Dict):
    items = []
    for d in q["documents"]:
        for part, sc in d["parts"].items():
            if d["doc_type"] == "earnings_call" and part == "all" and len(d["parts"]) > 1:
                continue
            lbl = DOC_LABEL[d["doc_type"]] + ("" if part == "all" else f": {PART_LABEL[part].lower()}")
            if d.get("in_combined") is False:
                lbl += " (not in combined)"
            if sc.get("net_tone") is not None:
                items.append((lbl, sc["net_tone"]))
    tone = q["tone"]["net_tone"]
    if tone is not None:
        items.append(("Combined (weighted)", tone))
    if not items:
        return None
    fig, ax = plt.subplots(figsize=(7.2, 0.42 * len(items) + 0.8))
    ys = range(len(items))[::-1]
    ax.barh(list(ys), [v for _, v in items], color=[_tone_color(v) for _, v in items], height=0.6, zorder=2)
    ax.set_yticks(list(ys))
    ax.set_yticklabels([l for l, _ in items], fontsize=7.5)
    ax.axvline(0, color="#94A3B8", lw=0.8)
    ax.set_xlim(-1.3, 1.3)
    ax.set_xticks([-1, -0.5, 0, 0.5, 1])
    ax.set_xlabel("Net tone (−1 negative … +1 positive)", fontsize=7.5)
    ax.grid(axis="x", color="#E2E8F0", lw=0.5)
    for y, (_, v) in zip(ys, items):
        ax.text(v + (0.03 if v >= 0 else -0.03), y, f"{v:+.2f}", va="center", ha="left" if v >= 0 else "right",
                fontsize=7)
    ax.set_title("Tone by source", loc="left", fontweight="bold", fontsize=9)
    fig.tight_layout()
    return _img(fig)


def ch_history(hist: List[Dict]):
    if len(hist) < 2:
        return None
    labels = [g._qshort(r["period"]) for r in hist]
    tone = [r["quarterly"]["tone"]["net_tone"] for r in hist]
    unc = [r["quarterly"]["tone"].get("uncertainty_per_1k") for r in hist]
    fig, ax = plt.subplots(figsize=(7.2, 2.4))
    ax.plot(range(len(hist)), tone, marker="o", color=BLUE, lw=1.8, label="Combined tone")
    ax.axhline(0, color="#CBD5E1", lw=0.6)
    ax.set_ylim(-1, 1)
    ax.set_ylabel("Net tone")
    ax.set_xticks(range(len(hist)))
    ax.set_xticklabels(labels)
    if any(u is not None for u in unc):
        a2 = ax.twinx()
        a2.bar(range(len(hist)), [u or 0 for u in unc], color=LAV, alpha=0.25, width=0.5, label="Uncertainty")
        a2.set_ylabel("Uncertainty words / 1,000")
    ax.set_title("Tone over the quarters on file", loc="left", fontweight="bold", fontsize=9)
    fig.tight_layout()
    return _img(fig)


def ch_topics(topics: List[Dict]):
    t = [x for x in topics if x.get("score") is not None]
    if not t:
        return None
    fig, ax = plt.subplots(figsize=(7.2, 0.36 * len(t) + 0.8))
    ys = range(len(t))[::-1]
    ax.barh(list(ys), [x["score"] for x in t], color=[_tone_color(x["score"] / 2) for x in t], height=0.6, zorder=2)
    ax.set_yticks(list(ys))
    ax.set_yticklabels([x["topic"] for x in t], fontsize=7.5)
    ax.set_xlim(-2.2, 2.2)
    ax.set_xticks([-2, -1, 0, 1, 2])
    ax.axvline(0, color="#94A3B8", lw=0.8)
    ax.grid(axis="x", color="#E2E8F0", lw=0.5)
    ax.set_title("Management stance by topic (−2 … +2)", loc="left", fontweight="bold", fontsize=9)
    fig.tight_layout()
    return _img(fig)


# ── Pages ─────────────────────────────────────────────────────────────────────

def pg_headline(company, period: Period, q: Dict, hist: List[Dict]) -> list:
    t = q["tone"]
    missing = q.get("missing_groups") or []
    cov_full = t.get("coverage") == "full" and not missing
    s = _head(f"Sentiment in {period.label}")
    s.append(_kpi_row([
        ("Combined tone", f"{_tone(t['net_tone'])}", None if t["net_tone"] is None else t["net_tone"] >= 0),
        ("Change vs last quarter", _tone(t.get("change_qoq")),
         None if t.get("change_qoq") is None else t["change_qoq"] >= 0),
        ("Uncertainty words / 1,000", "—" if t.get("uncertainty_per_1k") is None else f"{t['uncertainty_per_1k']:.1f}",
         None),
        ("Coverage", "3 of 3 sources" if cov_full else f"{3 - len(missing)} of 3 sources",
         None if cov_full else False),
    ]))
    s.append(Spacer(1, 6))
    s.append(Pm(f"Overall, management's tone this quarter was <b>{_tone_word(t['net_tone'])}</b>"
                + (f", {'more' if t['change_qoq'] > 0 else 'less'} positive than in the previous quarter "
                   f"({_tone(t.get('previous_net_tone'))})." if t.get("change_qoq") not in (None, 0) else ".")
                + (" Missing: " + escape(", ".join(missing)) + "; their weight was shared among the "
                   "other sources." if missing else ""), "body"))
    if q.get("summary"):
        s.append(P("Summary", "h3"))
        s.append(P(_clean(q["summary"]), "body"))
        s.append(P("Summary from Gemini, based only on the documents listed at the end of this report.", "small"))
    if "flags" in q:                    # computed by src/quarterly/flags.py
        s += signals_box(q)
    signals = [] if "flags" in q else _legacy_signals(q, t)
    if signals:
        s.append(P("Signals worth a closer look", "h3"))
        for x in signals:
            s.append(P("• " + x, "bodyl"))
    img = ch_sources(q)
    if img:
        s.append(img)
    img = ch_history(hist)
    if img:
        s.append(img)
        s.append(P("Bars: uncertainty words per 1,000 words (right axis).", "cap"))
    return s


def signals_box(q: Dict) -> list:
    """The flags and peer rank stored in the block, each flag with its evidence."""
    out = [P("Signals", "h3")]
    rank = q.get("peer_rank")
    if rank:
        grp = rank.get("group")
        who = "pilot companies" if not grp or grp == "pilot" else f"{grp.replace('_', ' ')} peers"
        out.append(P(f"Tone rank this quarter: {rank['rank']} of {rank['of']} {who} "
                     f"(median net tone {_tone(rank['median_tone'])}).", "body"))
    flags = q.get("flags") or []
    if not flags:
        out.append(P("No signal crossed its threshold this quarter.", "body"))
    for f in flags:
        color = RED if f.get("severity") == "high" else AMBER
        out.append(Pm(f'<font color="{color}"><b>{escape(f["label"])}</b></font> — {escape(_clean(f["detail"]))}',
                      "bodyl"))
        for e in [e for e in f.get("evidence") or [] if e.get("kind") in ("quote", "reason")][:2]:
            src = f" ({escape(e['file'])})" if e.get("file") else ""
            out.append(Pm(f"“{escape(_clean(e['text']))}”{src}", "quote"))
    out.append(P("Signals are rules on the scores above, with thresholds set on the pilot companies' spread; "
                 "each is a prompt to read the quotes, not a conclusion.", "small"))
    return out


def _legacy_signals(q: Dict, t: Dict) -> List[str]:
    """Signals for a block stored before flags were computed."""
    signals = []
    if t.get("release_minus_call") is not None and abs(t["release_minus_call"]) >= 0.25:
        signals.append(f"The press release and presentation were {'more' if t['release_minus_call'] > 0 else 'less'} "
                       f"positive than the call ({_tone(t['release_minus_call'])}).")
    if t.get("answers_minus_remarks") is not None and abs(t["answers_minus_remarks"]) >= 0.25:
        signals.append(f"Management's answers to analysts were {'warmer' if t['answers_minus_remarks'] > 0 else 'cooler'} "
                       f"than the prepared remarks ({_tone(t['answers_minus_remarks'])}).")
    yoy = (q.get("results") or {}).get("net_income_yoy_pct")
    if t["net_tone"] is not None and yoy is not None and (
            (t["net_tone"] >= 0.15 and yoy <= -10) or (t["net_tone"] <= -0.15 and yoy >= 10)):
        signals.append(f"Tone and profit point in different directions: tone {_tone(t['net_tone'])} while profit "
                       f"after tax changed {_pct(yoy)} year on year.")
    if t.get("change_qoq") is not None and abs(t["change_qoq"]) >= 0.3:
        signals.append(f"Tone moved by {_tone(t['change_qoq'])} from last quarter, a large shift.")
    return signals


def _quotes(title: str, items: List[str], color: str) -> list:
    if not items:
        return []
    out = [Pm(f'<font color="{color}"><b>{escape(title)}</b></font>', "bodyl")]
    out += [P(f"“{_clean(x)}”", "quote") for x in items]
    return out


def pg_call(q: Dict, period: Optional[Period] = None) -> list:
    call = next((d for d in q["documents"] if d["doc_type"] == "earnings_call"), None)
    if not call:
        return []
    s = _head(f"Earnings call — {period.label}" if period else "Earnings call", toc_level=1)
    info = q.get("transcript") or {}
    if info.get("structured"):
        s.append(P(f"Speaker turns found: {info.get('management_speakers', 0)} management speakers and "
                   f"{info.get('analysts', 0)} analysts. "
                   + ("The Q&A hand-over was found, so remarks and Q&A are scored separately."
                      if info.get("qa_found") else "No Q&A hand-over was found; all turns count as remarks."),
                   "body"))
    else:
        s.append(P("Speaker turns could not be found in this transcript's layout, so it is scored as one text.",
                   "body"))
    rows = [[P(h, "th") for h in ("Part", "Net tone", "Positive", "Negative", "Neutral", "Sentences",
                                  "Uncertainty / 1,000")]]
    for part in ("remarks", "qa_management", "qa_analyst", "all"):
        sc = call["parts"].get(part)
        if not sc:
            continue
        rows.append([P(PART_LABEL[part], "tdl"),
                     Pm(f'<font color="{_tone_color(sc.get("net_tone"))}">{_tone(sc.get("net_tone"))}</font>', "td"),
                     P("—" if sc.get("pos") is None else f"{sc['pos']:.0%}", "td"),
                     P("—" if sc.get("neg") is None else f"{sc['neg']:.0%}", "td"),
                     P("—" if sc.get("neu") is None else f"{sc['neu']:.0%}", "td"),
                     P(sc.get("n_sentences") or 0, "td"),
                     P("—" if sc.get("uncertainty_per_1k") is None else f"{sc['uncertainty_per_1k']:.1f}", "td")])
    s.append(_grid(rows, [40 * mm, 20 * mm, 20 * mm, 20 * mm, 20 * mm, 20 * mm, CW - 140 * mm]))
    s.append(P("Analysts' questions are shown for context but are not part of the company's tone score.", "small"))
    mgmt = [call["parts"][k] for k in ("remarks", "qa_management", "all") if call["parts"].get(k)]
    pick = lambda key: list(dict.fromkeys(x for sc in mgmt for x in sc.get(key) or []))[:4]  # noqa: E731
    s += _quotes("Most positive management statements", pick("top_positive"), GREEN)
    s += _quotes("Most negative management statements", pick("top_negative"), RED)
    ana = call["parts"].get("qa_analyst") or {}
    s += _quotes("Analysts' most critical questions", ana.get("top_negative", []), AMBER)
    return s


def pg_topics(q: Dict, period: Optional[Period] = None) -> list:
    topics = q.get("topics") or []
    if not topics:
        return []
    s = _head(f"Topics — {period.label}" if period else "Topics", toc_level=1)
    img = ch_topics(topics)
    if img:
        s.append(img)
    rows = [[P(h, "th") for h in ("Topic", "Score", "Reason", "Supporting quote")]]
    for t in topics:
        sc = t.get("score")
        rows.append([P(t["topic"], "tdl"),
                     Pm(f'<font color="{_tone_color(None if sc is None else sc / 2)}">'
                        f'{"not discussed" if sc is None else f"{sc:+d}" if sc else "0"}</font>', "td"),
                     P(_clean(t.get("reason")), "tdt"),
                     P(f"“{_clean(t.get('quote'))}” ({GROUP_LABEL.get(t.get('source'), t.get('source') or '')})"
                       if t.get("quote") else "", "tdt")])
    s.append(_grid(rows, [30 * mm, 18 * mm, 55 * mm, CW - 103 * mm]))
    s.append(P("Scores by Gemini from the documents only; each needs its quote to be read in context.", "small"))
    return s


def ch_peers(rows: List[Dict], symbol: str):
    """Net tone of every company that quarter, the company highlighted."""
    if len(rows) < 2:
        return None
    rows = list(reversed(rows))                       # most positive at the top
    fig, ax = plt.subplots(figsize=(7.2, 0.28 * len(rows) + 0.8))
    cols = [g.BLUE if r["company"] == symbol else "#CBD5E1" for r in rows]
    ax.barh([r["company"] for r in rows], [r["net_tone"] for r in rows], color=cols, height=0.6)
    for i, r in enumerate(rows):
        if r.get("n_flags"):
            ax.annotate(f"{r['n_flags']} signal{'s' if r['n_flags'] > 1 else ''}", (r["net_tone"], i),
                        textcoords="offset points", xytext=(4, -3), fontsize=6.5, color=RED)
    med = sorted(r["net_tone"] for r in rows)[len(rows) // 2] if len(rows) % 2 else         sum(sorted(r["net_tone"] for r in rows)[len(rows) // 2 - 1:len(rows) // 2 + 1]) / 2
    ax.axvline(med, color=MUTED, lw=0.8, ls="--")
    ax.text(med, len(rows) - 0.4, f" median {med:+.2f}", fontsize=6.5, color=MUTED)
    ax.set_xlim(min(0, min(r["net_tone"] for r in rows) - 0.05), 1)
    ax.set_xlabel("Net tone (−1 to +1)")
    ax.grid(axis="x", color="#E2E8F0", lw=0.5)
    ax.set_title("Management tone this quarter, companies analysed", loc="left", fontweight="bold")
    fig.tight_layout()
    return _img(fig)


def _ch_peer_quarter_bars(rows: List[Dict], symbol: str, label: str):
    """Compare quarterly return % and core profit YoY % across peers & competitors when tone covers < 2 firms."""
    pts = [r for r in rows if r.get("return_pct") is not None or r.get("core_profit_yoy_pct") is not None]
    if len(pts) < 2:
        return None
    pts = list(reversed(pts))
    syms = [f"{r['company']}*" if r["company"] == symbol else r["company"] for r in pts]
    fig, ax = plt.subplots(figsize=(7.2, 0.34 * len(pts) + 1.0))
    y = list(range(len(pts)))
    h = 0.36
    rets = [r.get("return_pct") or 0 for r in pts]
    gros = [r.get("core_profit_yoy_pct") or 0 for r in pts]
    ax.barh([k + h / 2 for k in y], rets, height=h, color=g.BLUE, label="Quarter share return %")
    ax.barh([k - h / 2 for k in y], gros, height=h, color=g.TEAL, label="PAT / core profit YoY %")
    ax.axvline(0, color="#94A3B8", lw=0.7)
    ax.set_yticks(y)
    ax.set_yticklabels(syms)
    ax.set_xlabel("%")
    ax.grid(axis="x", color="#E2E8F0", lw=0.5)
    ax.legend(loc="best", fontsize=6.5, frameon=False, ncol=2)
    ax.set_title(f"{symbol} vs industry peers & competition — {label}", loc="left", fontweight="bold")
    fig.tight_layout()
    return _img(fig)


def pg_peers(company, period: Period, rec: Optional[Dict] = None,
             peer_bundle: Optional[dict] = None) -> list:
    """How the quarter's tone, results & share return compare with peers and direct competition."""
    from src.quarterly import store as qstore
    from src.quarterly import views
    local_rows = views.peers(period)
    by_sym: Dict[str, Dict] = {r["company"]: dict(r, _role="Target" if r["company"] == company.symbol else "Analysed peer",
                                                   _source="Local filings") for r in local_rows}
    if company.symbol not in by_sym:
        own_rec = rec or qstore.load_record(company.symbol, period)
        own = views.summary(own_rec) if own_rec else None
        if own:
            own["_role"] = "Target"
            own["_source"] = "Local filings"
            by_sym[company.symbol] = own

    pb = peer_bundle if peer_bundle is not None else g.rd.load_peer_competition(company.symbol)
    for p in (pb.get("peers") or []):
        psym = p.get("symbol")
        if not psym or psym == company.symbol:
            continue
        qm = next((q for q in (p.get("quarterly_metrics") or []) if q.get("period") == period.key), None)
        md = p.get("market_data") or {}
        if psym in by_sym:
            by_sym[psym]["_role"] = "Direct competitor" if p.get("relation") == "direct_competitor" else "Industry peer"
            continue
        if qm or md.get("market_cap_cr") is not None:
            by_sym[psym] = {
                "company": psym,
                "_role": "Direct competitor" if p.get("relation") == "direct_competitor" else "Industry peer",
                "net_tone": (qm or {}).get("tone_score"),
                "change_qoq": None,
                "release_minus_call": None,
                "answers_minus_remarks": None,
                "top_line_yoy_pct": (qm or {}).get("top_line_yoy_pct"),
                "core_profit_yoy_pct": (qm or {}).get("core_profit_yoy_pct"),
                "return_pct": (qm or {}).get("return_pct"),
                "nim_pct": (qm or {}).get("nim_pct"),
                "net_margin_pct": (qm or {}).get("net_margin_pct"),
                "flags": [],
                "n_flags": 0,
                "_source": (qm or {}).get("source") or "Online peer data",
                "_tone_note": (qm or {}).get("tone_summary") or "",
            }

    if len(by_sym) < 2:
        return []

    rows = sorted(
        by_sym.values(),
        key=lambda r: (
            0 if r["company"] == company.symbol else (1 if r.get("_role") == "Direct competitor" else 2),
            -(r["net_tone"] if r.get("net_tone") is not None else -9.0),
            r["company"],
        ),
    )
    ind_lbl = pb.get("industry") or config.industry_for(company.symbol) or company.peer_group
    s = _head(f"Peers & competition in {period.label}", toc_level=1)
    tone_rows = [r for r in rows if r.get("net_tone") is not None]
    if len(tone_rows) >= 2 and all(r.get("_source") == "Local filings" for r in tone_rows):
        img = ch_peers(sorted(tone_rows, key=lambda r: -r["net_tone"]), company.symbol)
        if img:
            s.append(img)
    else:
        img = _ch_peer_quarter_bars(rows, company.symbol, period.label)
        if img:
            s.append(img)

    t = [[P(h, "th") for h in ("Company", "Role", "Net tone", "Qtr return", "Top line YoY",
                               "Core profit YoY", "NIM / Margin", "Signals / Source")]]
    me = None
    for i, r in enumerate(rows, 1):
        if r["company"] == company.symbol:
            me = i
        sig = ", ".join(f.replace("_", " ") for f in r.get("flags") or [])
        src = sig or r.get("_source") or "—"
        margin_v = r.get("nim_pct") if company.template in ("bank", "nbfc") and r.get("nim_pct") is not None else r.get("net_margin_pct")
        t.append([
            P(r["company"], "tdl"),
            P(r.get("_role", "Peer"), "tdt"),
            P(_tone(r.get("net_tone")), "td"),
            P(_pct(r.get("return_pct")), "td"),
            P(_pct(r.get("top_line_yoy_pct")), "td"),
            P(_pct(r.get("core_profit_yoy_pct")), "td"),
            P(_pct(margin_v), "td"),
            P(src[:60], "tdt"),
        ])
    grid = _grid(t, [22 * mm, 24 * mm, 15 * mm, 17 * mm, 20 * mm, 22 * mm, 19 * mm, CW - 139 * mm])
    if me:
        from reportlab.platypus import TableStyle
        grid.setStyle(TableStyle([("BACKGROUND", (0, me), (-1, me), colors.HexColor("#DBEAFE"))]))
    s.append(grid)
    s.append(P(f"Industry focus: {ind_lbl}. Local filings supply XBRL growth and FinBERT tone for {company.symbol}; "
               "peers and direct competitors without local filings are enriched from Yahoo Finance (<SYMBOL>.NS) "
               "and online financial search for the matching quarter.", "small"))
    notes = [f"{r['company']}: {_clean(r['_tone_note'])}" for r in rows if r.get("_tone_note")]
    for n in notes[:4]:
        s.append(P(n, "small"))
    return s


def pg_results_and_price(company, period: Period, q: Dict, rec: Dict) -> list:
    r = q.get("results")
    mv = rec.get("move") or {}
    pr = rec.get("price") or {}
    if not r and not mv:
        return []
    s = _head(f"Results and share price — {period.label}", toc_level=1)
    if r:
        cur, ly, pq = r.get("this_quarter") or {}, r.get("same_quarter_last_year") or {}, r.get("previous_quarter") or {}
        fields = [("revenue", "Revenue"), ("profit_before_tax", "Profit before tax"), ("net_income", "Profit after tax")]
        if company.template == "bank":
            fields.insert(1, ("net_interest_income", "Net interest income"))
        if company.template == "insurer" and cur.get("gross_premium") is not None:
            fields = [("gross_premium", "Gross premium"), ("net_premium", "Net premium"),
                      ("revenue", "Total income (policyholders' account)")] + fields[1:]
        if cur.get("revenue_net_of_excise") is not None:
            fields.insert(1, ("revenue_net_of_excise", "Revenue net of excise duty"))
        rows = [[P(h, "th") for h in ("", period.label, "Same quarter last year", "Previous quarter", "YoY", "QoQ")]]
        for k, lbl in fields:
            rows.append([P(lbl, "tdl"), P(_cr(cur.get(k)), "td"), P(_cr(ly.get(k)), "td"), P(_cr(pq.get(k)), "td"),
                         P(_pct(r.get(f"{k}_yoy_pct")), "td"), P(_pct(r.get(f"{k}_qoq_pct")), "td")])
        ratio_rows = {"bank": (("gross_npa_pct", "Gross NPA %"), ("net_npa_pct", "Net NPA %"),
                               ("cet1_pct", "CET1 ratio %")),
                      "insurer": (("solvency_ratio", "Solvency ratio (x)"),
                                  ("persistency_13m_pct", "13th-month persistency %"))}.get(company.template, ())
        if ratio_rows:
            for k, lbl in ratio_rows:
                if all(c.get(k) is None for c in (cur, ly, pq)):
                    continue
                f = lambda v, k=k: "—" if v is None else (f"{float(v):.2f}" if k == "solvency_ratio"  # noqa: E731
                                                          else f"{float(v):.2f}%")
                rows.append([P(lbl, "tdl"), P(f(cur.get(k)), "td"), P(f(ly.get(k)), "td"), P(f(pq.get(k)), "td"),
                             P("", "td"), P("", "td")])
        s.append(_grid(rows, [38 * mm, 28 * mm, 30 * mm, 28 * mm, 23 * mm, CW - 147 * mm]))
        if r.get("excise_change_note"):
            s.append(P(f"Revenue includes excise duty, which rose from {_cr(ly.get('excise_duty'))} to "
                       f"{_cr(cur.get('excise_duty'))} after a change in duty structure, so reported revenue growth "
                       "is not like-for-like.", "bodyl"))
        cs = r.get("company_stated") or {}
        if cs.get("revenue_growth_yoy_pct") is not None:
            s.append(P(f"The company's own headline: revenue {_pct(cs['revenue_growth_yoy_pct'])} YoY"
                       + (f" — “{_clean(cs.get('quote'))[:220]}”" if cs.get("quote") else "") + ".", "bodyl"))
        if r.get("source") == "xbrl":
            f = r.get("files") or {}
            missing = [n for n, key in (("same quarter last year", "same_quarter_last_year"),
                                        ("previous quarter", "previous_quarter")) if not f.get(key)]
            s.append(P(f"{(r.get('basis') or 'consolidated').capitalize()} figures from the XBRL results filed with "
                       f"NSE ({f.get('this_quarter') or 'file on record'}), in ₹ crore; comparatives from the "
                       "filings for those quarters"
                       + (f" (none on file for the {' and '.join(missing)})" if missing else "") + "."
                       + (" Asset-quality and capital ratios are the bank's standalone figures."
                          if company.template == "bank" else ""), "small"))
            gaps = r.get("gemini_check") or []
            names = {"revenue": "revenue", "net_income": "profit after tax"}
            if gaps:
                s.append(Pm(f'<font color="{RED}"><b>Check:</b> ' + escape(
                    "; ".join(f"Gemini read {names.get(g['field'], g['field'])} from the documents as "
                              f"{_cr(g['gemini'])}, {g['gap_pct']:.1f}% away from the XBRL figure of {_cr(g['xbrl'])}"
                              for g in gaps) + ". The XBRL figure is used.") + "</font>", "bodyl"))
            elif any(v is not None for v in (r.get("gemini_figures") or {}).values()):
                s.append(P("Gemini's reading of the results filing agrees with XBRL within 1%.", "small"))
        else:
            s.append(P(f"{(r.get('basis') or 'consolidated').capitalize()} figures read by Gemini from the "
                       f"{r.get('read_from') or 'results filing'}"
                       + (", as no readable results filing is on file," if (r.get("read_from") or "").startswith("press")
                          else "")
                       + f" (printed in {r.get('unit_in_filing') or 'n/a'}), converted to ₹ crore; no XBRL filing "
                       "is on file for this quarter. Check against the filing before relying on them.", "small"))
        if r.get("check"):
            s.append(Pm(f'<font color="{RED}"><b>Check:</b> {escape(r["check"])}</font>', "bodyl"))
        comp = r.get("comparable") or {}
        if comp:
            parts = []
            for k in ("top_line", "core_profit"):
                c = comp.get(k) or {}
                if c.get("label"):
                    g_ = _pct(c["yoy_pct"]) if c.get("yoy_pct") is not None else (c.get("yoy_note") or "n/a")
                    parts.append(f"{c['label']} {g_} year on year")
            s.append(P("Comparable growth (used by the signals): " + "; ".join(parts) + ".", "bodyl"))
        t = q["tone"]["net_tone"]
        yoy = r.get("net_income_yoy_pct")
        if "flags" not in q and t is not None and yoy is not None and ((t >= 0.15 and yoy <= -10) or (t <= -0.15 and yoy >= 10)):
            s.append(P(f"Tone and profit growth point in different directions this quarter (tone {_tone(t)}, "
                       f"PAT {_pct(yoy)} YoY).", "bodyl"))
    if pr.get("return_pct") is not None:
        b = rec.get("benchmarks") or {}
        s.append(P("Share price in the quarter", "h3"))
        s.append(_kpi_row([("Share price", _pct(pr["return_pct"]), pr["return_pct"] >= 0),
                           ("NIFTY 50", _pct(b.get("nifty_return_pct")), (b.get("nifty_return_pct") or 0) >= 0),
                           ("Sector peers", _pct(b.get("sector_return_pct")),
                            None if b.get("sector_return_pct") is None else b["sector_return_pct"] >= 0),
                           ("vs sector peers", g._pp(b.get("excess_vs_sector_pp")),
                            None if b.get("excess_vs_sector_pp") is None else b["excess_vs_sector_pp"] >= 0)]))
        s.append(Spacer(1, 4))
        s.append(Pm(f"<b>Main driver:</b> {escape(g.rd_driver_text(mv.get('driver')))}", "bodyl"))
        if mv.get("explanation"):
            s.append(P(_clean(mv["explanation"]), "body"))
            ev = mv.get("evidence") or []
            if ev:
                s.append(P("Evidence: " + "  ".join(f"[{e['id']}] {e['text']}" for e in ev), "small"))
    return s


def pg_method(q: Dict) -> list:
    s = _head("Documents and method", MUTED)
    rows = [[P(h, "th") for h in ("Document", "File", "Pages", "Characters")]]
    for d in q["documents"]:
        rows.append([P(DOC_LABEL[d["doc_type"]], "tdl"), P(d["file"], "tdt"), P(d["pages"], "td"),
                     P(f"{d['chars']:,}", "td")])
    s.append(_grid(rows, [45 * mm, CW - 95 * mm, 20 * mm, 30 * mm], header_color=MUTED))
    w = q["tone"].get("weights_used") or {}
    s.append(Spacer(1, 6))
    for line in (
        f"Tone: every sentence scored with {q['tone'].get('method') or 'FinBERT'}. Net tone = (positive − negative) "
        "/ (positive + negative), confidence-weighted, from −1 to +1. A whole document reads close to 0 when "
        "positive and negative statements balance.",
        "Combined tone: weighted mean of the source groups — "
        + ", ".join(f"{GROUP_LABEL[k]} {GROUP_WEIGHTS[k]:.0%}" for k in GROUP_WEIGHTS)
        + ("; weights used this quarter: " + ", ".join(f"{GROUP_LABEL[k]} {v:.0%}" for k, v in w.items())
           if w and set(w) != set(GROUP_WEIGHTS) else "")
        + ". For the call, management's remarks and answers count; analysts' questions do not.",
        *[f"{DOC_LABEL[d['doc_type']]} {d['file']}: {d['excluded_reason']}; scored and shown, but not part "
          "of the combined tone." for d in q["documents"] if d.get("in_combined") is False],
        "Uncertainty: hedging words (uncertain, headwinds, cautious, may, could, …) per 1,000 words.",
        "Topics, summary and key figures: Gemini, from the documents only; each topic carries a supporting quote."
        if q.get("llm_used") else "Topics, summary and key figures need Gemini (GEMINI_API_KEY); they were skipped.",
        "People are referred to by role; names are removed from quotes.",
        "Analysis of public company disclosures only. Not investment advice or a recommendation.",
    ):
        s.append(P(line, "small"))
    return s


def analysed_quarter_records(symbol: str, upto: Optional[Period] = None,
                             n: int = WINDOW) -> List[tuple]:
    """[(Period, record)] for analysed quarters in the 8-quarter window ending at `upto`, newest first."""
    recs = store.company_records(symbol)
    if not recs:
        return []
    if upto is None:
        doc_periods = [parse_period_key(r["period"]) for r in recs
                       if ((r.get("quarterly") or {}).get("documents"))]
        all_periods = [parse_period_key(r["period"]) for r in recs if r.get("period")]
        upto = max(doc_periods or all_periods, default=None) or latest_ended_quarter()
    by_key = {r["period"]: r for r in recs if ((r.get("quarterly") or {}).get("documents"))}
    out = []
    for p in reversed(window(upto, n)):
        rec = by_key.get(p.key)
        if rec:
            out.append((p, rec))
    return out


def quarterly_detail_sections(company, q_records: List[tuple],
                              peer_bundle: Optional[dict] = None) -> List[list]:
    """Per-quarter headline, call, topics, peers & competition, and results sections across the 8Q window."""
    sections: List[list] = []
    pb = peer_bundle if peer_bundle is not None else g.rd.load_peer_competition(company.symbol)
    for period, rec in q_records:
        q = rec.get("quarterly") or {}
        if not q.get("documents"):
            continue
        sections.extend([
            pg_headline(company, period, q, _history(company.symbol, period)),
            pg_call(q, period=period),
            pg_topics(q, period=period),
            pg_peers(company, period, rec=rec, peer_bundle=pb),
            pg_results_and_price(company, period, q, rec),
        ])
    return [sec for sec in sections if sec]


def pg_quarterly_documents(q_records: List[tuple]) -> list:
    """Consolidated table of quarterly documents analysed across the 8-quarter window."""
    if not q_records:
        return []
    s = _head("Quarterly documents and scoring method", MUTED)
    rows = [[P(h, "th") for h in ("Quarter", "Document", "File", "Pages", "Characters")]]
    excluded: List[str] = []
    methods = set()
    llm_any = False
    for period, rec in q_records:
        q = rec.get("quarterly") or {}
        tone = q.get("tone") or {}
        if tone.get("method"):
            methods.add(tone["method"])
        llm_any = llm_any or bool(q.get("llm_used"))
        for d in q.get("documents") or []:
            doc_label = DOC_LABEL.get(d.get("doc_type", ""), d.get("doc_type", "—"))
            rows.append([
                P(g._qshort(period.key), "tdl"),
                P(doc_label, "tdt"),
                P(d.get("file", "—"), "tdt"),
                P(d.get("pages", "—"), "td"),
                P(f"{d['chars']:,}" if d.get("chars") is not None else "—", "td"),
            ])
            if d.get("in_combined") is False and d.get("excluded_reason"):
                excluded.append(f"{g._qshort(period.key)} {doc_label} "
                                f"{d.get('file', '—')}: {d['excluded_reason']}; scored and shown, but excluded from combined tone.")
    s.append(_grid(rows, [20 * mm, 38 * mm, CW - 103 * mm, 18 * mm, 27 * mm], header_color=MUTED))
    s.append(Spacer(1, 6))
    method_str = ", ".join(sorted(methods)) or "FinBERT"
    notes = [
        f"Quarterly tone: sentences scored with {method_str}. Net tone = (positive − negative) / "
        "(positive + negative), confidence-weighted, from −1 to +1.",
        "Combined tone: weighted mean of source groups — "
        + ", ".join(f"{GROUP_LABEL[k]} {GROUP_WEIGHTS[k]:.0%}" for k in GROUP_WEIGHTS)
        + ". Missing groups are reweighted proportionally. For earnings calls, management remarks and answers "
        "count; analyst questions are shown for context only.",
        *excluded,
        "Uncertainty: hedging words (uncertain, headwinds, cautious, may, could, …) per 1,000 words.",
        "Topics, summary and fallback figures: Gemini from the documents only; each topic carries a supporting quote."
        if llm_any else "Topics, summary and fallback figures require Gemini (GEMINI_API_KEY); skipped when disabled.",
    ]
    for line in notes:
        s.append(P(line, "small"))
    return s


def build_sentiment_pdf(symbol: str, period: Period, out_path: Optional[Path] = None) -> Path:
    company = config.get_company(symbol)
    if company is None:
        raise ValueError(f"Unknown NSE symbol: {symbol}")
    rec = store.load_record(symbol, period) or {}
    q = rec.get("quarterly") or {}
    if not q.get("documents"):
        raise ValueError(f"No document analysis on file for {symbol} {period.key}; "
                         "run scripts/run/run_company_sentiment.py first.")
    import report_data as rd  # noqa: E402
    out_path = out_path or config.REPORTS_OUT_DIR / period.key / f"{symbol}_sentiment_{period.key}.pdf"
    return g.build_company_pdf(
        symbol,
        rd.load_financials(),
        rd.load_triggers(),
        out_path,
        nlp_all=rd.load_nlp(),
        trend_all=rd.load_trend_flags(),
        seg_all=rd.load_segments(),
        as_of=period,
        cover_tag="NIFTY 50 · QUARTERLY SENTIMENT & COMPANY ANALYSIS",
    )


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Quarterly sentiment PDF for one company")
    ap.add_argument("--company", required=True)
    ap.add_argument("--quarter", required=True, help="e.g. FY2027Q2")
    a = ap.parse_args(argv)
    c = config.resolve_company(a.company)
    if not c:
        ap.error(f"unknown company {a.company!r}")
    print(build_sentiment_pdf(c.symbol, parse_period_key(a.quarter.upper())))


if __name__ == "__main__":
    main()
