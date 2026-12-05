"""
FinBERT accuracy on Indian company English: a labelled sample and the score against it.

    sample = build_sample(companies, periods)        # ~200 sentences: half random, half known trouble spots
    write_csv(sample, path)                           # FinBERT's and Gemini's labels; `label` for review
    report = score(read_csv(path))                    # accuracy overall and per phrase family

The sample is company text, so it stays under data/ (not committed).  Gemini's label is only a first
pass: the reviewer corrects the `label` column, and `score` measures FinBERT against that column.
Labels are from the company's point of view: "Gross NPA came down" is positive.
"""
from __future__ import annotations

import csv
import random
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..common.fiscal import Period
from ..common.redact import redact_names

LABELS = ("positive", "negative", "neutral")
# Phrases FinBERT, trained on US financial news, may misread in Indian results commentary
FAMILIES = {
    "cost_or_risk_down": re.compile(
        r"\b(?:npas?|gnpa|nnpa|slippages?|credit costs?|cost of funds|provisions?|attrition|debt|leverage|"
        r"costs?|losses|delinquenc\w*|stress)\b[^.]{0,60}?\b(?:came down|lower|declin\w*|reduc\w*|fell|"
        r"down|moderat\w*|improv\w*|eased)\b", re.I),
    "muted": re.compile(r"\bmuted\b", re.I),
    "elevated": re.compile(r"\belevated\b", re.I),
    "softness": re.compile(r"\bsoft(?:ness|er)?\b", re.I),
    "headwinds": re.compile(r"\bheadwinds?\b", re.I),
    "moderated": re.compile(r"\bmoderat(?:ed|ion|ing)\b", re.I),
    "lower": re.compile(r"\blower\b", re.I),
}
FIELDS = ("id", "company", "period", "file", "part", "family", "sentence", "finbert", "finbert_raw", "rule",
          "finbert_score", "gemini", "label", "note")


def family_of(sentence: str) -> str:
    """The first trouble-phrase family the sentence matches, or 'random'."""
    for name, rx in FAMILIES.items():
        if rx.search(sentence):
            return name
    return "random"


def _pool(companies: List[str], periods: List[Period], read_pages: Callable,
          reports_dir: Optional[Path] = None) -> List[Dict]:
    """Every management sentence in the calls and press releases on file: [{company, period, file, part, sentence}]."""
    from ..ingestion.transcript_parser import parse_transcript, part_texts
    from .sentiment import sentences
    from .sentiment_step import document_index
    out = []
    for (c, p), docs in sorted(document_index(companies, periods, reports_dir).items()):
        for dt in ("earnings_call", "press_release"):
            for path in docs.get(dt, []):
                text = "\n".join(read_pages(path))
                parts = ({k: v for k, v in part_texts(parse_transcript(text)).items() if k != "qa_analyst"}
                         if dt == "earnings_call" else {"all": text})
                for part, ptext in parts.items():
                    for s in sentences(ptext):
                        if 40 <= len(s) <= 400:
                            out.append({"company": c, "period": p.key, "file": path.name, "part": part,
                                        "sentence": redact_names(s, use_spacy=False)})
    return out


def pick(pool: List[Dict], n: int = 200, seed: int = 7, exclude: Optional[set] = None) -> List[Dict]:
    """Half at random, half spread across the trouble-phrase families (no sentence twice, none in `exclude`)."""
    rng = random.Random(seed)
    if exclude:
        pool = [r for r in pool if r["sentence"] not in exclude]
    by_family: Dict[str, List[Dict]] = defaultdict(list)
    for row in pool:
        by_family[family_of(row["sentence"])].append(row)
    chosen, seen = [], set()

    def take(row, family):
        if row["sentence"] not in seen:
            seen.add(row["sentence"])
            chosen.append(dict(row, family=family))
            return True
        return False

    fams = [f for f in FAMILIES if by_family.get(f)]
    for f in fams:
        rng.shuffle(by_family[f])
    want, i = n // 2, 0
    while sum(1 for r in chosen if r["family"] != "random") < want and any(by_family[f] for f in fams):
        f = fams[i % len(fams)]
        if by_family[f]:
            take(by_family[f].pop(), f)
        i += 1
    rest = pool[:]
    rng.shuffle(rest)
    for row in rest:
        if len(chosen) >= n:
            break
        take(row, "random" if family_of(row["sentence"]) == "random" else family_of(row["sentence"]))
    for k, row in enumerate(chosen, 1):
        row["id"] = k
    return chosen


