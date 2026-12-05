"""
Filing downloader driven by config/filings_manifest.csv.

The manifest is curated by hand: each row is a direct link to a filing
published by the company (investor-relations page) or by BSE/NSE: annual
reports, BRSRs and results, and the quarterly earnings-call transcripts,
press releases, investor presentations and quarterly results.  This module never crawls exchange websites; it only
downloads URLs already listed in the manifest.  PDFs placed manually in
data/reports/<SYMBOL>/ are picked up by ingestion just the same.

Manifest columns
----------------
symbol, fy_end, quarter, doc_type, url, basis, sha256, status, notes
  doc_type ∈ annual:    annual_report, brsr, results
             quarterly: earnings_call, press_release, investor_presentation, quarterly_results
             data:      results_xbrl (NSE XBRL results file, one row per basis;
                        saved to data/quarterly/xbrl/<SYMBOL>/, not read as text)
  fy_end   = fiscal END year (2025 for FY2024-25)
  quarter  = 1-4 for quarterly documents (Q1 = Apr–Jun), blank for annual ones
  sha256   = optional; when present the download is verified against it
  status   = blank/ok, or not_held / not_found to record that a document does
             not exist (e.g. no earnings call that quarter); such rows have no url
"""
from __future__ import annotations

import csv
import hashlib
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional

from .. import config
from ..common.fiscal import Period, period_key
from .discovery import ANNUAL_DOC_TYPES, DATA_DOC_TYPES, DOC_TYPES, QUARTERLY_DOC_TYPES

USER_AGENT = "Mozilla/5.0 (compatible; annual-report-research/1.0)"
REQUEST_GAP_SECONDS = 3.0      # politeness delay between downloads
TIMEOUT_SECONDS = 120


@dataclass
class ManifestRow:
    symbol: str
    fy_end: int
    doc_type: str
    url: str
    basis: str = ""
    sha256: str = ""
    notes: str = ""
    quarter: Optional[int] = None
    status: str = ""

    @property
    def period(self) -> Period:
        return Period(self.fy_end, self.quarter)

    @property
    def is_xbrl(self) -> bool:
        return self.doc_type in DATA_DOC_TYPES

    @property
    def filename(self) -> str:
        key = period_key(self.fy_end, self.quarter)
        if self.is_xbrl:
            return f"{key}_{self.doc_type}_{self.basis or 'consolidated'}.xml"
        return f"{key}_{self.doc_type}.pdf"

    def target(self, reports_dir: Path, xbrl_dir: Optional[Path] = None) -> Path:
        """PDFs go to reports_dir/<SYMBOL>/; XBRL files to xbrl_dir (default data/quarterly/xbrl)/<SYMBOL>/."""
        if self.is_xbrl:
            return Path(xbrl_dir or config.QUARTERLY_XBRL_DIR) / self.symbol / self.filename
        return reports_dir / self.symbol / self.filename


def _row(r: dict) -> ManifestRow:
    symbol, doc_type = r["symbol"].strip(), r["doc_type"].strip()
    q = (r.get("quarter") or "").strip()
    quarter = int(q) if q else None
    if doc_type not in DOC_TYPES:
        raise ValueError(f"Unknown doc_type {doc_type!r} for {symbol}")
    if quarter is not None and quarter not in (1, 2, 3, 4):
        raise ValueError(f"quarter must be 1-4, got {q!r} for {symbol} {doc_type}")
    if doc_type in QUARTERLY_DOC_TYPES + DATA_DOC_TYPES and quarter is None:
        raise ValueError(f"{symbol} {doc_type} FY{r['fy_end']}: quarterly documents need a quarter")
    if doc_type in ANNUAL_DOC_TYPES and quarter is not None:
        raise ValueError(f"{symbol} {doc_type} FY{r['fy_end']}: annual documents take no quarter")
    return ManifestRow(
        symbol=symbol,
        fy_end=int(r["fy_end"]),
        doc_type=doc_type,
        url=(r.get("url") or "").strip(),
        basis=(r.get("basis") or "").strip(),
        sha256=(r.get("sha256") or "").strip().lower(),
        notes=(r.get("notes") or "").strip(),
        quarter=quarter,
        status=(r.get("status") or "").strip().lower(),
    )


