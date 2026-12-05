"""
Quarterly sentiment for one company-quarter, from its three source groups:

1. earnings-call transcript (scored per part: opening remarks, management's
   answers, analysts' questions);
2. results press release and investor presentation;
3. quarterly financial results (the text around the numbers).

Measures per document / part:

- **Tone (FinBERT, every sentence):** net tone = (pos − neg) / (pos + neg)
  using confidence-weighted counts, range −1 … +1; shares of positive,
  negative and neutral sentences; the most positive and negative sentences
  (names redacted) as evidence.
- **Uncertainty:** hedging words per 1,000 words, from a short list in the
  spirit of Loughran–McDonald adapted to Indian results commentary.

Per company-quarter:

- **Combined tone:** weighted mean of the group tones — transcript 0.5,
  press release + presentation 0.3, results text 0.2.  Weights of missing
  groups are shared among the others and coverage is marked "partial".
- **Topics (Gemini):** a −2 … +2 score, a one-line reason and a supporting
  quote for each topic of the sector's topic pack.
- **Key figures (Gemini):** revenue, PAT and PBT for this quarter, the same
  quarter last year and the previous quarter, read from the results filing,
  with YoY / QoQ growth computed here.

Without Gemini (no key, or FINSENT_USE_LLM=0) topics and key figures are
skipped and the report says so.  Without FinBERT a word-list tone is used
and labelled as such.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from .. import config
from ..common.fiscal import Period, prev_quarter
from ..common.llm import LLMUnavailable, gemini, parse_json
from ..common.redact import redact_names
from ..common.units import canonical_unit, parse_number, pct_growth, to_crore
from ..ingestion.transcript_parser import parse_transcript, part_texts

GROUP_OF = {"earnings_call": "call", "press_release": "release", "investor_presentation": "release",
            "quarterly_results": "results"}
# A results filing this long is full financial statements with notes, not the short results statement
FULL_STATEMENTS_PAGES = 30
MIN_RESULTS_CHARS = 500          # less text than this: no results filing, or a scan; figures come from the release
GROUP_WEIGHTS = {"call": 0.5, "release": 0.3, "results": 0.2}
GROUP_LABEL = {"call": "Earnings call", "release": "Press release and presentation", "results": "Results filing"}
PART_LABEL = {"remarks": "Opening remarks", "qa_management": "Management answers",
              "qa_analyst": "Analyst questions", "all": "Whole document"}

UNCERTAINTY_WORDS = (
    "uncertain", "uncertainty", "uncertainties", "challenging", "challenge", "challenges", "headwind",
    "headwinds", "cautious", "caution", "volatile", "volatility", "subdued", "muted", "soft", "softness",
    "slowdown", "pressure", "pressures", "weak", "weakness", "moderate", "moderation", "risk", "risks",
    "may", "might", "could", "possibly", "unclear", "unpredictable", "depends", "depending", "tentative",
    "monitor", "monitoring", "wait-and-see", "deferral", "deferred", "delay", "delays", "delayed",
)
_UNC_RE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in UNCERTAINTY_WORDS) + r")\b", re.I)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]+")

# Fallback word lists when FinBERT is unavailable
_POS_WORDS = re.compile(r"\b(?:growth|grew|strong|robust|improv\w*|record|higher|increase[sd]?|expan\w+|"
                        r"healthy|gain\w*|momentum|resilient|outperform\w*|beat|upgrade\w*)\b", re.I)
_NEG_WORDS = re.compile(r"\b(?:declin\w+|decrease[sd]?|lower|weak\w*|loss\w*|fell|drop\w*|impair\w*|"
                        r"pressure\w*|slowdown|headwind\w*|subdued|stress\w*|downgrade\w*|contract\w*)\b", re.I)

TOPIC_PACKS = {
    "_base": ["demand", "pricing", "margins", "costs", "guidance", "capex"],
    "banks": ["credit growth", "deposits", "net interest margin", "asset quality", "credit costs", "capital"],
    "diversified_financials": ["AUM growth", "disbursements", "net interest margin", "asset quality",
                               "credit costs", "liquidity"],
    "insurance": ["premium growth", "VNB margin", "persistency", "product mix", "distribution", "solvency"],
    "it_services": ["deal wins", "discretionary spend", "client verticals", "margins", "attrition", "guidance"],
    "pharma": ["US generics", "India business", "pricing", "R&D pipeline", "margins", "regulatory"],
    "fmcg": ["volume growth", "rural demand", "urban demand", "input costs", "pricing", "margins"],
    "automobiles": ["volumes", "demand", "pricing", "input costs", "EV transition", "margins"],
    "metals_mining": ["realisations", "volumes", "input costs", "margins", "capex", "leverage"],
    "energy": ["realisations", "volumes", "margins", "capex", "new energy", "regulation"],
    "telecom": ["ARPU", "subscriber growth", "tariffs", "capex", "leverage", "enterprise"],
    "capital_goods": ["order inflow", "order book", "execution", "margins", "working capital", "government capex"],
    "cement_materials": ["volumes", "realisations", "fuel and power costs", "margins", "capacity additions",
                         "demand"],
    "power_utilities": ["capacity additions", "plant load factor", "regulated returns", "fuel supply",
                        "renewables", "capex"],
    "consumer_discretionary": ["demand", "store expansion", "same-store growth", "pricing", "margins",
                               "competition"],
    "hospitals": ["occupancy", "ARPOB", "bed additions", "payer mix", "margins", "capex"],
    "transport_logistics": ["volumes", "yields", "capacity", "fuel costs", "margins", "capex"],
}


# ── Scoring ───────────────────────────────────────────────────────────────────

# Transcript page furniture that the PDF text runs into the middle of sentences:
# "Page 8 of 22 Bajaj Finance Limited July 30, 2026"
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_FOOTER_RE = re.compile(r"\bPage \d+ of \d+\b(?:\s+(?:[A-Z][\w&.'-]*\s+){1,6}(?:Limited|Ltd\.?)\s+"
                        rf"(?:{_MONTH}\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,2}}\s+{_MONTH}\s+\d{{4}}))?\s*")


def sentences(text: str, min_len: int = 30) -> List[str]:
    text = re.sub(r"\s+", " ", _FOOTER_RE.sub(" ", re.sub(r"\s+", " ", text or "")))
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(₹•])", text) if len(s.strip()) >= min_len]


def uncertainty_per_1k(text: str) -> Optional[float]:
    words = len(_WORD_RE.findall(text or ""))
    return round(len(_UNC_RE.findall(text)) / words * 1000, 2) if words >= 50 else None


_finbert_failed = False


def _finbert():
    global _finbert_failed
    if _finbert_failed:
        return None
    try:
        from ..extraction.nlp_extractor import _get_finbert
        return _get_finbert()
    except Exception as exc:  # noqa: BLE001
        print(f"  [FinBERT] unavailable ({exc}); using the word-list tone instead", flush=True)
        _finbert_failed = True
        return None


# Phrase rules applied before FinBERT (config/sentiment_overrides.csv): phrases in Indian results commentary
# that FinBERT, trained on US news, gets the wrong way round ("cost of funds came down" read as negative).
# Measured with scripts/dev/finbert_check.py; see docs/QUARTERLY_DESIGN.md, Phase 4.
OVERRIDES_CSV = config.CONFIG_DIR / "sentiment_overrides.csv"
OVERRIDE_SCORE = 0.9
_overrides: Optional[List] = None


def overrides() -> List:
    """[(name, label, pattern, unless pattern)] from config/sentiment_overrides.csv (empty when absent)."""
    global _overrides
    if _overrides is None:
        import csv
        _overrides = []
        if OVERRIDES_CSV.exists():
            with open(OVERRIDES_CSV, newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    unless = re.compile(row["unless"], re.I) if row.get("unless") else None
                    _overrides.append((row["name"], row["label"], re.compile(row["pattern"], re.I), unless))
    return _overrides


# Text that carries no view of the business: questions, call admin, page furniture and legal boilerplate.
# Labelled neutral without FinBERT, which reads "Thank you" as positive and disclaimers as negative.
_NON_OPINION = re.compile(
    r"(?<!right)(?<!\bno)\?\s*$"                                   # a question (not a tag like "..., right?")
    r"|^\s*(?:thank\s+you|thanks|good\s+(?:morning|afternoon|evening)|ladies\s+and\s+gentlemen|welcome\s+to|"
    r"hello|hi\b|okay|ok\b|sure\b|yes\b|yeah\b|right\b|got\s+it|understood|fair\s+enough|moving\s+on)"
    r"(?:[\s,.!-]+(?:everyone|all|sir|ma'am|madam|so\s+much|very\s+much|for\s+the\s+question|for\s+that)\b)*[\s,.!-]*$"
    r"|\b(?:next\s+question\s+is\s+from|the\s+line\s+is\s+(?:now\s+)?(?:open|unmuted)|please\s+go\s+ahead|"
    r"(?:hand|handing)\s+(?:the\s+)?(?:conference|call|floor|it)\s+(?:back\s+|over\s+)?(?:to|over)|over\s+to\s+you|"
    r"this\s+conference\s+(?:call\s+)?is\s+being\s+recorded|all\s+participants?\s+(?:lines?\s+)?will\s+be\s+in|"
    r"press\s+(?:star|\*)|touch-?tone|we\s+will\s+now\s+(?:begin|take|move\s+to)\s+the\s+question|"
    r"question[- ]and[- ]answer\s+session|thank\s+you\s+(?:all\s+)?for\s+joining|"
    r"for\s+joining\s+us\s+(?:today|on\s+(?:the|this)\s+call)|"
    r"^\s*good\s+(?:morning|afternoon|evening)\b[^.]{0,60}\b(?:joined|joining|call)\b)"
    r"|\bwww\.\S+|\b(?:registered\s+office|CIN\s*:|e-?mail\s*:|tel\s*:|fax\s*:)"
    r"|\b(?:forward[- ]looking\s+statements?|safe\s+harbou?r|actual\s+results\s+(?:may|could|might)\s+differ|"
    r"(?:does|do)\s+not\s+undertake\s+(?:any\s+)?(?:obligation|to\s+update)|not\s+an\s+offer|"
    r"should\s+not\s+be\s+(?:relied|construed)|for\s+information\s+purposes\s+only)",
    re.I)


# Direction pairs (config/direction_terms.csv): a measure plus the way it moved decides the label.
# Good-when-up measures (revenue, margins, deposits) going up, or bad-when-up ones (costs, NPA, debt)
# going down, are positive; the reverse is negative.  "Improved" / "deteriorated" are good / bad whatever
# the measure.  A sentence whose pairs disagree, or with a contrast, hedge or negation, is left to FinBERT.
DIRECTION_CSV = config.CONFIG_DIR / "direction_terms.csv"
_DIRECTION_UNLESS = re.compile(r"\b(?:despite|offset|offsetting|but|however|while|although|though|whereas|"
                               r"could|may|might|if|unless|not|no|never|nor|without|neither|instead|than)\b|n't\b",
                               re.I)
# Between a move word and the measure it describes: connecting words, figures, and at most two other words
# ("higher ECL provisioning", "increase of 20 bps in cost of funds")
_GAP_WORD = (r"in|of|on|the|our|its|their|overall|both|total|net|gross|sharp|sharply|significant|significantly|"
             r"steady|further|[\d.,]+\s*(?:%|per\s*cent|bps|basis\s+points)?")
_PRE_GAP = re.compile(rf"^(?:\s+(?:{_GAP_WORD}))*(?:\s+(?!(?:and|or|but|to|from)\b)[A-Za-z][\w&'-]*)?(?:\s+(?:{_GAP_WORD}))*"
                      rf"(?:\s+(?!(?:and|or|but|to|from)\b)[A-Za-z][\w&'-]*)?(?:\s+(?:{_GAP_WORD}))*\s+$", re.I)
_LEAD_CONTRAST = re.compile(r"^\s*(?:but|however|and|so|also)\b,?\s*", re.I)
_CLAUSE_BREAK = re.compile(r"[;:()]|\s[–—-]\s")
POST_WINDOW = 60
_direction: Optional[Dict] = None


def _split_top(terms: str) -> List[str]:
    """Split a regex alternation at its top-level bars only ('order (?:inflows?|intake)|orders')."""
    parts, depth, cur = [], 0, ""
    for ch in terms:
        depth += (ch == "(") - (ch == ")")
        if ch == "|" and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return [p.strip() for p in parts + [cur] if p.strip()]


def _alternation(terms: str) -> str:
    """Longest alternative first, so 'cost of funds' wins over 'costs?'."""
    return "|".join(sorted(_split_top(terms), key=len, reverse=True))


def direction_terms() -> Dict:
    """{'measure': regex with groups good/bad, 'move': regex with groups up/down/better/worse} (empty if absent)."""
    global _direction
    if _direction is None:
        import csv
        kinds = {}
        if DIRECTION_CSV.exists():
            with open(DIRECTION_CSV, newline="", encoding="utf-8") as fh:
                kinds = {row["kind"]: _alternation(row["terms"]) for row in csv.DictReader(fh)}
        _direction = {}
        if {"good_up", "bad_up", "up", "down"} <= set(kinds):
            # Each alternative sorted longest-first; good and bad merged so the longer term wins at a position
            alts = sorted([(t, "good") for t in _split_top(kinds["good_up"])] +
                          [(t, "bad") for t in _split_top(kinds["bad_up"])], key=lambda x: -len(x[0]))
            _direction["measure_alts"] = [(re.compile(rf"\b(?:{t})\b", re.I), cls) for t, cls in alts]
            _direction["measure"] = re.compile(r"\b(?:" + "|".join(t for t, _ in alts) + r")\b", re.I)
            _direction["move"] = re.compile(r"\b(?:" + "|".join(
                f"(?P<{k}>{kinds[k]})" for k in ("better", "worse", "up", "down") if k in kinds) + r")\b", re.I)
    return _direction


def _measure_class(text: str) -> str:
    for rx, cls in direction_terms()["measure_alts"]:
        if rx.fullmatch(text):
            return cls
    return "good"


def direction_pair(sentence: str) -> Optional[str]:
    """'positive' / 'negative' when the sentence's measure-direction pairs all agree, else None."""
    d = direction_terms()
    # A sentence-opening "But" / "However" contrasts with the previous sentence, not within this one
    if not d or _DIRECTION_UNLESS.search(_LEAD_CONTRAST.sub("", sentence)):
        return None
    measures = [(m.start(), m.end(), _measure_class(m.group(0))) for m in d["measure"].finditer(sentence)]
    if not measures:
        return None
    taken = [(s, e) for s, e, _ in measures]
    moves = [(m.start(), m.end(), m.lastgroup) for m in d["move"].finditer(sentence)
             if not any(s < m.end() and m.start() < e for s, e in taken)]
    pre: Dict[int, str] = {}
    post: Dict[int, str] = {}
    for ms, me, kind in moves:
        nxt = next((i for i, (s, _, _) in enumerate(measures) if s >= me), None)
        if nxt is not None and _PRE_GAP.match(sentence[me:measures[nxt][0]]):
            pre[nxt] = kind                                    # "lower provisions", "increase in revenue"
            continue
        prv = max((i for i, (_, e, _) in enumerate(measures) if e <= ms), default=None)
        if prv is not None and ms - measures[prv][1] <= POST_WINDOW and \
                not _CLAUSE_BREAK.search(sentence[measures[prv][1]:ms]):
            post[prv] = kind                                   # the last move after a measure wins
    labels = set()
    for i, (_, _, cls) in enumerate(measures):
        kind = post.get(i) or pre.get(i)
        if kind is None:
            continue
        if kind in ("better", "worse"):
            labels.add("positive" if kind == "better" else "negative")
        else:
            labels.add("positive" if (kind == "up") == (cls == "good") else "negative")
    return labels.pop() if len(labels) == 1 else None


