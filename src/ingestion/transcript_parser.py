"""
Earnings-call transcript parser.

Indian call transcripts share a shape: cover page, participants list, the
moderator's introduction, management's opening remarks, then analyst Q&A in
"Speaker Name: text" turns.  The parser returns the turns with a *role* only
(management / analyst); names are never kept.

    parse_transcript(text) -> {
        "structured": True,            # speaker turns were found
        "qa_found": True,              # the hand-over to Q&A was found
        "analysts": 9, "management_speakers": 4,
        "segments": [{"part": "remarks" | "qa", "role": "management" | "analyst", "text": ...}],
    }

When no speaker turns are found (an unusual layout), the whole text is one
"all" segment so it can still be scored.
"""
from __future__ import annotations

import re
from typing import Dict, List

_TURN_RE = re.compile(
    r"^\s*(?P<name>(?:(?:Mr|Ms|Mrs|Dr|Shri|Smt)\.?\s+)?[A-Z][A-Za-z.'’\-]*(?:\s+[A-Z][A-Za-z.'’\-]*){0,4})"
    r"\s*(?:[-–—]\s*[A-Za-z&.,' ]{2,60})?\s*:\s*(?P<text>.*)$")
_NOT_SPEAKERS = {"note", "disclaimer", "date", "time", "page", "participants", "management", "analysts",
                 "source", "website", "email", "tel", "phone", "fax", "subject", "ref", "cin", "q", "a",
                 "registered office", "corporate office", "investor relations", "safe harbour",
                 "safe harbor", "dear sir", "dear sirs", "sir", "madam"}
_MODERATOR_RE = re.compile(r"^(?:moderator|operator|coordinator|host)$", re.I)
_QA_START_RE = re.compile(r"question[- ]and[- ]answer|question\s*&\s*answer|q\s*&\s*a session|"
                          r"(?:first|1st) question|open the floor|queue for questions|"
                          r"begin the question", re.I)
_ANALYST_INTRO_RE = re.compile(
    r"(?:question|line)\s+(?:is|comes)?\s*(?:from|of)\s+(?:the\s+line\s+of\s+)?(?:Mr\.?|Ms\.?|Mrs\.?|Dr\.?)?\s*"
    r"(?P<name>[A-Z][A-Za-z.'’\-]*(?:\s+[A-Z][A-Za-z.'’\-]*){0,3})\s+(?:from|of|with)\b", re.I)
_BOILERPLATE_RE = re.compile(r"forward[- ]looking statements?|safe harbou?r|this transcript has been edited|"
                             r"may contain transcription errors|participant lines will be in the listen-only", re.I)


def _norm(name: str) -> str:
    name = re.sub(r"^(?:mr|ms|mrs|dr|shri|smt)\.?\s+", "", name.strip(), flags=re.I)
    return re.sub(r"\s+", " ", name).lower()


def _turns(text: str) -> List[Dict]:
    turns: List[Dict] = []
    for line in text.splitlines():
        m = _TURN_RE.match(line)
        name = m.group("name").strip() if m else ""
        if m and _norm(name) not in _NOT_SPEAKERS and len(name) <= 60 and not re.search(r"\d", name):
            turns.append({"speaker": name, "text": m.group("text").strip()})
        elif turns:
            turns[-1]["text"] += " " + line.strip()
    return turns


def _same_person(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    return a == b or (min(len(a), len(b)) > 3 and (a in b or b in a)) or a.split()[-1:] == b.split()[-1:]


def parse_transcript(text: str) -> Dict:
    turns = _turns(text or "")
    speakers = {t["speaker"] for t in turns}
    if len(turns) < 4 or len(speakers) < 2:
        return {"structured": False, "qa_found": False, "analysts": 0, "management_speakers": 0,
                "segments": [{"part": "all", "role": "unknown", "text": (text or "").strip()}]}

    analysts: List[str] = []
    qa_index = None
    for i, t in enumerate(turns):
        if _MODERATOR_RE.match(_norm(t["speaker"])):
            if qa_index is None and _QA_START_RE.search(t["text"]):
                qa_index = i
            for m in _ANALYST_INTRO_RE.finditer(t["text"]):
                analysts.append(m.group("name"))
    if qa_index is None:   # no hand-over found: Q&A starts at the first introduced analyst, if any
        qa_index = next((i for i, t in enumerate(turns) if any(_same_person(t["speaker"], a) for a in analysts)),
                        len(turns))

    segments, mgmt = [], set()
    for i, t in enumerate(turns):
        if _MODERATOR_RE.match(_norm(t["speaker"])) or _BOILERPLATE_RE.search(t["text"][:300]):
            continue
        is_analyst = any(_same_person(t["speaker"], a) for a in analysts)
        role = "analyst" if is_analyst else "management"
        if role == "management":
            mgmt.add(_norm(t["speaker"]))
        segments.append({"part": "remarks" if i < qa_index else "qa", "role": role, "text": t["text"].strip()})
    return {"structured": True, "qa_found": qa_index < len(turns),
            "analysts": len({_norm(a) for a in analysts}), "management_speakers": len(mgmt),
            "segments": [s for s in segments if s["text"]]}


def part_texts(parsed: Dict) -> Dict[str, str]:
    """Text per scoring part: remarks, qa_management, qa_analyst (or all)."""
    out: Dict[str, List[str]] = {}
    for s in parsed["segments"]:
        key = "all" if s["part"] == "all" else "remarks" if s["part"] == "remarks" else f"qa_{s['role']}"
        out.setdefault(key, []).append(s["text"])
    return {k: "\n".join(v) for k, v in out.items()}
