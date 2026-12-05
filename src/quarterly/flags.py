"""
Quarterly signals: rule-based flags and the peer rank, from the stored quarterly blocks.

    changed = update_flags(companies, periods)      # {company: [period keys whose flags or rank changed]}

No model calls: everything comes from what the sentiment step stored (tone, parts, topics, comparable
growth), so flags are recomputed on every run and a new quarter or a new company updates them.

Each flag is a dict stored in the quarterly block under "flags":
    {flag, label, severity, value, threshold, detail, evidence: [{kind, text, file}]}
and the peer rank under "peer_rank".  The knowledge base table `quarterly_flags` holds one row per flag.

Thresholds (THRESHOLDS) were set on the pilot's spread (docs/QUARTERLY_DESIGN.md, Phase 4).  Rules that
compare with "usual" gaps use the median across every company-quarter in the window, so they adjust as
coverage grows.  A quarter without an earnings call gets no call-based flags, and a tone change is measured
on the document groups both quarters have.
"""
from __future__ import annotations

import json
import sqlite3
from statistics import median
from typing import Callable, Dict, List, Optional, Tuple

from .. import config
from ..common.fiscal import Period, prev_quarter
from ..common.redact import redact_names
from . import store

THRESHOLDS = {
    "tone_change": 0.20,          # |change vs previous quarter| in net tone
    "gap_vs_usual": 0.30,         # distance from the window's median release-minus-call / answers-minus-remarks gap
    "uncertainty_rise": 1.5,      # uncertainty words per 1,000 above the company's own earlier average
    "growth_fall": -10.0,         # comparable profit growth YoY (%) that an upbeat tone sits badly with
    "growth_rise": 15.0,          # ... and that a downbeat tone sits badly with
    "topic_drop": 2,              # fall in a topic score (−2..+2) vs the previous quarter, ending below zero
    "low_rank_pct": 10.0,         # bottom tenth of tone in the comparison group
    "min_group": 4,               # fewer companies than this that quarter: no rank flag
}
LABELS = {
    "tone_drop": "Tone fell sharply",
    "tone_rise": "Tone rose sharply",
    "release_brighter": "Release brighter than the call",
    "qa_cooler": "Answers cooler than prepared remarks",
    "uncertainty_spike": "More uncertainty language",
    "tone_vs_growth": "Tone out of line with growth",
    "topic_turn": "Topic turned down",
    "low_rank": "Lowest tone among peers",
}
PEER_GROUP = "pilot"          # every company in the run; sector groups once peers' documents are on file
MAX_QUOTES = 2

Block = Dict


# ── Evidence helpers ─────────────────────────────────────────────────────────

def _clean(s: str) -> str:
    return redact_names(s or "", use_spacy=False).strip()


def _quotes(block: Block, doc_types: Tuple[str, ...], parts: Tuple[str, ...], side: str,
            n: int = MAX_QUOTES) -> List[Dict]:
    """The strongest `side` ('top_negative' / 'top_positive') sentences from the given documents and parts."""
    out = []
    for d in block.get("documents") or []:
        if d.get("doc_type") not in doc_types:
            continue
        for part in parts:
            for s in ((d.get("parts") or {}).get(part) or {}).get(side) or []:
                out.append({"kind": "quote", "text": _clean(s), "file": d.get("file"), "part": part})
    return out[:n]


CALL = ("earnings_call",)
RELEASE = ("press_release", "investor_presentation")
ALL_DOCS = CALL + RELEASE + ("quarterly_results",)
ALL_PARTS = ("remarks", "qa_management", "all")


def _fig(text: str, file: Optional[str] = None) -> Dict:
    return {"kind": "figure", "text": text, "file": file}


def _flag(name: str, value, threshold, detail: str, evidence: List[Dict], strong: bool) -> Dict:
    return {"flag": name, "label": LABELS[name], "severity": "high" if strong else "medium",
            "value": value, "threshold": threshold, "detail": detail, "evidence": evidence}


# ── Rules ─────────────────────────────────────────────────────────────────────

def shared_tone_change(block: Block, prev: Optional[Block]) -> Optional[Dict]:
    """
    Change in net tone vs the previous quarter on the document groups both quarters have (a quarter
    without its results filing or call would otherwise move the combined tone by its mix alone).
    {change, now, before, groups} or None when the quarters share no group.
    """
    from .sentiment import GROUP_WEIGHTS
    a = (block.get("tone") or {}).get("groups") or {}
    b = ((prev or {}).get("tone") or {}).get("groups") or {}
    shared = [g for g in GROUP_WEIGHTS if a.get(g) is not None and b.get(g) is not None]
    if not shared:
        return None
    w = sum(GROUP_WEIGHTS[g] for g in shared)
    now = sum(a[g] * GROUP_WEIGHTS[g] for g in shared) / w
    before = sum(b[g] * GROUP_WEIGHTS[g] for g in shared) / w
    return {"change": round(now - before, 3), "now": round(now, 3), "before": round(before, 3), "groups": shared}


