"""
Text Cleaner
Removes headers, footers, page numbers, TOC lines, and formatting noise
from the per-page text extracted by pdf_parser.
"""
import re
from collections import Counter
from typing import List, Dict, Set


# ----- Broken font glyphs -----
# Some PDFs (typically exported from Word with a subset Calibri font) carry a
# wrong ToUnicode map, so a digit is extracted as another character.  Seen in
# the pilot: "4" as "ϰ" (U+03F0) or "(cid:1008)", ":" as U+0357.  Only
# replaced next to digits / digit separators, so ordinary text is untouched.
_GLYPH_DIGIT_RE = re.compile(r"(?:ϰ|\(cid:1008\))(?=[\d,.)]|\s*\d|$)|(?<=[\d,(])(?:ϰ|\(cid:1008\))", re.M)
_GLYPH_PUNCT = {"\u0357": ":", "\u2010": "-"}
# Same fonts emit digits as CIDs 1004-1013 ("0"-"9"; "4" is cid 1008).  Only
# replaced next to a digit, comma, bracket or another such CID.
_CID_DIGIT_RE = re.compile(r"\(cid:10(0[4-9]|1[0-3])\)")
_CID_DIGIT_CTX_RE = re.compile(r"(?:(?<=[\d,(])|(?<=\(cid:10\d\d\)))\(cid:10(?:0[4-9]|1[0-3])\)"
                               r"|\(cid:10(?:0[4-9]|1[0-3])\)(?=[\d,.)]|\(cid:10\d\d\))")


# Control characters some PDFs use as word spacing ("Profit\x07after\x07tax")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def repair_glyphs(text: str) -> str:
    """
    Fix known broken-font glyphs ("2,55,32ϰ" -> "2,55,324") and control
    characters used in place of spaces.
    """
    text = _CONTROL_RE.sub(" ", text)
    if "ϰ" not in text and "(cid:10" not in text and "\u0357" not in text:
        return text
    # CID digits: repeat until stable so runs like "(cid:1012),(cid:1009)" resolve
    for _ in range(6):
        new = _CID_DIGIT_CTX_RE.sub(lambda m: str(int(m.group(0)[5:9]) - 1004), text)
        if new == text:
            break
        text = new
    text = _GLYPH_DIGIT_RE.sub("4", text)
    for bad, good in _GLYPH_PUNCT.items():
        text = text.replace(bad, good)
    return text


# ----- Repeated-line detection -----

def _collect_candidate_lines(pages: List[Dict]) -> Set[str]:
    """
    Return lines that appear on more than THRESHOLD fraction of pages.
    Only short lines (≤60 chars) are considered — real section headings
    are longer or appear too rarely to be flagged.
    """
    THRESHOLD = 0.40
    line_counts: Counter = Counter()
    total = len(pages)

    for page in pages:
        seen_on_page: Set[str] = set()
        for raw in page["text"].split("\n"):
            norm = raw.strip()
            if norm and len(norm) <= 60 and norm not in seen_on_page:
                line_counts[norm] += 1
                seen_on_page.add(norm)

    return {line for line, cnt in line_counts.items() if cnt / total > THRESHOLD}


# ----- Noise patterns -----

_PAGE_NUM_RE = re.compile(r"^\d{1,4}$")
_PAGE_OF_RE  = re.compile(r"^[Pp]age\s+\d+\s+of\s+\d+$")
_TOC_LINE_RE = re.compile(r"^.+\.{3,}\s*\d+\s*$")          # "Some heading ........ 42"
_RULE_RE     = re.compile(r"^[\.\-_=\*\|]{3,}$")            # ---- or ....
_EMPTY_CELL  = re.compile(r"^\s*\|\s*\|\s*$")               # table artifacts


def _is_noise(line: str, repeated: Set[str]) -> bool:
    stripped = line.strip()
    if not stripped:
        return False   # keep blank lines (they separate paragraphs)
    if stripped in repeated:
        return True
    if _PAGE_NUM_RE.match(stripped):
        return True
    if _PAGE_OF_RE.match(stripped):
        return True
    if _TOC_LINE_RE.match(stripped):
        return True
    if _RULE_RE.match(stripped):
        return True
    if _EMPTY_CELL.match(stripped):
        return True
    return False


# ----- TOC block removal -----

_TOC_HEADER_RE = re.compile(
    r"(?i)\b(table\s+of\s+contents|contents)\b"
)


def _remove_toc_block(text: str) -> str:
    """
    Remove the table-of-contents block if it appears in the first ~15% of
    the document.  TOC blocks consist of many TOC-style lines in a row.
    """
    lines = text.split("\n")
    cutoff = max(20, int(len(lines) * 0.15))
    in_toc = False
    result = []

    for i, line in enumerate(lines):
        if i < cutoff and _TOC_HEADER_RE.search(line):
            in_toc = True
        if in_toc and i >= cutoff:
            in_toc = False
        if in_toc and _TOC_LINE_RE.match(line.strip()):
            continue   # drop TOC entry
        result.append(line)

    return "\n".join(result)


# ----- Main entry -----

def clean_document(pages: List[Dict]) -> List[Dict]:
    """
    Clean all pages of a document.

    Returns a filtered list of page dicts (same structure as input) with
    an updated 'text' field.  Blank pages after cleaning are dropped.
    """
    repeated = _collect_candidate_lines(pages)
    cleaned: List[Dict] = []

    for page in pages:
        kept_lines = [
            line for line in page["text"].split("\n")
            if not _is_noise(line, repeated)
        ]
        text = "\n".join(kept_lines)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

        if text:
            cleaned.append({**page, "text": text, "char_count": len(text)})

    # Remove TOC block from the assembled document (operate on full text)
    if cleaned:
        full = "\n\n".join(p["text"] for p in cleaned)
        full = _remove_toc_block(full)

        # Re-distribute cleaned full text back into page dicts
        # (approximate: just keep the page dicts as-is; full text is assembled
        #  in the pipeline from cleaned pages)

    return cleaned