def finbert_labels(rows: List[Dict], use_rules: bool = True) -> None:
    """FinBERT's label per row (`finbert_raw`), and the label after the phrase rules (`finbert`, `rule`)."""
    from .sentiment import _finbert, override_for
    model = _finbert()
    if model is None:
        raise RuntimeError("FinBERT is not available")
    for row, r in zip(rows, model([r["sentence"] for r in rows], batch_size=16)):
        row["finbert_raw"], row["finbert_score"] = r["label"].lower(), round(float(r["score"]), 3)
        o = override_for(row["sentence"]) if use_rules else None
        row["finbert"], row["rule"] = (o[1], o[0]) if o else (row["finbert_raw"], "")


def route_low_confidence(rows: List[Dict]) -> int:
    """`finbert_llm`: the label after the rules with FinBERT's low-confidence sentences sent to Gemini, as the
    pipeline does (sentiment.classify with use_llm).  Needs `finbert_score` and the rules applied.
    Returns the number of sentences sent."""
    from .sentiment import LLM_ROUTE_BELOW, llm_labels
    todo = [r for r in rows if not r.get("rule") and r.get("finbert_score")
            and float(r["finbert_score"]) < LLM_ROUTE_BELOW]
    for r in rows:
        r["finbert_llm"] = r.get("finbert")
    for r, lab in zip(todo, llm_labels([r["sentence"] for r in todo])):
        if lab:
            r["finbert_llm"] = lab
    return len(todo)


def apply_rules(rows: List[Dict]) -> None:
    """Re-apply the current phrase rules to a reviewed sample (no FinBERT run needed)."""
    from .sentiment import override_for
    for row in rows:
        raw = row.get("finbert_raw") or row.get("finbert")
        row["finbert_raw"] = raw
        o = override_for(row["sentence"])
        row["finbert"], row["rule"] = (o[1], o[0]) if o else (raw, "")


from .sentiment import LABEL_PROMPT as _PROMPT  # noqa: E402  (the prompt the pipeline uses)


# A second, independently worded prompt for the reference set: no worked examples shared with the phrase
# rules, framed as an analyst's judgement of the business, with a short reason to help the reviewer.
_PROMPT_B = """You are an equity analyst. Each numbered sentence below comes from an Indian listed company's
earnings call or results press release. Decide what it tells a shareholder about the business:
positive - the business is doing better, or management expects it to;
negative - the business is doing worse, or management expects it to;
neutral  - neither: procedural or purely factual text, definitions, or an even mix of good and bad.
Judge what happened to the business, not how the words sound. Give a reason of at most eight words.
Reply with JSON only: [{{"id": <id>, "label": "positive|negative|neutral", "reason": "<at most 8 words>"}}, ...]

Sentences:
{items}"""


def gemini_labels(rows: List[Dict], batch: int = 50, prompt: str = _PROMPT, column: str = "gemini",
                  reason_column: Optional[str] = None) -> List[str]:
    """Gemini's label for every row into `column` (cached), using `prompt`. Returns error notes."""
    from ..common.llm import gemini, parse_json
    errors = []
    for i in range(0, len(rows), batch):
        part = rows[i:i + batch]
        items = "\n".join(f'{r["id"]}. {r["sentence"]}' for r in part)
        try:
            reply = parse_json(gemini(prompt.format(items=items), json_mode=True, cache=True,
                                      label=f"FinBERT check {column} {i // batch + 1}"), default=[])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"batch {i // batch + 1}: {exc}")
            continue
        got = {int(x["id"]): x for x in reply if isinstance(x, dict) and "id" in x}
        for r in part:
            x = got.get(int(r["id"])) or {}
            g = str(x.get("label", "")).lower()
            r[column] = g if g in LABELS else ""
            if reason_column:
                r[reason_column] = str(x.get("reason") or "")[:80]
    return errors


