"""
NLP-only pass: add entities, FinBERT tone and SBERT evidence to existing records.

Reads the section JSONs, runs spaCy + FinBERT + Sentence-BERT, and patches
data/financial/records/<SYMBOL>_<fy_end>.json in place.  Results are cached in
data/financial/cache/nlp/.

    python scripts/run/run_nlp.py               # all, use cache
    python scripts/run/run_nlp.py TCS INFY      # specific NSE symbols
    python scripts/run/run_nlp.py --reprocess   # clear the cache first
"""
import json
import sys
from pathlib import Path

import _bootstrap

_bootstrap.setup()

from src import config
from src.extraction.nlp_extractor import run_nlp_extraction

NLP_CACHE_DIR = config.CACHE_DIR / "nlp"


def patch_nlp(json_path: Path) -> bool:
    slug = json_path.stem
    record_path = config.RECORDS_DIR / f"{slug}.json"
    if not record_path.exists():
        print(f"  [SKIP] {slug}: no extracted record yet")
        return False
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    meta = raw["metadata"]
    sections = {k: v.get("text", "") for k, v in raw.get("sections", {}).items() if k != "preamble"}
    try:
        res = run_nlp_extraction(sections, meta["company"], meta["year"], cache_dir=NLP_CACHE_DIR)
    except Exception as exc:  # noqa: BLE001
        print(f"  [ERR] {slug}: {exc}")
        return False
    sent = res.get("sentiment", {})
    print(f"  [NLP] {slug}: {sent.get('positive', 0):.0%} positive, {sent.get('negative', 0):.0%} negative, "
          f"{len(res.get('evidence', []))} evidence queries")
    rec = json.loads(record_path.read_text(encoding="utf-8"))
    rec["nlp_entities"] = res.get("entities", {})
    rec["nlp_sentiment"] = sent
    rec["nlp_evidence"] = res.get("evidence", [])
    record_path.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
    return True


if __name__ == "__main__":
    args = sys.argv[1:]
    symbols = [a.upper() for a in args if not a.startswith("--")]
    files = sorted(config.SECTIONS_DIR.glob("*.json"))
    if symbols:
        files = [f for f in files if f.stem.rsplit("_", 1)[0] in symbols]
    NLP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if "--reprocess" in args:
        for p in NLP_CACHE_DIR.glob("*.json"):
            if not symbols or p.stem.rsplit("_", 2)[0] in symbols:   # <SYM>_<year>_nlp
                p.unlink()
    print(f"NLP extraction: {len(files)} reports")
    done = sum(patch_nlp(f) for f in files)
    print(f"Done: {done}/{len(files)}")