def non_opinion(sentence: str) -> bool:
    """True for questions, call admin ("next question is from"), page furniture and disclaimers."""
    return bool(_NON_OPINION.search(sentence))


def override_for(sentence: str) -> Optional[Tuple[str, str]]:
    """(rule name, label) for a sentence decided without FinBERT, or None:
    1. non-opinion text (questions, call admin, disclaimers) is neutral;
    2. the first phrase rule in config/sentiment_overrides.csv that matches;
    3. a measure paired with the direction it moved (`direction_pair`: "Gross NPA came down" is positive).
    A rule's `unless` pattern (contrast or hedging words: "despite", "offset", "but", "could") leaves a
    mixed or hypothetical sentence to FinBERT."""
    if non_opinion(sentence):
        return "non_opinion", "neutral"
    for name, label, rx, unless in overrides():
        if rx.search(sentence) and not (unless and unless.search(sentence)):
            return name, label
    label = direction_pair(sentence)
    return ("direction_pair", label) if label else None


# FinBERT is right only about a third of the time below this confidence on our text (docs/QUARTERLY_DESIGN.md,
# "Plan: FinBERT accuracy above 75%"), so those sentences go to Gemini in batched, cached calls.
LLM_ROUTE_BELOW = 0.70
LLM_SCORE = 0.8                       # weight of a Gemini label in the net tone
LLM_BATCH = 60
LABELS = ("positive", "negative", "neutral")
LABEL_PROMPT = """Label each sentence from an Indian listed company's quarterly results commentary as positive,
negative or neutral FOR THE COMPANY'S BUSINESS (its shareholders' point of view). Examples:
"Gross NPA came down to 1.2%" -> positive; "cost of funds declined 9 basis points" -> positive;
"demand remained muted" -> negative; "provisions were elevated" -> negative; "we will hold the call at 4 pm" -> neutral.
Reply with JSON only: [{{"id": <id>, "label": "positive|negative|neutral"}}, ...]

Sentences:
{items}"""


