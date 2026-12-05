"""
Sentiment step of the quarterly run.

For every company-quarter in the window with documents filed under
data/reports/<SYMBOL>/ (by the downloader or the drop folder), score the
documents unless the stored analysis already covers exactly those files.
So a second run adds nothing, and a newly downloaded quarter (or an extra
document for a quarter already analysed) is picked up on the next run.

Quarters are processed oldest first, so each one's change vs the previous
quarter uses the analysis just made.  When an older quarter is analysed after
a newer one, the newer quarter's change vs previous quarter is updated too.

Key figures: the NSE XBRL files under data/quarterly/xbrl/<SYMBOL>/ are read
first (src/quarterly/financials.py), including the four quarters before the
window, so growth year on year has its comparatives.  A quarter with XBRL
takes its figures from there and keeps Gemini's reading as a cross-check;
without XBRL, Gemini's figures stay.  Adding XBRL files later updates the
figures without re-scoring the documents.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .. import config
from ..common.fiscal import Period, next_quarter, parse_period_key as parse_key, period_from_filename, prev_quarter
from . import financials
from . import intake as ib
from . import sentiment, store

Docs = Dict[str, List[Path]]


@dataclass
class SentimentResult:
    analysed: Dict[str, List[str]] = field(default_factory=dict)    # company -> periods analysed this run
    current: Dict[str, List[str]] = field(default_factory=dict)     # company -> periods already up to date
    no_documents: Dict[str, List[str]] = field(default_factory=dict)
    figures_updated: Dict[str, List[str]] = field(default_factory=dict)  # key figures changed (e.g. XBRL added)
    xbrl: Dict[str, List[str]] = field(default_factory=dict)             # company -> periods with XBRL figures
    notes: List[str] = field(default_factory=list)

    @property
    def n_analysed(self) -> int:
        return sum(len(v) for v in self.analysed.values())


def document_index(companies: List[str], periods: List[Period],
                   reports_dir: Optional[Path] = None) -> Dict[Tuple[str, Period], Docs]:
    """Filed documents per (company, quarter), from one scan of data/reports/."""
    from ..ingestion.discovery import doc_type_of, find_quarterly_documents
    wanted = set(periods)
    out: Dict[Tuple[str, Period], Docs] = {}
    for p in find_quarterly_documents(companies, reports_dir=reports_dir):
        per = period_from_filename(p.stem)
        if per in wanted:
            out.setdefault((p.parent.name, per), {}).setdefault(doc_type_of(p), []).append(p)
    return out


def file_names(docs: Docs) -> List[str]:
    return sorted(p.name for ps in docs.values() for p in ps)


def state(block: Optional[Dict], docs: Docs) -> str:
    """
    'none' (no documents), 'new' (not analysed), 'changed' (files differ from the analysis),
    'retry' (a Gemini call failed last time, e.g. the model was overloaded) or 'current'.
    """
    if not docs:
        return "none"
    if not block or not block.get("documents"):
        return "new"
    analysed = sorted(d["file"] for d in block["documents"])
    if analysed != file_names(docs):
        return "changed"
    return "retry" if block.get("llm_errors") else "current"


_WHY = {"new": "new", "changed": "documents changed", "retry": "retrying failed Gemini call"}


def _relink_next(symbol: str, period: Period, block: Dict) -> bool:
    """Update the following quarter's change vs previous quarter after `period` was (re)analysed."""
    nxt = store.load_record(symbol, next_quarter(period))
    q = (nxt or {}).get("quarterly") or {}
    tone = q.get("tone")
    if not tone:
        return False
    prev = (block.get("tone") or {}).get("net_tone")
    cur = tone.get("net_tone")
    tone["previous_net_tone"] = prev
    tone["change_qoq"] = round(cur - prev, 3) if cur is not None and prev is not None else None
    store.save_quarterly_block(symbol, next_quarter(period), q)
    return True


def gemini_results(block: Dict) -> Optional[Dict]:
    """Gemini's own reading of the figures (kept apart from the XBRL figures that replace it)."""
    if "results_gemini" in block:
        return block["results_gemini"]
    r = block.get("results")
    return r if r and r.get("source") != "xbrl" else None