REFERENCE_FIELDS = ("id", "review", "company", "period", "file", "part", "family", "sentence", "label",
                    "gemini", "gemini_b", "gemini_b_reason", "finbert", "finbert_raw", "finbert_score", "rule", "note")


def build_reference(pool: List[Dict], n: int = 100, seed: int = 19, exclude: Optional[set] = None) -> List[Dict]:
    """The independent reference set (accuracy plan, step 1): fresh sentences labelled by FinBERT with the
    phrase rules, by Gemini with the usual prompt (`gemini`) and by Gemini with a second, differently worded
    prompt (`gemini_b`).  Where all three agree, `label` is filled in; where they don't, `review` is "yes"
    and `label` is left for a person to settle."""
    rows = pick(pool, n, seed=seed, exclude=exclude)
    finbert_labels(rows)
    errors = gemini_labels(rows) + gemini_labels(rows, prompt=_PROMPT_B, column="gemini_b",
                                                  reason_column="gemini_b_reason")
    for e in errors:
        print("  Gemini:", e)
    return mark_review(rows)


def mark_review(rows: List[Dict]) -> List[Dict]:
    """review=yes where the three labels differ (or one is missing); a label someone entered is kept."""
    for r in rows:
        agree = bool(r.get("gemini")) and r.get("gemini") == r.get("gemini_b") == r.get("finbert")
        if r.get("review") == "yes" and r.get("label"):
            continue                                    # already settled by the reviewer
        r["review"] = "" if agree else "yes"
        r["label"] = r["gemini"] if agree else ""
    rows.sort(key=lambda r: (r["review"] != "yes", int(r["id"])))
    return rows


def refill_reference(rows: List[Dict]) -> List[str]:
    """Fetch the Gemini labels a failed call left empty, then mark the review rows again."""
    errors = []
    for col, kw in (("gemini", {}), ("gemini_b", {"prompt": _PROMPT_B, "reason_column": "gemini_b_reason"})):
        todo = [r for r in rows if not r.get(col)]
        if todo:
            errors += gemini_labels(todo, column=col, **kw)
    mark_review(rows)
    return errors


def write_csv(rows: List[Dict], path: Path, fields=FIELDS, prefill: bool = True) -> None:
    """`prefill`: an empty `label` takes Gemini's (the first-pass samples); the reference set keeps it empty."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            label = r.get("label") or (r.get("gemini") if prefill else "") or ""
            w.writerow(dict(r, label=label, note=r.get("note", "")))


def read_csv(path: Path) -> List[Dict]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def score(rows: List[Dict], truth: str = "label", column: str = "finbert") -> Dict:
    """`column` (FinBERT after the phrase rules; `finbert_raw` for FinBERT alone) against the `truth` column:
    accuracy overall and per family, plus the confusion counts."""
    rows = [dict(r, finbert=r.get(column) or r.get("finbert")) for r in rows]
    rows = [r for r in rows if (r.get(truth) or "").strip().lower() in LABELS and r.get("finbert")]
    if not rows:
        return {"n": 0}

    def acc(rs):
        return round(sum(1 for r in rs if r["finbert"] == r[truth].strip().lower()) / len(rs) * 100, 1)

    fam = defaultdict(list)
    for r in rows:
        fam[r.get("family") or "random"].append(r)
    confusion = Counter((r[truth].strip().lower(), r["finbert"]) for r in rows)
    polar = [r for r in rows if r[truth].strip().lower() != "neutral"]
    return {"n": len(rows), "accuracy_pct": acc(rows),
            "polar_accuracy_pct": acc(polar) if polar else None,      # sentences the reviewer called + or −
            "by_family": {f: {"n": len(rs), "accuracy_pct": acc(rs)} for f, rs in sorted(fam.items())},
            "confusion": {f"{t}->{p}": n for (t, p), n in sorted(confusion.items())}}
