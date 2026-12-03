"""
Name redaction for Board / KMP evidence and query answers.

Board and key-managerial-personnel (KMP) changes are reported **by role
only**.  This module strips personal names from evidence text before it is
stored, shown in a report, or returned by the query agent.

Strategy (best effort, layered):
  1. Honorific + capitalised words ("Mr. A B Kumar", "Smt. X Y") → "[name withheld]"
  2. "<Name> (DIN: 01234567)" director identification patterns
  2b. Context rules: capitalised run before ", <role>" or a change verb, or
      after "appointment of" / "appointed ... as"
  3. spaCy PERSON entities, when the `en_core_web_sm` model is installed
Role words (CEO, CFO, Company Secretary, Independent Director …) are kept.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Optional

PLACEHOLDER = "[name withheld]"

ROLE_PATTERNS = [
    ("Managing Director & CEO", r"managing\s+director\s*(?:&|and)\s*(?:chief\s+executive\s+officer|ceo)"),
    ("Chief Executive Officer", r"chief\s+executive\s+officer|\bceo\b"),
    ("Chief Financial Officer", r"chief\s+financial\s+officer|\bcfo\b"),
    ("Company Secretary", r"company\s+secretary|compliance\s+officer"),
    ("Managing Director", r"managing\s+director|\bmd\b"),
    ("Whole-time Director", r"whole[- ]time\s+director|executive\s+director"),
    ("Chairperson", r"chair(?:man|person|woman)"),
    ("Independent Director", r"independent\s+director"),
    ("Non-executive Director", r"non[- ]executive\s+director|nominee\s+director"),
    ("Statutory Auditor", r"statutory\s+auditors?"),
    ("Director", r"\bdirector\b"),
]
_ROLE_RES = [(label, re.compile(p, re.I)) for label, p in ROLE_PATTERNS]

_HONORIFIC = r"(?:Mr|Mrs|Ms|Mx|Dr|Prof|Shri|Smt|Sri|Kum|Justice|CA|CS|Adv)\.?"
_NAME_WORD = r"(?:[A-Z][a-zA-Z'’-]+|[A-Z]\.?)"
_HONORIFIC_NAME_RE = re.compile(rf"\b{_HONORIFIC}\s+{_NAME_WORD}(?:\s+{_NAME_WORD}){{0,4}}")
_DIN_RE = re.compile(rf"(?:{_NAME_WORD}\s+){{1,5}}\(\s*DIN\s*[:\-]?\s*\d{{8}}\s*\)")
_DIN_ONLY_RE = re.compile(r"\(\s*DIN\s*[:\-]?\s*\d{8}\s*\)")

# Context rules that need no NLP model: a run of 2-5 capitalised words directly
# before ", <role>" or a change verb, or directly after "appointment of" etc.
_CAP_RUN = r"(?:[A-Z][a-zA-Z'’-]+|[A-Z]\.)(?:\s+(?:[A-Z][a-zA-Z'’-]+|[A-Z]\.)){1,4}"
_ROLE_WORDS = "|".join(p for _, p in ROLE_PATTERNS)
_CHANGE_VERBS = (r"resigned|retired|ceased|stepped\s+down|passed\s+away|(?:was|were)\s+(?:re-?)?appointed|"
                 r"(?:has|have)\s+been\s+(?:re-?)?appointed|joined|(?:was|were)\s+(?:inducted|elevated|designated)")
# The name run is case-sensitive (capitalised words); role words and verbs are not.
_NAME_BEFORE_RE = re.compile(
    rf"\b({_CAP_RUN})(?=\s*,\s*(?i:(?:the\s+|our\s+)?(?:{_ROLE_WORDS}))|\s+(?i:{_CHANGE_VERBS})\b)")
_NAME_AFTER_RE = re.compile(
    rf"\b(?i:appointment|resignation|cessation|retirement|demise|re-appointment)\s+of\s+({_CAP_RUN})")
_NAME_AND_RE = re.compile(rf"\b({_CAP_RUN})(?=\s+and\s+\[name withheld\])")   # "A B and [name withheld]"
_NAME_AS_ROLE_RE = re.compile(rf"\b(?i:appointed|re-appointed|designated|elevated)\s+({_CAP_RUN})(?=\s+as\b)")
# Capitalised words that are part of organisation / role phrases, never a person's name
_NOT_NAMES = {
    "the", "company", "board", "bank", "limited", "ltd", "committee", "directors", "director", "independent",
    "chief", "officer", "executive", "financial", "shareholders", "members", "nomination", "remuneration",
    "audit", "secretary", "managing", "whole-time", "chairman", "chairperson", "group", "india", "sebi",
    "rbi", "government", "ministry", "auditors", "auditor", "statutory", "our", "your", "during", "pursuant",
    "further", "also", "accordingly", "consequently", "subsequently", "on", "in", "with", "effect", "from",
    "kmp", "key", "managerial", "personnel", "non-executive", "nominee", "compliance", "ceo", "cfo", "md",
    "llp", "&", "co", "associates", "accountants", "chartered", "private", "pvt",   # audit firms
}


def _looks_like_name(run: str) -> bool:
    words = [w.strip(".,").lower() for w in run.split()]
    return len(words) >= 2 and not any(w in _NOT_NAMES for w in words)


def _sub_names(rx: re.Pattern, text: str) -> str:
    def repl(m):
        run = m.group(1)
        if not _looks_like_name(run):
            return m.group(0)
        s, e = m.start(1) - m.start(0), m.end(1) - m.start(0)
        return m.group(0)[:s] + PLACEHOLDER + m.group(0)[e:]
    return rx.sub(repl, text)


def roles_in(text: str) -> list:
    """Role labels mentioned in `text`, most specific first, de-duplicated."""
    found = []
    for label, rx in _ROLE_RES:
        if rx.search(text or "") and label not in found:
            # "Director" is implied by any more specific director role
            if label == "Director" and any("Director" in f for f in found):
                continue
            found.append(label)
    return found


@lru_cache(maxsize=1)
def _nlp():
    try:
        import spacy  # type: ignore
        return spacy.load("en_core_web_sm", disable=["parser", "lemmatizer"])
    except Exception:
        return None


def redact_names(text: Optional[str], use_spacy: bool = True) -> str:
    """Return `text` with personal names replaced by PLACEHOLDER."""
    if not text:
        return text or ""
    out = _HONORIFIC_NAME_RE.sub(PLACEHOLDER, text)
    out = _DIN_RE.sub(PLACEHOLDER, out)
    out = _DIN_ONLY_RE.sub("", out)
    for rx in (_NAME_BEFORE_RE, _NAME_AFTER_RE, _NAME_AS_ROLE_RE, _NAME_AND_RE):
        out = _sub_names(rx, out)
    if use_spacy:
        nlp = _nlp()
        if nlp is not None:
            doc = nlp(out)
            # Replace from the end so offsets stay valid
            for ent in reversed(doc.ents):
                if ent.label_ == "PERSON" and PLACEHOLDER not in ent.text:
                    # Keep role words that spaCy occasionally tags as PERSON
                    if roles_in(ent.text):
                        continue
                    out = out[:ent.start_char] + PLACEHOLDER + out[ent.end_char:]
    # Collapse "[name withheld] [name withheld]" runs
    out = re.sub(rf"(?:{re.escape(PLACEHOLDER)}[\s,]*){{2,}}", PLACEHOLDER + " ", out)
    return re.sub(r"\s{2,}", " ", out).strip()


def describe_kmp_change(text: str) -> str:
    """
    One-line, role-only description of a Board/KMP change sentence.
    'Mr. X resigned as Chief Financial Officer w.e.f. 1 May 2024'
        → 'Chief Financial Officer: resignation'
    """
    roles = roles_in(text) or ["Board/KMP member"]
    t = (text or "").lower()
    if re.search(r"resign|cessation|ceased|stepped\s+down|retire", t):
        action = "resignation/cessation"
    elif re.search(r"re-?appoint", t):
        action = "re-appointment"
    elif re.search(r"appoint|inducted|elevated|designated|joined", t):
        action = "appointment"
    elif re.search(r"demise|passed\s+away", t):
        action = "vacancy (demise)"
    else:
        action = "change"
    return f"{roles[0]}: {action}"