def apply_figures(symbol: str, period: Period, block: Dict, fin_dir: Optional[Path] = None) -> bool:
    """
    Set the block's results from XBRL when on file (Gemini's reading kept in results_gemini, and
    compared); otherwise Gemini's.  Returns True when the stored figures changed.
    """
    gem = gemini_results(block)
    new = financials.merge(financials.results_block(symbol, period, fin_dir), gem)
    new = financials.with_comparable(dict(new) if new else new, config.template_for(symbol))
    changed = new != block.get("results")
    block["results"], block["results_gemini"] = new, gem
    return changed


def _with_comparatives(periods: List[Period], n: int = 4) -> List[Period]:
    out = set(periods)
    if periods:
        p = min(periods)
        for _ in range(n):
            p = prev_quarter(p)
            out.add(p)
    return sorted(out)


def run_sentiment(companies: List[str], periods: List[Period], refresh: bool = False,
                  use_llm: bool = True, use_finbert: bool = True,
                  read_pages: Callable = ib.read_pages, reports_dir: Optional[Path] = None,
                  say: Callable = print, xbrl_dir: Optional[Path] = None,
                  fin_dir: Optional[Path] = None) -> SentimentResult:
    res = SentimentResult()
    built = financials.build_all(companies, _with_comparatives(periods), xbrl_dir, fin_dir)
    wanted = {p.key for p in periods}
    res.xbrl = {c: [k for k in ks if k in wanted] for c, ks in built.items()}
    n_x = sum(len(v) for v in res.xbrl.values())
    if n_x:
        say(f"  Key figures: XBRL on file for {n_x} company-quarter(s) in the window.")
    for c in companies:
        for k in built.get(c, []):
            for note in (financials.load(c, parse_key(k), fin_dir) or {}).get("notes") or []:
                res.notes.append(f"{c} {k}: XBRL {note}")
    index = document_index(companies, periods, reports_dir)
    todo: List[Tuple[str, Period, str]] = []
    for c in companies:
        for p in sorted(periods):
            docs = index.get((c, p), {})
            st = state((store.load_record(c, p) or {}).get("quarterly"), docs)
            if st == "none":
                res.no_documents.setdefault(c, []).append(p.key)
            elif st == "current" and not refresh:
                res.current.setdefault(c, []).append(p.key)
                rec = store.load_record(c, p)
                if apply_figures(c, p, rec["quarterly"], fin_dir):
                    store.save_quarterly_block(c, p, rec["quarterly"])
                    res.figures_updated.setdefault(c, []).append(p.key)
            else:
                todo.append((c, p, st))
    if not todo:
        say("  Sentiment: every quarter with documents is already analysed.")
        return res
    say(f"  Sentiment: {len(todo)} company-quarter(s) to analyse"
        + (" (FinBERT; the first one loads the model)" if use_finbert else " (word list)") + " ...")
    for c, p, st in todo:
        docs = index[(c, p)]
        try:
            block = sentiment.analyse(c, p, docs, read_pages, use_llm=use_llm, use_finbert=use_finbert,
                                      previous=sentiment.previous_block(c, p))
        except Exception as exc:  # noqa: BLE001
            res.notes.append(f"{c} {p.key}: sentiment failed ({exc})")
            say(f"  [!] {c:<11} {p.key} failed: {exc}")
            continue
        apply_figures(c, p, block, fin_dir)
        store.save_quarterly_block(c, p, block)
        res.analysed.setdefault(c, []).append(p.key)
        if (c, next_quarter(p)) not in {(t[0], t[1]) for t in todo}:
            _relink_next(c, p, block)
        if block.get("llm_errors"):
            res.notes.append(f"{c} {p.key}: Gemini failed ({'; '.join(block['llm_errors'])}); the next run retries")
        t = block["tone"]
        say(f"  [+] {c:<11} {p.key} tone {t['net_tone'] if t['net_tone'] is not None else 'n/a':>6} "
            f"({t['coverage']}; {_WHY.get(st, 'refreshed')}; "
            f"{len(file_names(docs))} file(s))")
    return res
