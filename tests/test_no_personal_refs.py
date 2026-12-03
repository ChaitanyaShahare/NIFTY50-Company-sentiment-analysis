"""
Repository hygiene: no personal attribution, contact details, machine paths or
history references in tracked text files.

Names to look for are kept in an optional, untracked `personal-terms.txt` at the
repository root (one term per line) so this test never reintroduces them.
"""
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT_EXT = {".py", ".md", ".txt", ".csv", ".toml", ".cfg", ".ini", ".yml", ".yaml", ".json", ".html", ".gitignore"}
SKIP_DIRS = {".git", ".venv", "venv", "data", "__pycache__", ".pytest_cache", "node_modules"}
SELF = Path(__file__).resolve()

PATTERNS = {
    "email address": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]*[a-z]{2,}(?<!\.invalid)\b"),
    # "written by Jane Doe", "__author__ =", "Author: ...", "@author" (but not 'written by scripts/...')
    "attribution": re.compile(r"\b(?:[Ww]ritten|[Cc]reated|[Dd]eveloped|[Aa]uthored|[Mm]aintained)\s+by\s+[A-Z][a-z]+"
                              r"|__author__|^\s*(?:#\s*|\*\s*)?(?:@author\b|Author\s*:)", re.M),
    "internship framing": re.compile(r"\bintern(?:ship)?\b|\bsupervisor\b|\bmentor\b", re.I),
    "absolute machine path": re.compile(r"\b[A-Z]:[\\/](?:Users|Agentic|Documents|Desktop)|/home/\w+|/Users/\w+"),
    "history reference": re.compile(r"\b(?:previous\s+version|earlier\s+commit|changelog|kept\s+for\s+compatibility)\b",
                                    re.I),
    "week-numbered stage": re.compile(r"\bWeek\s*\d\b"),
}
ALLOWED_EMAIL = {"maintainers@example.invalid", "noreply@anthropic.com"}


def _files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]      # prune .venv, data, …
        for name in filenames:
            p = Path(dirpath) / name
            if p.resolve() != SELF and (p.suffix in TEXT_EXT or name in TEXT_EXT) and name != "personal-terms.txt":
                yield p


def _hits(rx):
    out = []
    for p in _files():
        text = p.read_text(encoding="utf-8", errors="ignore")
        for m in rx.finditer(text):
            if m.group(0) in ALLOWED_EMAIL:
                continue
            line = text.count("\n", 0, m.start()) + 1
            out.append(f"{p.relative_to(ROOT)}:{line}: {m.group(0)!r}")
    return out


def test_no_personal_or_history_references():
    problems = {name: _hits(rx) for name, rx in PATTERNS.items()}
    problems = {k: v for k, v in problems.items() if v}
    assert not problems, "\n".join(f"[{k}]\n  " + "\n  ".join(v[:20]) for k, v in problems.items())


def test_local_personal_terms_absent():
    terms_file = ROOT / "personal-terms.txt"
    if not terms_file.exists():
        return
    terms = [t.strip() for t in terms_file.read_text(encoding="utf-8").splitlines()
             if t.strip() and not t.startswith("#")]
    if not terms:
        return
    rx = re.compile("|".join(re.escape(t) for t in terms), re.I)
    hits = _hits(rx)
    assert not hits, "\n".join(hits[:30])