def _tone_flags(block: Block, prev: Optional[Block]) -> List[Dict]:
    sc = shared_tone_change(block, prev)
    th = THRESHOLDS["tone_change"]
    if not sc or abs(sc["change"]) < th:
        return []
    ch = sc["change"]
    down = ch < 0
    name = "tone_drop" if down else "tone_rise"
    t = block.get("tone") or {}
    same_mix = set(sc["groups"]) == set((t.get("groups") or {}))
    basis = "" if same_mix and set(sc["groups"]) == set(((prev or {}).get("tone") or {}).get("groups") or {})         else f" on the documents both quarters have ({', '.join(sc['groups'])})"
    detail = (f"Net tone {sc['before']:+.2f} → {sc['now']:+.2f}{basis} "
              f"({ch:+.2f} vs the previous quarter; threshold ±{th:.2f}).")
    ev = [_fig(detail)] + _quotes(block, ALL_DOCS, ALL_PARTS, "top_negative" if down else "top_positive")
    return [_flag(name, ch, (-th if down else th), detail, ev, abs(ch) >= round(1.5 * th, 3))]


def _gap_flags(block: Block, usual: Dict[str, Optional[float]]) -> List[Dict]:
    t = block.get("tone") or {}
    out, th = [], THRESHOLDS["gap_vs_usual"]
    g, u = t.get("release_minus_call"), usual.get("release_minus_call")
    if g is not None and u is not None and g - u >= th:
        detail = (f"Press release minus call tone {g:+.2f}, against a usual gap of {u:+.2f} across the companies "
                  f"(threshold +{th:.2f} above usual).")
        ev = ([_fig(detail)] + _quotes(block, RELEASE, ("all",), "top_positive", 1)
              + _quotes(block, CALL, ("remarks", "qa_management"), "top_negative"))
        out.append(_flag("release_brighter", round(g - u, 3), th, detail, ev, g - u >= round(1.5 * th, 3)))
    g, u = t.get("answers_minus_remarks"), usual.get("answers_minus_remarks")
    if g is not None and u is not None and g - u <= -th:
        detail = (f"Management answers minus prepared remarks {g:+.2f}, against a usual gap of {u:+.2f} "
                  f"(threshold {th:.2f} below usual).")
        ev = [_fig(detail)] + _quotes(block, CALL, ("qa_management",), "top_negative")
        out.append(_flag("qa_cooler", round(g - u, 3), -th, detail, ev, g - u <= -round(1.5 * th, 3)))
    return out


def _uncertainty_flag(block: Block, history: List[Block]) -> List[Dict]:
    cur = (block.get("tone") or {}).get("uncertainty_per_1k")
    past = [(h.get("tone") or {}).get("uncertainty_per_1k") for h in history]
    past = [v for v in past if v is not None]
    if cur is None or not past:
        return []
    base = sum(past) / len(past)
    th = THRESHOLDS["uncertainty_rise"]
    if cur - base < th:
        return []
    detail = (f"{cur:.1f} uncertainty words per 1,000 against the company's earlier average of {base:.1f} "
              f"({len(past)} quarter(s); threshold +{th:.1f}).")
    return [_flag("uncertainty_spike", round(cur - base, 2), th, detail, [_fig(detail)], cur - base >= 2 * th)]


