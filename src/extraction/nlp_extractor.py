"""
NLP Extractor — Extraction Pipeline
Three-layer NLP analysis on qualitative report sections:

  1. spaCy NER         — named entity extraction (orgs, money, dates, %)
  2. FinBERT           — financial sentence sentiment (positive/negative/neutral)
  3. Sentence-BERT     — semantic evidence matching: financial changes → MD&A text

All models are loaded lazily on first use and reused across reports.
Results are cached to disk so re-runs are free.
"""
import json
import logging
import re
from pathlib import Path
from typing import Dict, List, Optional

from ..common.redact import redact_names

# Suppress model-loading chatter
logging.getLogger("transformers").setLevel(logging.ERROR)
logging.getLogger("sentence_transformers").setLevel(logging.ERROR)

# ── Lazy model singletons ─────────────────────────────────────────────────────

_spacy_nlp      = None
_finbert        = None
_sbert          = None


def _get_spacy():
    global _spacy_nlp
    if _spacy_nlp is None:
        import spacy
        try:
            _spacy_nlp = spacy.load("en_core_web_sm")
        except OSError:
            raise OSError(
                "spaCy model not found. Run:  python -m spacy download en_core_web_sm"
            )
    return _spacy_nlp


def _get_finbert():
    global _finbert
    if _finbert is None:
        from transformers import pipeline
        kwargs = dict(
            model="ProsusAI/finbert",
            tokenizer="ProsusAI/finbert",
            truncation=True,
            max_length=512,
            device=-1,      # CPU; set device=0 for GPU
        )
        # Try offline first (uses HF cache without network check)
        for offline in (True, False):
            try:
                _finbert = pipeline(
                    "text-classification",
                    local_files_only=offline,
                    **kwargs,
                )
                break
            except Exception as exc:
                if not offline:
                    raise RuntimeError(
                        f"FinBERT unavailable ({exc}). "
                        "Ensure internet access on first run to cache the model."
                    )
    return _finbert


def _get_sbert():
    global _sbert
    if _sbert is None:
        from sentence_transformers import SentenceTransformer
        _sbert = SentenceTransformer("all-MiniLM-L6-v2")
    return _sbert


# ── Text helpers ──────────────────────────────────────────────────────────────

def _sentences(text: str, min_len: int = 40) -> List[str]:
    """Split text into sentences, dropping very short ones."""
    parts = re.split(r'(?<=[.!?])\s+', text.replace('\n', ' '))
    return [s.strip() for s in parts if len(s.strip()) >= min_len]


# ── Layer 1: Named Entity Extraction (spaCy) ──────────────────────────────────

_ENTITY_MAP = {
    "ORG":      "organizations",
    "MONEY":    "money",
    "PERCENT":  "percentages",
    "DATE":     "dates",
    "GPE":      "locations",
    "LOC":      "locations",
    "PRODUCT":  "products",
}

def extract_entities(text: str) -> Dict[str, List[str]]:
    """
    Extract named entities from text using spaCy.
    Caps at 100 k chars to keep processing fast on large sections.
    """
    nlp  = _get_spacy()
    doc  = nlp(text[:100_000])
    buckets: Dict[str, List[str]] = {v: [] for v in set(_ENTITY_MAP.values())}
    seen: set = set()

    for ent in doc.ents:
        key = _ENTITY_MAP.get(ent.label_)
        if not key:
            continue
        val = ent.text.strip()
        if val and val not in seen and len(val) > 1:
            buckets[key].append(val)
            seen.add(val)

    # spaCy's MONEY tagger is trained on "$"/"USD" text; add explicit ₹ amounts
    for m in _INR_AMOUNT_RE.finditer(text[:100_000]):
        val = re.sub(r"\s+", " ", m.group(0)).strip()
        if val not in seen:
            buckets["money"].append(val)
            seen.add(val)

    # Deduplicate, keep order, cap each list
    return {k: list(dict.fromkeys(v))[:25] for k, v in buckets.items()}


_INR_AMOUNT_RE = re.compile(
    r"(?:₹|Rs\.?|INR)\s*[\d,]+(?:\.\d+)?\s*(?:lakh\s+crores?|crores?|cr\.?|lakhs?|million|billion|bn|mn)\b",
    re.IGNORECASE)


# ── Layer 2: Financial Sentiment (FinBERT) ────────────────────────────────────