def llm_labels(sents: List[str], batch: int = LLM_BATCH) -> List[Optional[str]]:
    """Gemini's label per sentence (None where Gemini is off or failed), in batched, cached calls."""
    out: List[Optional[str]] = [None] * len(sents)
    for i in range(0, len(sents), batch):
        part = sents[i:i + batch]
        items = "\n".join(f"{k}. {s[:600]}" for k, s in enumerate(part, 1))
        try:
            reply = parse_json(gemini(LABEL_PROMPT.format(items=items), json_mode=True, cache=True,
                                      label="low-confidence sentences"), default=[])
        except LLMUnavailable:
            break
        except Exception as exc:  # noqa: BLE001
            print(f"  [Gemini] sentence labels failed ({str(exc)[:80]}); FinBERT's labels kept", flush=True)
            continue
        for x in reply if isinstance(reply, list) else []:
            try:
                k, lab = int(x["id"]) - 1, str(x.get("label", "")).lower()
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= k < len(part) and lab in LABELS:
                out[i + k] = lab
    return out


def classify(sents: List[str], model, use_llm: bool = False) -> List[Tuple[str, float, Optional[str]]]:
    """[(label, confidence, rule or None)] per sentence: a phrase rule when one matches, else FinBERT.
    With `use_llm`, sentences FinBERT scores below LLM_ROUTE_BELOW go to Gemini (rule "gemini")."""
    out: List[Tuple[str, float, Optional[str]]] = [None] * len(sents)  # type: ignore[list-item]
    todo = []
    for i, s in enumerate(sents):
        o = override_for(s)
        if o:
            out[i] = (o[1], OVERRIDE_SCORE, o[0])
        else:
            todo.append(i)
    if todo:
        for i, r in zip(todo, model([sents[i][:1500] for i in todo], batch_size=16)):
            out[i] = (r["label"].lower(), float(r["score"]), None)
    unsure = [i for i in todo if out[i][1] < LLM_ROUTE_BELOW]
    if use_llm and unsure:
        for i, lab in zip(unsure, llm_labels([sents[i] for i in unsure])):
            if lab:
                out[i] = (lab, LLM_SCORE, "gemini")
    return out


