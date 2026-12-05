"""
Earnings-call transcript parser.

Indian call transcripts share a shape: cover page, participants list, the
moderator's introduction, management's opening remarks, then analyst Q&A.  The
parser returns the turns with a *role* only (management / analyst); names are
never kept.

    parse_transcript(text) -> {
        "structured": True,            # speaker turns were found
        "qa_found": True,              # the hand-over to Q&A was found
        "analysts": 9, "management_speakers": 4,
        "segments": [{"part": "remarks" | "qa", "role": "management" | "analyst", "text": ...}],
    }

Speaker lines come in several layouts:

    Rajeev Jain: Thank you for hosting us ...            name and colon, speech on the same line
    Management: Yes. So thank you ...                    generic label (SBI Life), once the call has begun
    Moderator The next question is from ...              moderator without a colon (Sun Pharma)
    Operator                                             moderator alone on a line (Tata Steel)
    Shashwat Sharma – Managing Director, Bharti Airtel   name and role alone on a line, speech below (Airtel)
    Ashish Kejriwal, Nuvama                              name and firm alone on a line (Tata Steel)
    Questioner (Jal Irani – Nuvama)                      tagged with the role (Reliance)
    Company Speaker (Sh Srinivas Tuttagunta)
    Sh V Srikanth 00:00:01 – 00:09:00 (Group Performance)   timed presenter heading (Reliance)

A "name – role" line is taken as a speaker only when that name is in the
participants list, was introduced by the moderator, or heads two or more
paragraphs; otherwise a wrapped sentence ("Africa, now 30% of revenue") could
pass for one.

When no speaker turns are found (an unusual layout), the whole text is one
"all" segment so it can still be scored.
"""
from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Set

_HON = r"(?:(?:Mr|Ms|Mrs|Dr|Shri|Sh|Smt)\.?\s+)"
_NAME = r"[A-Z][A-Za-z.'’\-]*(?:\s+[A-Z][A-Za-z.'’\-]*){0,4}"

_TURN_RE = re.compile(
    r"^\s*(?P<name>" + _HON + r"?" + _NAME + r")"
    r"\s*(?:[-–—]\s*[A-Za-z&.,' ]{2,60})?\s*:\s*(?P<text>.*)$")
# "Moderator The next question ..." / "Operator" alone on a line
_MOD_LINE_RE = re.compile(r"^\s*(?P<name>Moderator|Operator|Coordinator)\s*[-–—]?\s*(?P<text>(?:[A-Z\"“].*)?)$")
# "Questioner (Jal Irani – Nuvama)", "Company Speaker (Sh Srinivas Tuttagunta)"
_TAGGED_RE = re.compile(r"^\s*(?P<tag>Questioner|Analyst|Participant|Company Speaker|Management|Speaker)\s*"
                        r"\((?P<name>[^)]{2,80})\)\s*$", re.I)
# "Sh V Srikanth 00:00:01 – 00:09:00 (Group Performance)"
_TIMED_RE = re.compile(r"^\s*" + _HON + r"?(?P<name>" + _NAME + r")\s+\d{1,2}:\d{2}:\d{2}\b")
# "Shashwat Sharma – Managing Director ...", "Ashish Kejriwal, Nuvama", "Vaidehi Sharma – Moderator"
_HEADER_RE = re.compile(r"^\s*" + _HON + r"?(?P<name>" + _NAME + r")\s*(?:\s[–—-]\s*|,\s*)(?P<desc>[^.?!:]{2,110})$")

_NOT_SPEAKERS = {"note", "disclaimer", "date", "time", "page", "participants", "management", "analysts",
                 "source", "website", "email", "tel", "phone", "fax", "subject", "ref", "cin", "q", "a",
                 "registered office", "corporate office", "investor relations", "safe harbour",
                 "safe harbor", "dear sir", "dear sirs", "sir", "madam", "event", "event date", "transcript",
                 "presentation link", "meeting audio", "duration", "call participants"}
_MODERATOR_RE = re.compile(r"^(?:moderator|operator|coordinator|host)$", re.I)
_GENERIC_MGMT_RE = re.compile(r"^(?:company\s+)?management(?:\s+team)?$", re.I)
_ANALYST_TAGS = {"questioner", "analyst", "participant"}
_QA_START_RE = re.compile(r"question[- ]and[- ]answer|question\s*&\s*answer|q\s*&\s*a session|"
                          r"(?:first|1st) question|open the floor|queue for questions|"
                          r"begin the question", re.I)