def classify_sentiment(text: str, max_sentences: int = 80) -> Dict:
    """
    Classify financial sentiment of a text block using FinBERT.

    Returns:
        positive / negative / neutral  — fraction of sentences in each class
        top_positive                   — up to 3 most confident positive sentences
        top_negative                   — up to 3 most confident negative sentences
    """
    finbert   = _get_finbert()
    sents     = _sentences(text)[:max_sentences]

    if not sents:
        return {"positive": 0.0, "negative": 0.0, "neutral": 1.0,
                "top_positive": [], "top_negative": []}

    results = finbert(sents, batch_size=16)

    counts  = {"positive": 0, "negative": 0, "neutral": 0}
    scored  = []
    for sent, res in zip(sents, results):
        label = res["label"].lower()
        counts[label] = counts.get(label, 0) + 1
        scored.append({"text": sent, "label": label, "score": res["score"]})

    n = len(sents)
    positives = sorted([s for s in scored if s["label"] == "positive"], key=lambda x: -x["score"])
    negatives = sorted([s for s in scored if s["label"] == "negative"], key=lambda x: -x["score"])

    return {
        "positive":     round(counts["positive"]  / n, 3),
        "negative":     round(counts["negative"]  / n, 3),
        "neutral":      round(counts["neutral"]   / n, 3),
        "top_positive": [redact_names(s["text"], use_spacy=False) for s in positives[:3]],
        "top_negative": [redact_names(s["text"], use_spacy=False) for s in negatives[:3]],
    }


# ── Layer 3: Evidence Matching (Sentence-BERT) ────────────────────────────────

# Default queries used when no external financial_changes list is provided.
# These are deliberately broad so SBERT finds the most relevant MD&A passages
# for each theme regardless of the specific company.
DEFAULT_QUERIES = [
    "revenue from operations growth decline volume and realisation",
    "profit after tax PAT EBITDA margin expansion contraction",
    "input costs raw material prices margin pressure",
    "operating cash flow working capital capital expenditure capex",
    "borrowings net debt leverage finance costs credit rating",
    "acquisition scheme of arrangement demerger merger NCLT",
    "exceptional items impairment one-time charge",
    "SEBI GST income tax demand litigation regulatory action",
    "RBI repo rate inflation monsoon rural urban demand",
    "strategy outlook capacity expansion future growth",
]

def match_evidence(
    queries: List[str],
    context_text: str,
    top_k: int = 3,
    min_score: float = 0.30,
) -> List[Dict]:
    """
    For each query find the top_k most semantically similar sentences
    in context_text using Sentence-BERT cosine similarity.

    Returns list of {query, matches: [{text, score}]}.
    Only includes matches above min_score to filter noise.
    """
    import numpy as np
    from sklearn.metrics.pairwise import cosine_similarity

    sbert = _get_sbert()
    sents = _sentences(context_text)

    if not sents or not queries:
        return []

    sent_emb  = sbert.encode(sents,   convert_to_numpy=True, show_progress_bar=False)
    query_emb = sbert.encode(queries, convert_to_numpy=True, show_progress_bar=False)
    sim       = cosine_similarity(query_emb, sent_emb)   # shape: (n_queries, n_sents)

    out = []
    for i, query in enumerate(queries):
        top_idx = np.argsort(sim[i])[::-1][:top_k]
        matches = [
            {"text": redact_names(sents[j], use_spacy=False), "score": round(float(sim[i][j]), 4)}
            for j in top_idx
            if sim[i][j] >= min_score
        ]
        if matches:
            out.append({"query": query, "matches": matches})

    return out


# ── Main entry point ──────────────────────────────────────────────────────────

def run_nlp_extraction(
    sections: Dict[str, str],
    company: str,
    year: int,
    financial_changes: Optional[List[str]] = None,
    cache_dir: Optional[Path] = None,
) -> Dict:
    """
    Run all three NLP layers on a company-year report.

    Args:
        sections          : {section_name: text} from the section JSON
        company / year    : used for cache key
        financial_changes : optional list of change descriptions from trend analysis
                            e.g. ["Revenue decreased 18.8%", "Net income fell 45%"]
                            Falls back to DEFAULT_QUERIES when not provided.
        cache_dir         : if given, results are read/written here as JSON

    Returns dict with keys:
        entities  — {section_name: {organizations, money, percentages, dates, locations}}
        sentiment — {positive, negative, neutral, top_positive, top_negative}
        evidence  — [{query, matches: [{text, score}]}]
    """
    # ── Cache check ───────────────────────────────────────────────────────────
    cache_file: Optional[Path] = None
    if cache_dir:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = cache_dir / f"{company}_{year}_nlp.json"
        if cache_file.exists():
            return json.loads(cache_file.read_text(encoding="utf-8"))

    result: Dict = {"entities": {}, "sentiment": {}, "evidence": []}

    # ── Layer 1: Entity extraction on key qualitative sections ────────────────
    for sec in ("mda", "risk_factors", "business_overview", "directors_report",
                "notes_to_financial_statements"):
        text = sections.get(sec, "")
        if text and len(text) > 200:
            result["entities"][sec] = extract_entities(text)

    # ── Layer 2: Sentiment on MD&A (richest explanatory section) ─────────────
    mda_text = sections.get("mda", "")
    if mda_text and len(mda_text) > 200:
        result["sentiment"] = classify_sentiment(mda_text)

    # ── Layer 3: Evidence matching on MD&A ────────────────────────────────────
    queries = financial_changes if financial_changes else DEFAULT_QUERIES
    if mda_text and len(mda_text) > 200:
        result["evidence"] = match_evidence(queries, mda_text)

    # ── Cache write ───────────────────────────────────────────────────────────
    if cache_file:
        cache_file.write_text(
            json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    return result