def score_text(text: str, use_finbert: bool = True, max_sentences: int = 2500, use_llm: bool = False) -> Dict:
    """Tone and uncertainty for one block of text.  `use_llm`: FinBERT's low-confidence sentences go to Gemini."""
    sents = sentences(text)[:max_sentences]
    out = {"n_sentences": len(sents), "uncertainty_per_1k": uncertainty_per_1k(text),
           "net_tone": None, "pos": None, "neg": None, "neu": None, "top_positive": [], "top_negative": [],
           "method": None}
    if not sents:
        return out
    model = _finbert() if use_finbert else None
    scored = []
    if model is not None:
        labels = classify(sents, model, use_llm=use_llm)
        for s, (lab, sc, _) in zip(sents, labels):
            scored.append((s, lab, sc))
        n_llm = sum(1 for _, _, rule in labels if rule == "gemini")
        out["n_phrase_rules"] = sum(1 for _, _, rule in labels if rule and rule != "gemini")
        out["n_llm_labelled"] = n_llm
        out["method"] = (("FinBERT + phrase rules" if overrides() or direction_terms() else "FinBERT")
                         + (" + Gemini for low-confidence sentences" if n_llm else ""))
    else:
        for s in sents:
            p, n = len(_POS_WORDS.findall(s)), len(_NEG_WORDS.findall(s))
            label = "positive" if p > n else "negative" if n > p else "neutral"
            scored.append((s, label, 1.0 if label != "neutral" else 0.5))
        out["method"] = "word list"
    w = {"positive": 0.0, "negative": 0.0, "neutral": 0.0}
    cnt = {"positive": 0, "negative": 0, "neutral": 0}
    for _, lab, sc in scored:
        w[lab] = w.get(lab, 0) + sc
        cnt[lab] = cnt.get(lab, 0) + 1
    n = len(scored)
    out.update(pos=round(cnt["positive"] / n, 3), neg=round(cnt["negative"] / n, 3),
               neu=round(cnt["neutral"] / n, 3))
    polar = w["positive"] + w["negative"]
    out["net_tone"] = round((w["positive"] - w["negative"]) / polar, 3) if polar else 0.0
    top = lambda lab: [redact_names(s, use_spacy=False)[:400]  # noqa: E731
                       for s, l, _ in sorted((x for x in scored if x[1] == lab), key=lambda x: -x[2])[:3]]
    out["top_positive"], out["top_negative"] = top("positive"), top("negative")
    return out