def _growth_flag(block: Block, tone_median: Optional[float], tone_q1: Optional[float]) -> List[Dict]:
    t = (block.get("tone") or {}).get("net_tone")
    r = block.get("results") or {}
    cp = (r.get("comparable") or {}).get("core_profit") or {}
    g = cp.get("yoy_pct")
    if t is None or g is None or tone_median is None:
        return []
    file = (r.get("files") or {}).get("this_quarter")
    src = "XBRL filing" if r.get("source") == "xbrl" else "results documents"
    fig = _fig(f"{cp.get('label', 'profit').capitalize()} {g:+.1f}% year on year ({src}).", file)
    fall, rise = THRESHOLDS["growth_fall"], THRESHOLDS["growth_rise"]
    if t >= tone_median and g <= fall:
        detail = (f"Net tone {t:+.2f} is at or above the companies' median ({tone_median:+.2f}) while "
                  f"{cp.get('label')} fell {abs(g):.1f}% year on year (threshold {fall:.0f}%).")
        ev = [_fig(detail), fig] + _quotes(block, ALL_DOCS, ALL_PARTS, "top_positive")
        return [_flag("tone_vs_growth", g, fall, detail, ev, g <= 2 * fall)]
    if tone_q1 is not None and t <= tone_q1 and g >= rise:
        detail = (f"Net tone {t:+.2f} is in the companies' bottom quarter (≤ {tone_q1:+.2f}) while "
                  f"{cp.get('label')} grew {g:.1f}% year on year (threshold +{rise:.0f}%).")
        ev = [_fig(detail), fig] + _quotes(block, ALL_DOCS, ALL_PARTS, "top_negative")
        return [_flag("tone_vs_growth", g, rise, detail, ev, g >= 2 * rise)]
    return []


def _topic_flags(block: Block, prev: Optional[Block]) -> List[Dict]:
    before = {t.get("topic"): t for t in (prev or {}).get("topics") or [] if t.get("score") is not None}
    out, th = [], THRESHOLDS["topic_drop"]
    for t in block.get("topics") or []:
        p = before.get(t.get("topic"))
        if t.get("score") is None or not p:
            continue
        drop = t["score"] - p["score"]
        if drop <= -th and t["score"] < 0:
            detail = f"{t['topic']}: score {p['score']:+d} → {t['score']:+d} (threshold −{th})."
            ev = [_fig(detail)]
            if t.get("reason"):
                ev.append({"kind": "reason", "text": _clean(t["reason"]), "file": None})
            if t.get("quote"):
                ev.append({"kind": "quote", "text": _clean(t["quote"]), "file": t.get("source")})
            out.append(_flag("topic_turn", drop, -th, detail, ev, drop <= -2 * th))
    return out


def _rank_flag(rank: Optional[Dict]) -> List[Dict]:
    if not rank or rank["of"] < THRESHOLDS["min_group"] or rank["percentile"] > THRESHOLDS["low_rank_pct"]:
        return []
    grp = rank.get("group")
    group_lbl = "companies" if not grp or grp == PEER_GROUP else f"{grp.replace('_', ' ')} peers"
    detail = (f"Net tone ranks {rank['rank']} of {rank['of']} {group_lbl} this quarter "
              f"(percentile {rank['percentile']:.0f}; median {rank['median_tone']:+.2f}).")
    return [_flag("low_rank", rank["percentile"], THRESHOLDS["low_rank_pct"], detail, [_fig(detail)],
                  rank["rank"] == rank["of"])]


# ── Peer rank ─────────────────────────────────────────────────────────────────

def peer_ranks(tones: Dict[str, float]) -> Dict[str, Dict]:
    """{company: {rank, of, percentile, median_tone}}: rank 1 = most positive; ties share the best rank and
    the middle percentile; percentile 100 = top, 0 = bottom."""
    n = len(tones)
    if not n:
        return {}
    med = round(median(tones.values()), 3)
    out = {}
    for c, t in tones.items():
        rank = 1 + sum(1 for v in tones.values() if v > t)
        below = sum(1 for v in tones.values() if v < t)
        tied = sum(1 for v in tones.values() if v == t) - 1
        pct = 100.0 if n == 1 else round((below + tied / 2) / (n - 1) * 100, 1)    # ties share the middle
        out[c] = {"rank": rank, "of": n, "percentile": pct, "median_tone": med}
    return out


# ── Run ───────────────────────────────────────────────────────────────────────

def _quantile(vals: List[float], q: float) -> Optional[float]:
    v = sorted(vals)
    if not v:
        return None
    i = (len(v) - 1) * q
    lo, hi = int(i), min(int(i) + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (i - lo), 3)


