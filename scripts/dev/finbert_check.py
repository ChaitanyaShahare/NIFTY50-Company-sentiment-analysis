"""
FinBERT accuracy check on the pilot's calls and press releases.

    python scripts/dev/finbert_check.py sample      # writes data/quarterly/labels/finbert_sample.csv
    python scripts/dev/finbert_check.py score       # after reviewing the `label` column
    python scripts/dev/finbert_check.py reference   # 100 fresh sentences, labelled three ways, for review

`sample` picks about 200 management sentences (half random, half phrases such as "came down",
"muted", "elevated provisions"), labels them with FinBERT and, as a first pass, Gemini.  Correct the
`label` column (positive / negative / neutral, from the company's point of view); `note` is free text.
`score` prints FinBERT's accuracy against your labels, overall and per phrase family, and writes
data/quarterly/labels/<sample>_score.json, for FinBERT alone and with the
phrase rules in config/sentiment_overrides.csv.

`reference` draws 100 sentences none of the earlier samples hold and labels them with FinBERT and the
rules, Gemini's usual prompt and a second, differently worded Gemini prompt.  Where all three agree the
label is filled in; rows marked review=yes need your label.  Then
`score --file data/quarterly/labels/finbert_reference.csv` scores against it.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.common.fiscal import parse_period_key  # noqa: E402
from src.quarterly import finbert_check as fc  # noqa: E402
from src.quarterly import intake  # noqa: E402
from src.quarterly.runner import default_companies, latest_ended_quarter, window  # noqa: E402

OUT = config.QUARTERLY_DIR / "labels"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("sample", "score", "reference"))
    ap.add_argument("--quarter", help="last quarter of the window (default: latest ended)")
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--file", type=Path, default=OUT / "finbert_sample.csv")
    ap.add_argument("--against", default="label", help="column to score against (label or gemini)")
    ap.add_argument("--seed", type=int, default=7, help="sample seed (a second, held-out sample needs another)")
    ap.add_argument("--exclude", type=Path, action="append", default=[],
                    help="an earlier sample whose sentences must not be drawn again (repeatable)")
    args = ap.parse_args(argv)

    if args.command == "reference":
        path = args.file if args.file != OUT / "finbert_sample.csv" else OUT / "finbert_reference.csv"
        if path.exists():                     # fill labels a failed Gemini call left empty; keep any review
            rows = fc.read_csv(path)
            for e in fc.refill_reference(rows):
                print("  Gemini:", e)
            fc.write_csv(rows, path, fields=fc.REFERENCE_FIELDS, prefill=False)
            todo = sum(1 for r in rows if r["review"] == "yes" and not r["label"])
            print(f"Updated {path}: {todo} rows marked review=yes still need your label.")
            return
        target = parse_period_key(args.quarter) if args.quarter else latest_ended_quarter()
        pool = fc._pool(default_companies(), window(target), intake.read_pages)
        earlier = args.exclude or sorted(OUT.glob("finbert_*.csv"))
        exclude = {r["sentence"] for f in earlier for r in fc.read_csv(f)}
        rows = fc.build_reference(pool, 100 if args.n == 200 else args.n,
                                  seed=19 if args.seed == 7 else args.seed, exclude=exclude)
        fc.write_csv(rows, path, fields=fc.REFERENCE_FIELDS, prefill=False)
        todo = sum(1 for r in rows if r["review"] == "yes")
        print(f"Written {path}: {len(rows)} sentences, {todo} marked review=yes (at the top) need your label.")
        return

    if args.command == "sample":
        if args.file.exists():
            sys.exit(f"{args.file} exists; it may hold your review. Move it away to draw a new sample.")
        target = parse_period_key(args.quarter) if args.quarter else latest_ended_quarter()
        pool = fc._pool(default_companies(), window(target), intake.read_pages)
        exclude = {r["sentence"] for f in args.exclude for r in fc.read_csv(f)}
        rows = fc.pick(pool, args.n, seed=args.seed, exclude=exclude)
        print(f"{len(pool)} management sentences on file; {len(rows)} picked "
              f"({sum(1 for r in rows if r['family'] != 'random')} with trouble phrases).")
        fc.finbert_labels(rows)
        for e in fc.gemini_labels(rows):
            print("  Gemini:", e)
        fc.write_csv(rows, args.file)
        print(f"Written {args.file}. Review the `label` column (pre-filled with Gemini's), then run `score`.")
        rep = fc.score(fc.read_csv(args.file), truth="gemini")
        print("Provisional, against Gemini's labels:", json.dumps(rep, indent=1))
        return

    rows = fc.read_csv(args.file)
    fc.apply_rules(rows)                      # the phrase rules as they are now in config/
    sent = fc.route_low_confidence(rows)      # FinBERT below 0.70 confidence -> Gemini, as the pipeline does
    rep = {"finbert_alone": fc.score(rows, truth=args.against, column="finbert_raw"),
           "with_phrase_rules": fc.score(rows, truth=args.against),
           "with_rules_and_gemini": fc.score(rows, truth=args.against, column="finbert_llm"),
           "sentences_changed_by_rules": sum(1 for r in rows if r.get("rule")),
           "sentences_sent_to_gemini": sent}
    if args.against == "gemini" or args.file.stem != "finbert_reference":
        rep["note"] = ("Scored against labels from the same Gemini prompt the pipeline uses: the Gemini step is "
                       "circular here. finbert_reference.csv (after review) gives the fair figure.")
    by_part = {}
    for part in sorted({r.get("part") for r in rows}):
        rs = [r for r in rows if r.get("part") == part]
        by_part[part] = {"rules": fc.score(rs, truth=args.against).get("accuracy_pct"),
                         "rules_and_gemini": fc.score(rs, truth=args.against, column="finbert_llm").get("accuracy_pct"),
                         "n": len(rs)}
    rep["by_part"] = by_part
    print(json.dumps(rep, indent=1))
    out = OUT / f"{args.file.stem}_score.json"
    out.write_text(json.dumps(rep, indent=1), encoding="utf-8")
    print(f"Written {out}")


if __name__ == "__main__":
    main()