def _weighted(scores: List[Dict]) -> Optional[float]:
    """Sentence-weighted mean net tone of several scored blocks."""
    pairs = [(s["net_tone"], s["n_sentences"]) for s in scores if s.get("net_tone") is not None and s["n_sentences"]]
    total = sum(n for _, n in pairs)
    return round(sum(t * n for t, n in pairs) / total, 3) if total else None


# ── Gemini: topics and key figures ────────────────────────────────────────────

_TOPIC_PROMPT = """You are an equity analyst reading the quarterly disclosures of {company} ({symbol}), an Indian listed company,
for {label}.  Using ONLY the text below, score management's stance on each topic from -2 (clearly negative)
to +2 (clearly positive); 0 if neutral or mixed; null if the text says nothing about it.

Topics: {topics}

Return JSON only:
{{"summary": "<3-4 sentences on the overall tone of the quarter, factual, no advice>",
  "topics": [{{"topic": "<topic>", "score": <-2..2 or null>, "reason": "<one line>",
              "quote": "<a short exact quote from the text supporting it>", "source": "<call|release|results>"}}]}}

Refer to people by role (CEO, CFO, analyst), never by name.

TEXT:
{text}
"""

_FIGURES_PROMPT = """Read this quarterly financial results filing of {company} ({symbol}) for {label}.
Report the CONSOLIDATED figures (standalone only if no consolidated results are given) for:
this quarter ({label}), the same quarter last year, and the previous quarter.

Fields: revenue (revenue from operations; for banks: total income, for insurers: net premium income),
excise_duty (the "Excise duty" expense line, if the filing has one, else null),
profit_before_tax, net_income (profit after tax attributable to owners if shown, else PAT){bank_fields}.

Give amounts EXACTLY as printed in the table you read: do not convert units, and keep any decimal point
(462.8 stays 462.8).  Put the table's unit, as printed, in unit_in_filing (e.g. "₹ in lakh", "₹ crore", "₹ bn").
Use null when a value is not in the text.{bank_note}

Also, from the PRESS RELEASE text (if given), the company's own headline revenue growth for the quarter vs the
same quarter last year, exactly as the company states it (it may be on a comparable or net-of-excise basis).

Return JSON only:
{{"basis": "consolidated|standalone", "unit_in_filing": "<the table's unit as printed, e.g. ₹ in lakh>",
  "this_quarter": {{"revenue": .., "excise_duty": .., "profit_before_tax": .., "net_income": ..{bank_keys}}},
  "same_quarter_last_year": {{...same keys...}},
  "previous_quarter": {{...same keys...}},
  "quote": "<the header line of the results table used, exactly as printed>",
  "company_stated": {{"revenue_growth_yoy_pct": <number or null>, "quote": "<exact sentence from the press release>"}}}}

RESULTS FILING:
{text}

PRESS RELEASE:
{release}
"""


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n // 2] + "\n[...]\n" + text[-n // 2:]