def compute(blocks: Dict[Tuple[str, str], Block], history: Callable[[str, Period, int], List[Block]],
            periods: List[Period]) -> Dict[Tuple[str, str], Dict]:
    """
    {(company, period key): {"flags": [...], "peer_rank": {...} or None}} for every block with a tone.
    `blocks` holds the window's quarterly blocks; `history(company, period, n)` returns up to n earlier blocks
    (most recent first), which may reach before the window.
    """
    with_tone = {k: b for k, b in blocks.items() if (b.get("tone") or {}).get("net_tone") is not None}
    tones = [b["tone"]["net_tone"] for b in with_tone.values()]
    usual = {g: (round(median(v), 3) if v else None) for g, v in (
        (g, [b["tone"][g] for b in with_tone.values() if b["tone"].get(g) is not None])
        for g in ("release_minus_call", "answers_minus_remarks"))}
    tone_med, tone_q1 = _quantile(tones, 0.5), _quantile(tones, 0.25)
    uni = config.load_universe()
    min_group = THRESHOLDS["min_group"]
    ranks: Dict[Tuple[str, str], Dict] = {}
    for p in periods:
        per = {c: b["tone"]["net_tone"] for (c, k), b in with_tone.items() if k == p.key}
        by_sector: Dict[str, Dict[str, float]] = {}
        for c, t in per.items():
            co = uni.get(c)
            if co and co.peer_group:
                by_sector.setdefault(co.peer_group, {})[c] = t
        sector_ranks: Dict[str, Dict] = {}
        for grp, members in by_sector.items():
            if len(members) >= min_group:
                for c, r in peer_ranks(members).items():
                    sector_ranks[c] = dict(r, group=grp)
        all_ranks = peer_ranks(per)
        for c in per:
            ranks[(c, p.key)] = sector_ranks.get(c) or dict(all_ranks[c], group=PEER_GROUP)
    out = {}
    for (c, k), b in with_tone.items():
        p = next(x for x in periods if x.key == k)
        hist = history(c, p, 4)
        prev = hist[0] if hist and hist[0].get("_period") == prev_quarter(p).key else None
        flags = (_tone_flags(b, prev) + _gap_flags(b, usual) + _uncertainty_flag(b, hist)
                 + _growth_flag(b, tone_med, tone_q1) + _topic_flags(b, prev) + _rank_flag(ranks.get((c, k))))
        out[(c, k)] = {"flags": flags, "peer_rank": ranks.get((c, k))}
    return out


def _history_from_store(company: str, period: Period, n: int) -> List[Block]:
    out, p = [], period
    for _ in range(n):
        p = prev_quarter(p)
        b = (store.load_record(company, p) or {}).get("quarterly") or {}
        if (b.get("tone") or {}).get("net_tone") is not None:
            out.append(dict(b, _period=p.key))
    return out


def update_flags(companies: List[str], periods: List[Period]) -> Dict[str, List[str]]:
    """Recompute flags and peer ranks for the window and save the blocks that changed."""
    blocks = {}
    for c in companies:
        for p in periods:
            b = (store.load_record(c, p) or {}).get("quarterly")
            if b:
                blocks[(c, p.key)] = b
    result = compute(blocks, _history_from_store, periods)
    changed: Dict[str, List[str]] = {}
    for (c, k), new in result.items():
        b = blocks[(c, k)]
        if b.get("flags") != new["flags"] or b.get("peer_rank") != new["peer_rank"]:
            b["flags"], b["peer_rank"] = new["flags"], new["peer_rank"]
            store.save_quarterly_block(c, next(p for p in periods if p.key == k), b)
            changed.setdefault(c, []).append(k)
    return changed


# ── Knowledge base ────────────────────────────────────────────────────────────

DDL = """
CREATE TABLE IF NOT EXISTS quarterly_flags (
    company TEXT NOT NULL, period TEXT NOT NULL, fy_end INTEGER, quarter INTEGER,
    flag TEXT NOT NULL, label TEXT, severity TEXT, value REAL, threshold REAL,
    detail TEXT, evidence TEXT,
    peer_rank INTEGER, peer_group_size INTEGER, peer_percentile REAL
);
CREATE INDEX IF NOT EXISTS idx_qflags_company_period ON quarterly_flags(company, period);
"""


def load_into_db(conn: sqlite3.Connection, records: List[Dict]) -> int:
    """Replace quarterly_flags with the flags in the given records. Returns the row count."""
    conn.executescript(DDL)
    conn.execute("DELETE FROM quarterly_flags")
    n = 0
    for r in records:
        q = r.get("quarterly") or {}
        rank = q.get("peer_rank") or {}
        for f in q.get("flags") or []:
            conn.execute(
                "INSERT INTO quarterly_flags(company, period, fy_end, quarter, flag, label, severity, value, "
                "threshold, detail, evidence, peer_rank, peer_group_size, peer_percentile) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [r["company"], r["period"], r.get("fy_end"), r.get("quarter"), f["flag"], f.get("label"),
                 f.get("severity"), f.get("value"), f.get("threshold"), f.get("detail"),
                 json.dumps(f.get("evidence") or [], ensure_ascii=False),
                 rank.get("rank"), rank.get("of"), rank.get("percentile")])
            n += 1
    conn.commit()
    return n