def read_manifest(path: Optional[Path] = None, include_missing: bool = False) -> List[ManifestRow]:
    """
    Rows with a URL to download.  `include_missing=True` also returns rows that
    record a missing document (status not_held / not_found), for coverage reports.
    """
    src = Path(path) if path else config.MANIFEST_CSV
    rows: List[ManifestRow] = []
    if not src.exists():
        return rows
    with open(src, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if not any((v or "").strip() for v in r.values()):
                continue
            row = _row(r)
            if row.url or (include_missing and row.status in ("not_held", "not_found")):
                rows.append(row)
    return rows


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _looks_right(head: bytes, xbrl: bool) -> bool:
    if not xbrl:
        return head.startswith(b"%PDF-")
    h = head.lstrip(b"\xef\xbb\xbf \r\n\t").lower()
    return h.startswith(b"<?xml") or h.startswith(b"<xbrl") or b"<xbrli:xbrl" in h


def download(row: ManifestRow, reports_dir: Optional[Path] = None,
             force: bool = False, xbrl_dir: Optional[Path] = None) -> Path:
    """Download one manifest row (resumes by skipping files that already exist)."""
    import requests  # local import: only needed for downloading

    dest = row.target(Path(reports_dir) if reports_dir else config.REPORTS_DIR, xbrl_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not force:
        if row.sha256 and _sha256(dest) != row.sha256:
            raise ValueError(f"Checksum mismatch for existing file {dest}")
        return dest

    tmp = dest.with_suffix(".part")
    with requests.get(row.url, headers={"User-Agent": USER_AGENT},
                      timeout=TIMEOUT_SECONDS, stream=True) as resp:
        resp.raise_for_status()
        ctype = resp.headers.get("Content-Type", "")
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=1 << 16):
                fh.write(chunk)
    with open(tmp, "rb") as fh:
        if not _looks_right(fh.read(512), row.is_xbrl):
            tmp.unlink(missing_ok=True)
            raise ValueError(f"{row.url} did not return {'XBRL' if row.is_xbrl else 'a PDF'} "
                             f"(Content-Type {ctype!r})")
    if row.sha256 and _sha256(tmp) != row.sha256:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"Checksum mismatch for {row.url}")
    tmp.replace(dest)
    return dest


def download_all(rows: Iterable[ManifestRow], reports_dir: Optional[Path] = None,
                 symbols: Optional[set] = None, fy_range: Optional[tuple] = None,
                 doc_types: Optional[set] = None, force: bool = False,
                 xbrl_dir: Optional[Path] = None) -> dict:
    """Download filtered manifest rows; returns {'ok': [...], 'failed': [(row, err)]}."""
    ok, failed = [], []
    for row in rows:
        if symbols and row.symbol not in symbols:
            continue
        if not row.url:
            continue
        if fy_range and not (fy_range[0] <= row.fy_end <= fy_range[1]):
            continue
        if doc_types and row.doc_type not in doc_types:
            continue
        dest = row.target(Path(reports_dir) if reports_dir else config.REPORTS_DIR, xbrl_dir)
        existed = dest.exists()
        try:
            path = download(row, reports_dir, force=force, xbrl_dir=xbrl_dir)
            ok.append(path)
            print(f"  [{'skip' if existed and not force else ' ok '}] {row.symbol} "
                  f"{row.period.key} {row.doc_type} → {path.name}")
        except Exception as exc:  # noqa: BLE001 — report and continue
            failed.append((row, str(exc)))
            print(f"  [fail] {row.symbol} {row.period.key} {row.doc_type}: {exc}")
        if not (existed and not force):
            time.sleep(REQUEST_GAP_SECONDS)
    return {"ok": ok, "failed": failed}
