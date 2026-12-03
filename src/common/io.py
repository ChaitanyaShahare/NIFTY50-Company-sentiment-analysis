"""
Small file helpers shared by the ingestion and extraction pipelines.

CSV files are append-only logs that `rebuild_*` functions regenerate from the
JSON records; JSON is always written as UTF-8 with non-ASCII kept (₹).
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


def append_csv(path: Path, row: Dict[str, Any]) -> None:
    """
    Append one row, writing the header first if the file is new.

    When the file already exists its header is kept: columns missing from `row`
    are left blank, and keys not in the header are dropped, so a schema change
    never shifts values into the wrong column.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    header: Optional[List[str]] = None
    if path.exists() and path.stat().st_size:
        with open(path, newline="", encoding="utf-8") as fh:
            header = next(csv.reader(fh), None)
    with open(path, "a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=header or list(row.keys()),
                                extrasaction="ignore", restval="")
        if header is None:
            writer.writeheader()
        writer.writerow(row)


def write_csv(path: Path, rows: Iterable[Dict[str, Any]], sort_key=None) -> int:
    """Write `rows` to a fresh CSV (header = union of keys, first-seen order). Returns the row count."""
    rows = list(rows)
    if sort_key:
        rows.sort(key=sort_key)
    fields: List[str] = []
    for r in rows:
        fields.extend(k for k in r if k not in fields)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, restval="")
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path, data: Any, indent: Optional[int] = 2) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=indent, ensure_ascii=False, default=str), encoding="utf-8")
    return path