_ANALYST_INTRO_RE = re.compile(
    r"(?:question|line)\s+(?:is|comes)?\s*(?:from|of)\s+(?:the\s+line\s+of\s+)?(?:Mr\.?|Ms\.?|Mrs\.?|Dr\.?)?\s*"
    r"(?P<name>[A-Z][A-Za-z.'’\-]*(?:\s+[A-Z][A-Za-z.'’\-]*){0,3})(?:\s+(?:from|of|with)\b|\s*[.,])", re.I)
# A job title and company after the colon, with the speech on the next line
_ROLE_ONLY_RE = re.compile(r"^(?=[^.?!]{2,90}$)(?=.*\b(?:CEO|CFO|COO|MD|ED|VP|Director|Officer|President|Chairman|"
                           r"Head|Manager|Controller|Limited|Ltd)\b)[^.?!]*$")
# The attendee list that names the analysts (Tata Steel); other lists name management
_ANALYST_ROSTER_RE = re.compile(r"^\s*(?:conference call participants|analysts?|participants from)\s*:?\s*$", re.I)
_ROSTER_END_RE = re.compile(r"^\s*(?:presentation|transcript)\s*:?\s*$", re.I)
_BOILERPLATE_RE = re.compile(r"forward[- ]looking statements?|safe harbou?r|this transcript has been edited|"
                             r"may contain transcription errors|participant lines will be in the listen-only", re.I)


def _norm(name: str) -> str:
    name = re.sub(r"^(?:mr|ms|mrs|dr|shri|sh|smt)\.?\s+", "", name.strip(), flags=re.I)
    return re.sub(r"\s+", " ", name).lower()


def _same_person(a: str, b: str) -> bool:
    """Same speaker, allowing for honorifics, a first name alone, a surname alone and small spelling slips."""
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    if a == b or (min(len(a), len(b)) > 3 and (a in b or b in a)):
        return True
    at, bt = a.split(), b.split()
    if at[-1] == bt[-1] and (len(at) == 1 or len(bt) == 1 or at[0][0] == bt[0][0]):
        return True     # "Kejriwal" / "Ashish Kejriwal", "T V Narendran" / "T. V. Narendran"
    # "Piyush Chaudhry" introduced, "Piyush Choudhary" speaking
    return len(at) > 1 and len(bt) > 1 and at[0] == bt[0] and SequenceMatcher(None, at[-1], bt[-1]).ratio() >= 0.75


def _known(name: str, names: Set[str]) -> bool:
    return any(_same_person(name, n) for n in names)


def _classify_line(line: str):
    """(kind, name, text, hint) for a line that may open a speaker turn, else None."""
    m = _MOD_LINE_RE.match(line)
    if m:
        return "moderator", "Moderator", m.group("text").strip(), None
    m = _TAGGED_RE.match(line)
    if m:
        name = re.split(r"\s+[–—-]\s+|,", m.group("name"))[0].strip()
        hint = "analyst" if m.group("tag").lower() in _ANALYST_TAGS else "management"
        return "tagged", name, "", hint
    if line.lstrip().startswith(("•", "-", "*", "·")):
        return None
    m = _TIMED_RE.match(line)
    if m:
        return "timed", m.group("name").strip(), "", "management"
    m = _TURN_RE.match(line)
    if m:
        body = m.group("text").strip()
        if _ROLE_ONLY_RE.match(body):      # "T. V. Narendran: CEO & MD - Tata Steel Limited", speech below
            body = ""
        return "colon", m.group("name").strip(), body, None
    m = _HEADER_RE.match(line)
    if m and len(m.group("desc").split()) <= 16:
        if _MODERATOR_RE.match(m.group("desc").strip()):
            return "moderator", "Moderator", "", None
        return "header", m.group("name").strip(), "", None
    return None


def _valid_name(name: str) -> bool:
    return len(name) <= 60 and not re.search(r"\d", name)