def _clip_call(text: str, n: int) -> str:
    """Keep opening remarks, a middle Q&A slice, and closing remarks for long transcripts."""
    if len(text) <= n:
        return text
    chunk = max(1, (n - 20) // 3)
    mid_start = max(0, (len(text) - chunk) // 2)
    return text[:chunk] + "\n[...]\n" + text[mid_start:mid_start + chunk] + "\n[...]\n" + text[-chunk:]


def topics_for(symbol: str) -> List[str]:
    c = config.get_company(symbol)
    return TOPIC_PACKS.get(c.peer_group if c else "", TOPIC_PACKS["_base"])


def llm_topics(symbol: str, period: Period, texts: Dict[str, str], use_llm: bool = True,
               errors: Optional[List[str]] = None) -> Optional[Dict]:
    if not use_llm or not any(texts.values()):
        return None
    c = config.get_company(symbol)
    body = "\n\n".join(
        f"=== {GROUP_LABEL[g].upper()} ===\n"
        + (_clip_call(t, 60000) if g == "call" else _clip(t, 25000))
        for g, t in texts.items() if t
    )
    try:
        data = parse_json(gemini(_TOPIC_PROMPT.format(company=c.name if c else symbol, symbol=symbol,
                                                      label=period.label, topics=", ".join(topics_for(symbol)),
                                                      text=body),
                                 json_mode=True, cache=True, max_tokens=3000, label=f"{symbol} {period.key} topics"),
                          default=None)
    except LLMUnavailable:
        return None
    except Exception as exc:  # noqa: BLE001
        print(f"  [Gemini] topic scoring failed: {exc}", flush=True)
        if errors is not None:
            errors.append(f"topics: {str(exc)[:120]}")
        return None
    if isinstance(data, list):
        data = {"topics": data}
    if not isinstance(data, dict):
        return None
    topics = []
    for t in data.get("topics") or []:
        if not isinstance(t, dict) or not t.get("topic"):
            continue
        s = t.get("score")
        s = max(-2, min(2, int(round(float(s))))) if isinstance(s, (int, float)) else None
        topics.append({"topic": str(t["topic"]), "score": s, "reason": redact_names(str(t.get("reason") or ""), use_spacy=False),
                       "quote": redact_names(str(t.get("quote") or ""), use_spacy=False)[:300], "source": t.get("source")})
    # Rule-based redaction only: spaCy tags sector acronyms (BFSI, FMCG) as people
    return {"summary": redact_names(str(data.get("summary") or ""), use_spacy=False), "topics": topics}


def _growth(a, b) -> Optional[float]:
    return pct_growth(a, b)


_CONSOL_RE = re.compile(r"consolidated\s+(?:un)?audited\s+financial\s+results|"
                        r"(?:un)?audited\s+consolidated\s+financial\s+results|statement\s+of\s+consolidated|"
                        r"consolidated\s+interim\s+(?:balance\s+sheet|statement)", re.I)


def _consolidated_first(text: str) -> str:
    """Put the consolidated statement first, so it survives clipping of long filings (standalone usually leads)."""
    m = _CONSOL_RE.search(text)
    if not m or m.start() == 0:
        return text
    return text[m.start():] + "\n\n[STANDALONE AND OTHER PAGES]\n" + text[:m.start()]


def _sub(a, b):
    try:
        return round(float(a) - float(b), 2) if a is not None and b is not None else None
    except (TypeError, ValueError):
        return None


def _rupee(unit):
    """Some filings print the rupee sign in a font that extracts as a backtick ("` crore")."""
    return unit.replace("`", "₹").strip() if isinstance(unit, str) else unit


MONEY_FIELDS = ("revenue", "excise_duty", "profit_before_tax", "net_income", "interest_earned", "interest_expended")
_UNIT_WORD_RE = re.compile(r"(crores?|crs?|lakhs?|lacs?|millions?|mn|billions?|bn|thousands?|'000)", re.I)


def unit_of(printed: Optional[str]) -> Optional[str]:
    """'₹ in lakh' -> 'lakhs'; '(₹ crore)' -> 'crores'; None when no unit word is found (taken as crore)."""
    m = _UNIT_WORD_RE.search(printed or "")
    return canonical_unit(m.group(1)) if m else None


def _num(v) -> Optional[float]:
    if isinstance(v, (int, float)):
        return float(v)
    return parse_number(v) if isinstance(v, str) else None


def _scale_check(results: Dict, previous_results: Optional[Dict]) -> Optional[str]:
    """A warning when revenue or profit is far (over 3x either way) from the previous quarter's: a unit slip."""
    for key, name in (("revenue", "Revenue"), ("net_income", "Profit after tax")):
        try:
            cur = float(results["this_quarter"][key])
            prev = float(((previous_results or {}).get("this_quarter") or {})[key])
        except (KeyError, TypeError, ValueError):
            continue
        if key == "revenue" and cur > 0 and prev > 0 and not (1 / 3 < cur / prev < 3) or                 key == "net_income" and abs(cur) > 0 and abs(prev) > 0 and not (1 / 10 < abs(cur / prev) < 10):
            return (f"{name} of ₹{cur:,.0f} crore is far from the previous quarter's ₹{prev:,.0f} crore; "
                    "the unit may have been misread. Check against the filing.")
    return None


def llm_figures(symbol: str, period: Period, results_text: str, use_llm: bool = True,
                release_text: str = "", errors: Optional[List[str]] = None) -> Optional[Dict]:
    # No results filing, or a scan with no text layer: the press release usually carries the results table
    from_release = len(results_text.strip()) < MIN_RESULTS_CHARS
    if from_release:
        results_text, release_text = release_text, ""
    if not use_llm or not results_text.strip():
        return None
    c = config.get_company(symbol)
    bank = c is not None and c.template == "bank"
    try:
        data = parse_json(gemini(_FIGURES_PROMPT.format(
            company=c.name if c else symbol, symbol=symbol, label=period.label,
            text=_clip(_consolidated_first(results_text), 150000), release=_clip(release_text, 30000) or "(none)",
            bank_fields=", interest_earned, interest_expended, gross_npa_pct, net_npa_pct" if bank else "",
            bank_note=("\nFor gross_npa_pct and net_npa_pct use the bank's ratios as disclosed, usually in the "
                       "standalone results or its notes, even when the other figures are consolidated.") if bank else "",
            bank_keys=(', "interest_earned": .., "interest_expended": .., "gross_npa_pct": .., "net_npa_pct": ..'
                       if bank else "")),
            json_mode=True, cache=True, max_tokens=1800, label=f"{symbol} {period.key} results figures"),
            default=None)
    except LLMUnavailable:
        return None
    except Exception as exc:  # noqa: BLE001
        print(f"  [Gemini] results figures failed: {exc}", flush=True)
        if errors is not None:
            errors.append(f"figures: {str(exc)[:120]}")
        return None
    if not isinstance(data, dict) or not isinstance(data.get("this_quarter"), dict):
        return None
    cols = [dict(data.get(k) or {}) for k in ("this_quarter", "same_quarter_last_year", "previous_quarter")]
    unit = unit_of(data.get("unit_in_filing"))
    for col in cols:
        for k in MONEY_FIELDS:
            col[k] = _num(col.get(k))
            if col[k] is not None and unit:
                col[k] = round(to_crore(col[k], unit), 2)
        if bank:   # banks do not print NII; it is interest earned less interest expended
            col["net_interest_income"] = _sub(col.get("interest_earned"), col.get("interest_expended"))
        if col.get("excise_duty"):
            col["revenue_net_of_excise"] = _sub(col.get("revenue"), col.get("excise_duty"))
    cur, ly, pq = cols
    out = {"basis": data.get("basis"), "unit_in_filing": _rupee(data.get("unit_in_filing")), "quote": data.get("quote"),
           "this_quarter": cur, "same_quarter_last_year": ly, "previous_quarter": pq, "source": "gemini",
           "read_from": "press release and presentation" if from_release else "results filing",
           "company_stated": data.get("company_stated") if isinstance(data.get("company_stated"), dict) else None}
    for k in ("revenue", "revenue_net_of_excise", "profit_before_tax", "net_income", "net_interest_income"):
        out[f"{k}_yoy_pct"] = _growth(cur.get(k), ly.get(k))
        out[f"{k}_qoq_pct"] = _growth(cur.get(k), pq.get(k))
    # Excise duty counted in revenue changed materially (e.g. the Feb 2026 cigarette levy): growth is not like-for-like
    e_now, e_ly = cur.get("excise_duty"), ly.get("excise_duty")
    out["excise_change_note"] = bool(e_now and cur.get("revenue") and (not e_ly or float(e_now) > 1.5 * float(e_ly))
                                     and float(e_now) > 0.1 * float(cur["revenue"]))
    return out


# ── Company-quarter analysis ──────────────────────────────────────────────────

def analyse(symbol: str, period: Period, documents: Dict[str, List], read_pages, use_llm: bool = True,
            use_finbert: bool = True, previous: Optional[Dict] = None) -> Dict:
    """
    documents: {doc_type: [paths]}; read_pages(path) -> [page text].
    previous: the `quarterly` block of the previous quarter, if on file (for change vs last quarter).
    Returns the `quarterly` block stored in the company-quarter record.
    """
    docs, group_texts, group_scores = [], {"call": "", "release": "", "results": ""}, {}
    transcript_info, results_seen = None, False
    for dt in ("earnings_call", "press_release", "investor_presentation", "quarterly_results"):
        for path in documents.get(dt, []):
            pages = read_pages(path)
            text = "\n".join(pages)
            g = GROUP_OF[dt]
            group_texts[g] += ("\n\n" if group_texts[g] else "") + text
            entry = {"doc_type": dt, "file": path.name, "pages": len(pages), "chars": len(text), "parts": {}}
            if dt == "earnings_call":
                parsed = parse_transcript(text)
                transcript_info = {k: parsed[k] for k in ("structured", "qa_found", "analysts", "management_speakers")}
                for part, ptext in part_texts(parsed).items():
                    # Analysts' questions are shown but not in the tone, so they are not sent to Gemini
                    entry["parts"][part] = score_text(ptext, use_finbert, use_llm=use_llm and part != "qa_analyst")
                scored_for_group = [s for p, s in entry["parts"].items() if p != "qa_analyst"] or \
                    list(entry["parts"].values())
                entry["parts"]["all"] = entry["parts"].get("all") or {
                    "n_sentences": sum(s["n_sentences"] for s in entry["parts"].values()),
                    "net_tone": _weighted(list(entry["parts"].values())),
                    "uncertainty_per_1k": uncertainty_per_1k(text)}
                group_scores.setdefault(g, []).extend(scored_for_group)
            else:
                full = dt == "quarterly_results" and len(pages) >= FULL_STATEMENTS_PAGES
                entry["parts"]["all"] = score_text(text, use_finbert, use_llm=use_llm and not full)
                if full:
                    # Full (interim) financial statements: the text is accounting notes (credit-loss
                    # allowances, tax disputes, hedge losses) that FinBERT reads as negative whatever the
                    # quarter was like. Shown, but kept out of the combined tone.
                    entry["in_combined"] = False
                    entry["excluded_reason"] = (f"{len(pages)}-page financial statements: the text is accounting "
                                                "notes, so its tone is not comparable")
                    results_seen = True
                else:
                    group_scores.setdefault(g, []).append(entry["parts"]["all"])
            docs.append(entry)

    groups = {g: _weighted(s) for g, s in group_scores.items()}
    if results_seen and "results" not in groups:
        groups["results"] = None
    present = {g: t for g, t in groups.items() if t is not None}
    supplied = {GROUP_OF[d["doc_type"]] for d in docs}
    wsum = sum(GROUP_WEIGHTS[g] for g in present)
    combined = round(sum(GROUP_WEIGHTS[g] * t for g, t in present.items()) / wsum, 3) if wsum else None
    prev_tone = ((previous or {}).get("tone") or {}).get("net_tone")
    call = next((d for d in docs if d["doc_type"] == "earnings_call"), None)
    cp = call["parts"] if call else {}
    gap = lambda a, b: round(a - b, 3) if a is not None and b is not None else None  # noqa: E731
    tone = {
        "net_tone": combined,
        "coverage": "full" if len(supplied) == 3 else "partial",
        "groups": groups,
        "weights_used": {g: round(GROUP_WEIGHTS[g] / wsum, 2) for g in present} if wsum else {},
        "change_qoq": gap(combined, prev_tone),
        "previous_net_tone": prev_tone,
        # A brighter press release than the call, or answers cooler than the prepared remarks, are signals
        "release_minus_call": gap(groups.get("release"), groups.get("call")),
        "answers_minus_remarks": gap((cp.get("qa_management") or {}).get("net_tone"),
                                     (cp.get("remarks") or {}).get("net_tone")),
        "uncertainty_per_1k": uncertainty_per_1k("\n".join(group_texts.values())),
        # The fullest method used by any part ("... + Gemini for low-confidence sentences" when any part was)
        "method": max((s.get("method") for v in group_scores.values() for s in v if s.get("method")),
                      key=len, default=None),
    }
    llm_errors: List[str] = []      # Gemini calls that failed (overloaded, timeout): the next run retries them
    llm = llm_topics(symbol, period, group_texts, use_llm, errors=llm_errors)
    figures = llm_figures(symbol, period, group_texts["results"], use_llm, release_text=group_texts["release"],
                          errors=llm_errors)
    results = None
    if figures:
        results = dict(figures, revenue_yoy_pct=figures.get("revenue_yoy_pct"),
                       net_income_yoy_pct=figures.get("net_income_yoy_pct"))
        results["check"] = _scale_check(results, (previous or {}).get("results"))
    return {
        "analysed_at": datetime.now().isoformat(timespec="seconds"),
        "documents": docs,
        "missing_groups": [GROUP_LABEL[g] for g in GROUP_WEIGHTS if g not in supplied],
        "transcript": transcript_info,
        "tone": tone,
        "summary": (llm or {}).get("summary") or "",
        "topics": (llm or {}).get("topics") or [],
        "results": results,
        "llm_used": bool(llm or figures),
        "llm_errors": llm_errors,
    }


def previous_block(symbol: str, period: Period) -> Optional[Dict]:
    from . import store
    rec = store.load_record(symbol, prev_quarter(period))
    return (rec or {}).get("quarterly") or None
