"""
Operational KPI extractor — sector packs.

Each NIFTY 50 constituent is assigned a `kpi_pack` in config/nifty50.csv.  A
pack is a list of KPIs, each with a unit and one or more regexes whose first
group captures the current-year value.  Packs are searched in the narrative
sections (MD&A, Board's Report, business overview, BRSR) where Indian
companies report operating metrics.

Values are returned as {kpi_name: float | None}; units come from
get_kpi_units().  Monetary KPIs are normalised to ₹ crore.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from .. import config
from ..common.units import BASE_UNIT, canonical_unit, convert, parse_number

_NUM = r"([\d,]+(?:\.\d+)?)"
_GAP = r"[^\d₹%\n]{0,60}?"          # filler between label and value (no digits)
_AMT = rf"(?:₹|Rs\.?|INR)\s*{_NUM}\s*(lakh\s+crores?|crores?|cr\.?|billion|bn)"

# kpi: (unit, [patterns])  — unit "pct" | "crore" | "count" | "mn_tonnes" | "mw" | ...
Pack = Dict[str, Tuple[str, List[str]]]

PACKS: Dict[str, Pack] = {
    "bank": {
        "gross_npa_pct": ("pct", [rf"gross\s+(?:npa|non[- ]performing\s+assets?)s?(?:\s+ratio)?{_GAP}{_NUM}\s*%"]),
        "net_npa_pct": ("pct", [rf"net\s+(?:npa|non[- ]performing\s+assets?)s?(?:\s+ratio)?{_GAP}{_NUM}\s*%"]),
        "capital_adequacy_ratio_pct": ("pct", [
            rf"capital\s+(?:to\s+risk[- ]weighted\s+assets\s+ratio|adequacy\s+ratio)(?:\s*\(CRAR\))?{_GAP}{_NUM}\s*%",
            rf"\bCRAR\b{_GAP}{_NUM}\s*%"]),
        "casa_ratio_pct": ("pct", [rf"\bCASA\b(?:\s+ratio|\s+deposits)?{_GAP}{_NUM}\s*%"]),
        "nim_pct": ("pct", [rf"net\s+interest\s+margin(?:\s*\(NIM\))?{_GAP}{_NUM}\s*%"]),
        "branches": ("count", [rf"{_NUM}\s+branches"]),
    },
    "nbfc": {
        "aum": ("crore", [rf"(?:assets\s+under\s+management|\bAUM\b){_GAP}{_AMT}"]),
        "gross_stage3_pct": ("pct", [rf"gross\s+(?:stage\s*(?:3|iii)|npa){_GAP}{_NUM}\s*%"]),
        "net_stage3_pct": ("pct", [rf"net\s+(?:stage\s*(?:3|iii)|npa){_GAP}{_NUM}\s*%"]),
        "capital_adequacy_ratio_pct": ("pct", [
            rf"capital\s+(?:to\s+risk[- ]weighted\s+assets\s+ratio|adequacy\s+ratio){_GAP}{_NUM}\s*%",
            rf"\bCRAR\b{_GAP}{_NUM}\s*%"]),
        "customers_mn": ("mn", [rf"customer\s+franchise{_GAP}{_NUM}\s*(?:million|mn)",
                                rf"{_NUM}\s*(?:million|mn)\s+customers"]),
    },
    "insurer": {
        "vnb": ("crore", [rf"value\s+of\s+new\s+business(?:\s*\(VNB\))?{_GAP}{_AMT}"]),
        "vnb_margin_pct": ("pct", [rf"(?:VNB|new\s+business)\s+margin{_GAP}{_NUM}\s*%"]),
        "embedded_value": ("crore", [rf"embedded\s+value(?:\s*\((?:I?EV)\))?{_GAP}{_AMT}"]),
        "solvency_ratio": ("times", [rf"solvency\s+ratio{_GAP}{_NUM}\s*(?:x|times)?",
                                     rf"solvency\s+ratio{_GAP}{_NUM}\s*%"]),
        "persistency_13m_pct": ("pct", [rf"13(?:th)?[- ]month(?:\s+persistency)?{_GAP}{_NUM}\s*%"]),
        "gross_written_premium": ("crore", [rf"gross\s+written\s+premium(?:\s*\(GWP\))?{_GAP}{_AMT}"]),
    },
    "it": {
        "employees": ("count", [rf"(?:total\s+)?(?:headcount|employees?\s+(?:strength|count)|workforce){_GAP}{_NUM}"]),
        "attrition_pct": ("pct", [rf"attrition(?:\s+rate)?{_GAP}{_NUM}\s*%"]),
        "deal_tcv_usd_bn": ("usd_bn", [rf"(?:total\s+contract\s+value|TCV){_GAP}(?:US\$|USD|\$)\s*{_NUM}\s*(?:billion|bn)"]),
        "active_clients_100m": ("count", [rf"{_NUM}\s+clients?\s+(?:with\s+)?(?:over|above|more\s+than)\s+(?:US\$|USD|\$)\s*100\s*(?:million|mn)"]),
    },
    "telecom": {
        "arpu_inr": ("inr", [rf"\bARPU\b{_GAP}(?:₹|Rs\.?|INR)\s*{_NUM}"]),
        "customers_mn": ("mn", [rf"customer\s+base{_GAP}{_NUM}\s*(?:million|mn)", rf"{_NUM}\s*(?:million|mn)\s+customers"]),
        "data_usage_gb": ("gb", [rf"data\s+usage(?:\s+per\s+(?:user|customer))?{_GAP}{_NUM}\s*GB"]),
    },
    "auto": {
        "sales_volume_units": ("count", [rf"(?:total\s+)?(?:sales\s+volume|vehicles\s+sold|units\s+sold){_GAP}{_NUM}"]),
        "domestic_market_share_pct": ("pct", [rf"(?:domestic\s+)?market\s+share{_GAP}{_NUM}\s*%"]),
        "exports_units": ("count", [rf"exports?{_GAP}{_NUM}\s+(?:units|vehicles)"]),
    },
    "fmcg": {
        "underlying_volume_growth_pct": ("pct", [rf"(?:underlying\s+)?volume\s+growth{_GAP}{_NUM}\s*%"]),
        "distribution_outlets_mn": ("mn", [rf"{_NUM}\s*(?:million|mn|lakh)\s+(?:retail\s+)?outlets"]),
    },
    "cement": {
        "capacity_mtpa": ("mtpa", [rf"(?:installed|total|grey\s+cement)\s+capacity{_GAP}{_NUM}\s*(?:MTPA|mtpa|million\s+tonnes)"]),
        "sales_volume_mt": ("mn_tonnes", [rf"(?:sales\s+volume|volumes?\s+sold){_GAP}{_NUM}\s*(?:MT|million\s+tonnes)"]),
        "capacity_utilisation_pct": ("pct", [rf"capacity\s+utili[sz]ation{_GAP}{_NUM}\s*%"]),
    },
    "power": {
        "installed_capacity_mw": ("mw", [rf"installed\s+capacity{_GAP}{_NUM}\s*MW"]),
        "plant_load_factor_pct": ("pct", [rf"(?:plant\s+load\s+factor|\bPLF\b){_GAP}{_NUM}\s*%"]),
        "transmission_ckm": ("ckm", [rf"{_NUM}\s*(?:circuit\s+km|ckm)"]),
        "availability_pct": ("pct", [rf"(?:transmission\s+system\s+)?availability{_GAP}{_NUM}\s*%"]),
    },
    "oil_gas": {
        "crude_throughput_mmt": ("mmt", [rf"(?:crude\s+(?:throughput|processed)){_GAP}{_NUM}\s*(?:MMT|million\s+(?:metric\s+)?tonnes)"]),
        "production_mmtoe": ("mmtoe", [rf"(?:total\s+)?production{_GAP}{_NUM}\s*(?:MMtoe|MMTOE)"]),
        "grm_usd_bbl": ("usd_bbl", [rf"(?:gross\s+refining\s+margin|\bGRM\b){_GAP}(?:US\$|\$)\s*{_NUM}"]),
        "coal_production_mt": ("mn_tonnes", [rf"coal\s+production{_GAP}{_NUM}\s*(?:MT|million\s+tonnes)"]),
    },
    "metals": {
        "crude_steel_production_mt": ("mn_tonnes", [rf"crude\s+steel\s+production{_GAP}{_NUM}\s*(?:MnT|MT|million\s+tonnes)"]),
        "deliveries_mt": ("mn_tonnes", [rf"deliveries{_GAP}{_NUM}\s*(?:MnT|MT|million\s+tonnes)"]),
        "ebitda_per_tonne_inr": ("inr", [rf"EBITDA\s+per\s+tonne{_GAP}(?:₹|Rs\.?)\s*{_NUM}"]),
    },
    "pharma": {
        "rd_spend_pct_revenue": ("pct", [rf"R\s*&\s*D\s+(?:expenditure|investment|spend){_GAP}{_NUM}\s*%\s+of"]),
        "anda_pending": ("count", [rf"{_NUM}\s+ANDAs?\s+(?:pending|awaiting)"]),
        "us_revenue_share_pct": ("pct", [rf"(?:US|North\s+America)\s+(?:formulations|business){_GAP}{_NUM}\s*%"]),
    },
    "hospitals": {
        "bed_count": ("count", [rf"{_NUM}\s+(?:operational\s+|census\s+)?beds"]),
        "occupancy_pct": ("pct", [rf"occupancy{_GAP}{_NUM}\s*%"]),
        "arpob_inr": ("inr", [rf"\bARPOB\b{_GAP}(?:₹|Rs\.?)\s*{_NUM}"]),
    },
    "consumer": {
        "store_count": ("count", [rf"{_NUM}\s+stores", rf"store\s+count{_GAP}{_NUM}"]),
        "retail_area_mn_sqft": ("mn_sqft", [rf"{_NUM}\s*(?:million|mn|lakh)\s+sq\.?\s*f(?:ee)?t"]),
        "gov_inr_crore": ("crore", [rf"(?:gross\s+order\s+value|\bGOV\b){_GAP}{_AMT}"]),
    },
    "capital_goods": {
        "order_inflow": ("crore", [rf"order\s+inflows?{_GAP}{_AMT}"]),
        "order_book": ("crore", [rf"order\s+(?:book|backlog){_GAP}{_AMT}"]),
    },
    "transport": {
        "cargo_volume_mmt": ("mmt", [rf"cargo\s+(?:volumes?|handled){_GAP}{_NUM}\s*(?:MMT|million\s+(?:metric\s+)?tonnes)"]),
        "passengers_mn": ("mn", [rf"{_NUM}\s*(?:million|mn)\s+passengers", rf"passengers?\s+carried{_GAP}{_NUM}\s*(?:million|mn)"]),
        "fleet_size": ("count", [rf"fleet(?:\s+size)?\s+of\s+{_NUM}", rf"{_NUM}\s+aircraft"]),
        "load_factor_pct": ("pct", [rf"load\s+factor{_GAP}{_NUM}\s*%"]),
    },
    "capital_markets": {
        "unique_investors_cr": ("crore_count", [rf"{_NUM}\s*crore\s+(?:unique\s+)?(?:registered\s+)?investors"]),
        "equity_derivatives_adtv": ("crore", [rf"(?:average\s+daily\s+(?:turnover|premium)){_GAP}{_AMT}"]),
    },
    "diversified": {
        "order_book": ("crore", [rf"order\s+(?:book|backlog){_GAP}{_AMT}"]),
    },
}

SEARCH_SECTIONS = ("mda", "directors_report", "business_overview", "strategy", "brsr", "preamble")

# KPIs mirrored onto CompanyYearRecord fields of the same name
RECORD_FIELDS = {
    "gross_npa_pct", "net_npa_pct", "capital_adequacy_ratio_pct", "casa_ratio_pct", "nim_pct",
    "aum", "gross_stage3_pct", "net_stage3_pct", "vnb", "vnb_margin_pct", "embedded_value",
    "solvency_ratio", "persistency_13m_pct", "gross_written_premium",
}


def _pack_for(company: str) -> Pack:
    c = config.get_company(company)
    return PACKS.get(c.kpi_pack if c else "", {})


def get_kpi_units(company: str) -> Dict[str, str]:
    return {k: unit for k, (unit, _) in _pack_for(company).items()}


def _value(m: re.Match, unit: str) -> Optional[float]:
    v = parse_number(m.group(1))
    if v is None:
        return None
    if unit == "crore" and m.lastindex and m.lastindex >= 2:
        u = (m.group(2) or "").lower()
        if u.startswith("lakh"):
            return v * 1e5
        cu = canonical_unit(u.split()[0].rstrip(".")) if u else None
        return convert(v, cu, BASE_UNIT) if cu else v
    if unit == "times" and "%" in m.group(0):
        return v / 100.0
    return v


def extract_kpis(sections: Dict[str, str], company: str, year: int) -> Dict[str, Optional[float]]:
    """Return {kpi: value} for the company's sector pack (first match per KPI)."""
    pack = _pack_for(company)
    if not pack:
        return {}
    text = "\n".join(sections.get(s, "") for s in SEARCH_SECTIONS if sections.get(s))
    flat = re.sub(r"\s+", " ", text)
    out: Dict[str, Optional[float]] = {}
    for kpi, (unit, patterns) in pack.items():
        val = None
        for p in patterns:
            m = re.search(p, flat, re.IGNORECASE)
            if m:
                val = _value(m, unit)
                if val is not None:
                    break
        if unit == "pct" and val is not None and not (0 <= val <= 100):
            val = None
        out[kpi] = round(val, 4) if val is not None else None
    return out


def apply_kpis_to_record(kpis: Dict[str, Optional[float]], record) -> None:
    """Copy sector KPIs that have a dedicated record field (e.g. GNPA %) onto the record."""
    for k, v in kpis.items():
        if v is not None and k in RECORD_FIELDS and getattr(record, k, None) is None:
            setattr(record, k, v)
            record.set_source(k, "narrative", "kpi-regex", "medium")