def _turns(text: str) -> List[Dict]:
    lines = text.splitlines()
    cand = [_classify_line(l) for l in lines]

    # Names that a "name – role" heading may carry: the participants lists before the call starts, anyone the
    # moderator introduces, and names heading two or more paragraphs
    first_call = next((i for i, c in enumerate(cand) if c and c[0] in ("moderator", "tagged", "timed")), len(lines))
    roster, roster_analysts, in_analysts = set(), set(), False
    for i in range(first_call):
        if _ANALYST_ROSTER_RE.match(lines[i]):
            in_analysts = True
        elif _ROSTER_END_RE.match(lines[i]):
            in_analysts = False
        c = cand[i]
        if c and c[0] in ("header", "colon") and _valid_name(c[1]) and _norm(c[1]) not in _NOT_SPEAKERS:
            (roster_analysts if in_analysts else roster).add(c[1])
        elif in_analysts and re.match(r"^\s*" + _HON + r"?" + _NAME + r"\s*$", lines[i]):
            roster_analysts.add(lines[i].strip())
    intros = {m.group("name") for m in _ANALYST_INTRO_RE.finditer(text)}
    counts = Counter(_norm(c[1]) for c in cand[first_call:] if c and c[0] == "header")
    trusted = roster | roster_analysts | intros | {n for n, k in counts.items() if k >= 2 and " " in n}

    turns: List[Dict] = []
    started = False      # the moderator has spoken: the call itself has begun
    for i, (line, c) in enumerate(zip(lines, cand)):
        ok = False
        if c and i >= first_call or (c and c[0] == "colon"):
            kind, name, body, hint = c
            if kind in ("moderator", "tagged", "timed"):
                ok = True
            elif kind == "colon":
                # SBI Life labels every company answer "Management:"; before the call starts the same word heads
                # the roster of attendees, so it is a speaker only once the moderator has spoken
                generic = started and _GENERIC_MGMT_RE.match(_norm(name)) is not None
                ok = (generic or _norm(name) not in _NOT_SPEAKERS) and _valid_name(name)
                if generic:
                    hint = "management"
            elif kind == "header":
                ok = _valid_name(name) and _norm(name) not in _NOT_SPEAKERS and _known(name, trusted)
            if ok:
                if kind == "header" and _known(name, roster_analysts):
                    hint = "analyst"
                started = started or kind == "moderator" or bool(_MODERATOR_RE.match(_norm(name)))
                turns.append({"speaker": "Moderator" if _MODERATOR_RE.match(_norm(name)) else name,
                              "text": body, "hint": hint})
                continue
        if turns:
            turns[-1]["text"] += " " + line.strip()
    return turns


def parse_transcript(text: str) -> Dict:
    turns = _turns(text or "")
    speakers = {t["speaker"] for t in turns}
    if len(turns) < 4 or len(speakers) < 2:
        return {"structured": False, "qa_found": False, "analysts": 0, "management_speakers": 0,
                "segments": [{"part": "all", "role": "unknown", "text": (text or "").strip()}]}

    is_mod = [bool(_MODERATOR_RE.match(_norm(t["speaker"]))) for t in turns]
    first_speaker = next((i for i, m in enumerate(is_mod) if not m), len(turns))
    analysts: List[str] = []
    qa_index: Optional[int] = None
    for i, t in enumerate(turns):
        if is_mod[i]:
            # The welcome often says "... after which we will open the floor for Q&A": the hand-over only counts
            # once management has spoken
            if qa_index is None and i > first_speaker and _QA_START_RE.search(t["text"]):
                qa_index = i
            for m in _ANALYST_INTRO_RE.finditer(t["text"]):
                analysts.append(m.group("name"))

    def role(t) -> str:
        if t.get("hint"):
            return t["hint"]
        return "analyst" if any(_same_person(t["speaker"], a) for a in analysts) else "management"

    roles = [None if is_mod[i] else role(t) for i, t in enumerate(turns)]
    if qa_index is None:   # no hand-over found: Q&A starts at the first analyst turn, if any
        qa_index = next((i for i, r in enumerate(roles) if r == "analyst"), len(turns))

    segments, mgmt, ana = [], set(), set()
    for i, t in enumerate(turns):
        if is_mod[i] or _BOILERPLATE_RE.search(t["text"][:300]):
            continue
        (ana if roles[i] == "analyst" else mgmt).add(_norm(t["speaker"]))
        segments.append({"part": "remarks" if i < qa_index else "qa", "role": roles[i], "text": t["text"].strip()})
    n_analysts = len({_norm(a) for a in analysts} | ana) if analysts else len(ana)
    return {"structured": True, "qa_found": qa_index < len(turns),
            "analysts": len(ana) or n_analysts, "management_speakers": len(mgmt),
            "segments": [s for s in segments if s["text"]]}


def part_texts(parsed: Dict) -> Dict[str, str]:
    """Text per scoring part: remarks, qa_management, qa_analyst (or all)."""
    out: Dict[str, List[str]] = {}
    for s in parsed["segments"]:
        key = "all" if s["part"] == "all" else "remarks" if s["part"] == "remarks" else f"qa_{s['role']}"
        out.setdefault(key, []).append(s["text"])
    return {k: "\n".join(v) for k, v in out.items()}
