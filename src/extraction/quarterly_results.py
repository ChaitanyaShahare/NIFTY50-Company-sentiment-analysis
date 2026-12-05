"""
Quarterly results figures from the XBRL files companies file with NSE.

Since the quarter ended March 2025 results are filed as "Integrated Filing –
Financials"; earlier quarters under "Financial Results".  Each filing has a
plain XBRL instance (one per basis: consolidated / standalone) in one of four
taxonomies, told apart by the file-name prefix and the tags used:

    INDAS        corporate Ind AS (Schedule III Division II)
    BANKING      banks (Third Schedule to the Banking Regulation Act)
    NBFC_INDAS   NBFCs (Schedule III Division III)
    LI           life insurers (IRDAI formats; standalone only)

What a file holds:
- values in rupees (unit INR, `decimals` e.g. -5 or -7), ratios as pure numbers;
- contexts for the quarter (usually id "OneD"), the year to date ("FourD")
  and balance-sheet instants; contexts with a segment / scenario dimension are
  breakdowns (business segments, etc.) and are skipped;
- no prior-year column: growth comes from the filing for the same quarter a
  year earlier (see financials_store).

Nothing is guessed: a field with no tag in the file stays None, and numeric
tags the map does not know are listed under `unmapped` so the map can be
extended.  Reading uses only the standard library.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..common.fiscal import Period, quarter_of

CRORE = 1e7

# ── Field maps: field -> tag local names, tried in order ─────────────────────
# Money fields are converted to ₹ crore; *_pct and ratio fields are kept as printed (percent).

CORPORATE: Dict[str, Tuple[str, ...]] = {
    "revenue": ("RevenueFromOperations",),
    "other_income": ("OtherIncome",),
    "total_income": ("Income", "TotalIncome"),
    "finance_costs": ("FinanceCosts",),
    "depreciation": ("DepreciationDepletionAndAmortisationExpense", "DepreciationAndAmortisationExpense"),
    "total_expenses": ("Expenses", "TotalExpenses"),
    "exceptional_items": ("ExceptionalItemsBeforeTax", "ExceptionalItems"),
    "profit_before_tax": ("ProfitBeforeTax", "ProfitLossBeforeTax"),
    "tax": ("TaxExpense", "TotalTaxExpense", "IncomeTaxExpense"),
    "net_income": ("ProfitLossForPeriod", "ProfitLossForThePeriod"),
    "net_income_owners": ("ProfitOrLossAttributableToOwnersOfParent", "ProfitLossAttributableToOwnersOfParent"),
    "eps_basic": ("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                  "BasicEarningsLossPerShareFromContinuingOperations", "BasicEarningsPerShare"),
    "eps_diluted": ("DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                    "DilutedEarningsLossPerShareFromContinuingOperations", "DilutedEarningsPerShare"),
}

BANK: Dict[str, Tuple[str, ...]] = {
    "interest_earned": ("InterestEarned",),
    "interest_expended": ("InterestExpended",),
    "other_income": ("OtherIncome",),
    "revenue": ("Income", "TotalIncome"),          # banks' total income = interest earned + other income
    "operating_expenses": ("OperatingExpenses",),
    "operating_profit": ("OperatingProfitBeforeProvisionAndContingencies",),
    "provisions": ("ProvisionsOtherThanTaxAndContingencies",),
    "exceptional_items": ("ExceptionalItems",),
    "profit_before_tax": ("ProfitLossFromOrdinaryActivitiesBeforeTax", "ProfitBeforeTax"),
    "tax": ("TaxExpense",),
    "net_income": ("ProfitLossForThePeriod", "ProfitLossForPeriod"),
    # consolidated: after minority interest and share of associates
    "net_income_owners": ("ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates",),
    "gross_npa": ("GrossNonPerformingAssets",),
    "net_npa": ("NonPerformingAssets",),
    "gross_npa_pct": ("PercentageOfGrossNpa", "PercentageOfGrossNPA"),
    "net_npa_pct": ("PercentageOfNpa", "PercentageOfNetNpa", "PercentageOfNetNPA"),
    "cet1_pct": ("CET1Ratio", "CommonEquityTier1Ratio"),
    "at1_pct": ("AdditionalTier1Ratio",),
    "return_on_assets_pct": ("ReturnOnAssets",),
    "eps_basic": ("BasicEarningsPerShareBeforeExtraordinaryItems", "BasicEarningsLossPerShare"),
}

NBFC: Dict[str, Tuple[str, ...]] = {
    "interest_income": ("InterestEarned", "InterestIncome"),
    "fees_income": ("FeesAndCommissionIncome",),
    "revenue": ("RevenueFromOperations",),
    "other_income": ("OtherIncome",),
    "total_income": ("Income", "TotalIncome"),
    "finance_costs": ("FinanceCosts",),
    "impairment": ("ImpairmentOnFinancialInstruments",),
    "depreciation": ("DepreciationDepletionAndAmortisationExpense",),
    "total_expenses": ("Expenses", "TotalExpenses"),
    "exceptional_items": ("ExceptionalItemsBeforeTax",),
    "profit_before_tax": ("ProfitBeforeTax",),
    "tax": ("TaxExpense",),
    "net_income": ("ProfitLossForPeriod",),
    "net_income_owners": ("ProfitOrLossAttributableToOwnersOfParent",),
    "eps_basic": ("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                  "BasicEarningsLossPerShareFromContinuingOperations"),
}

INSURER: Dict[str, Tuple[str, ...]] = {          # life insurers (IRDAI L-1 / L-2 formats)
    "gross_premium": ("GrossPremiumIncome",),
    "first_year_premium": ("IncomeFirstYearPremium",),
    "renewal_premium": ("IncomeRenewalPremium",),
    "single_premium": ("IncomeSinglePremium",),
    "net_premium": ("NetPremiumIncome",),
    "revenue": ("Income", "TotalIncomeUnderPolicyholdersAccount"),   # policyholders' account total income
    "investment_income": ("IncomeFromInvestmentsNet", "InvestmentIncome"),
    "profit_before_tax": ("ProfitLossBeforeTax", "ProfitBeforeTax"),
    "tax": ("ProvisionsForTaxes", "ProvisionsForTax", "TaxExpense"),
    "net_income": ("ProfitLossAfterTaxAndExtraordinaryItems", "ProfitLossAfterTaxBeforeExtraordinaryItems",
                   "ProfitLossAfterTax"),
    "solvency_ratio": ("SolvencyRatio",),
    "persistency_13m_pct": ("PersistencyRatio13ThMonth",),
    "persistency_61m_pct": ("PersistencyRatio61ThMonth",),
    "expenses_of_management_pct": ("ExpensesOfManagementRatio",),
    "eps_basic": ("BasicAndDilutedEPSBeforeExtraordinaryItemsNetOfTaxExpenseForThePeriodNotToBeAnnualized",
                  "BasicEarningsPerShare", "BasicEarningsLossPerShare"),
}

TAXONOMY_MAPS = {"corporate": CORPORATE, "bank": BANK, "nbfc": NBFC, "insurer": INSURER}
# Ratios are filed as fractions (0.0111 for 1.11%) and stored as percent; zero means not reported
# (the consolidated bank file carries 0 for the standalone-only asset-quality and capital ratios).
RATIO_PCT = {"gross_npa_pct", "net_npa_pct", "cet1_pct", "at1_pct", "return_on_assets_pct",
             "persistency_13m_pct", "persistency_61m_pct", "expenses_of_management_pct"}
NON_MONEY = {"eps_basic", "eps_diluted", "solvency_ratio"} | RATIO_PCT
# Facts that describe the filing rather than a figure
_META_TAGS = {"NatureOfReportStandaloneConsolidated", "DateOfStartOfReportingPeriod", "DateOfEndOfReportingPeriod",
              "WhetherResultsAreAuditedOrUnaudited", "ScripCode", "Symbol", "NameOfTheCompany"}


_BANK_TAGS = {"InterestExpended", "OperatingProfitBeforeProvisionAndContingencies"}
_INSURER_TAGS = {"GrossPremiumIncome", "NetPremiumIncome", "TotalIncomeUnderPolicyholdersAccount"}
_NBFC_TAGS = {"ImpairmentOnFinancialInstruments", "FeesAndCommissionIncome"}


def taxonomy_of(file_name: str, tags: Optional[set] = None) -> str:
    """
    'corporate', 'bank', 'nbfc' or 'insurer', from NSE's file-name prefix (INDAS_, BANKING_, NBFC_INDAS_, LI_,
    optionally after INTEGRATED_FILING_) or, for renamed files, from the tags used.
    """
    n = Path(file_name).name.upper()
    n = n[len("INTEGRATED_FILING_"):] if n.startswith("INTEGRATED_FILING_") else n
    for prefix, tax in (("NBFC", "nbfc"), ("BANKING", "bank"), ("LI_", "insurer"), ("INDAS", "corporate")):
        if n.startswith(prefix):
            return tax
    tags = tags or set()
    if tags & _BANK_TAGS:
        return "bank"
    if tags & _INSURER_TAGS:
        return "insurer"
    if tags & _NBFC_TAGS:
        return "nbfc"
    return "corporate"


@dataclass
class Context:
    id: str
    start: Optional[date]
    end: Optional[date]          # end date, or the instant
    instant: bool
    dimensional: bool

    @property
    def days(self) -> Optional[int]:
        return (self.end - self.start).days + 1 if self.start and self.end else None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _date(s: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat((s or "").strip()[:10])
    except ValueError:
        return None


def _contexts(root: ET.Element) -> Dict[str, Context]:
    out = {}
    for el in root.iter():
        if _local(el.tag) != "context":
            continue
        cid = el.get("id")
        start = end = None
        instant = False
        dimensional = False
        for sub in el.iter():
            name = _local(sub.tag)
            if name == "startDate":
                start = _date(sub.text)
            elif name == "endDate":
                end = _date(sub.text)
            elif name == "instant":
                end, instant = _date(sub.text), True
            elif name in ("explicitMember", "typedMember"):
                dimensional = True
        out[cid] = Context(cid, start, end, instant, dimensional)
    return out


def _value(el: ET.Element) -> Optional[float]:
    txt = (el.text or "").strip()
    if not txt or el.get("{http://www.w3.org/2001/XMLSchema-instance}nil") == "true":
        return None
    try:
        return float(txt)
    except ValueError:
        return None


def quarter_context(contexts: Dict[str, Context]) -> Optional[Context]:
    """The non-dimensional duration context of about three months ending latest ("OneD" in NSE files)."""
    cands = [c for c in contexts.values() if not c.instant and not c.dimensional and c.days and 80 <= c.days <= 100]
    if not cands:
        return None
    latest = max(c.end for c in cands)
    cands = [c for c in cands if c.end == latest]
    return next((c for c in cands if c.id == "OneD"), cands[0])


def parse_xbrl(path: Path, template: Optional[str] = None) -> Dict:
    """
    template: the company's statement template (corporate / bank / nbfc / insurer) from config; when None
    the taxonomy is worked out from the file.
    Figures for the quarter from one XBRL instance:
    {file, taxonomy, basis, period, quarter_start, quarter_end, unit, fields: {field: value}, tags: {field: tag},
     unmapped: [tag, ...], audited}
    Money fields in ₹ crore (rounded to 2 decimals); percentages and EPS as filed.
    """
    path = Path(path)
    root = ET.parse(path).getroot()
    contexts = _contexts(root)
    q = quarter_context(contexts)
    facts: Dict[str, float] = {}
    meta: Dict[str, str] = {}
    for el in root:
        cref = el.get("contextRef")
        if not cref:
            continue
        name = _local(el.tag)
        if name in _META_TAGS:
            meta.setdefault(name, (el.text or "").strip())
            continue
        if q is None or cref != q.id:
            continue
        v = _value(el)
        if v is not None:
            facts.setdefault(name, v)
    taxonomy = template if template in TAXONOMY_MAPS else taxonomy_of(path.name, set(facts))
    fmap = TAXONOMY_MAPS[taxonomy]
    fields: Dict[str, Optional[float]] = {}
    tags: Dict[str, str] = {}
    used = set()
    for field, names in fmap.items():
        tag = next((n for n in names if n in facts), None)
        if tag is None:
            fields[field] = None
            continue
        v = facts[tag]
        if field in RATIO_PCT:
            fields[field] = round(v * 100, 2) if v else None
        elif field == "solvency_ratio":
            # IRDAI's minimum is 1.5 (150%); insurers file it as a fraction of 100 (0.0196 for 1.96)
            fields[field] = (round(v * 100, 2) if v < 0.5 else round(v, 2)) if v else None
        else:
            fields[field] = round(v, 4) if field in NON_MONEY else round(v / CRORE, 2)
        tags[field] = tag
        used.add(tag)
    if taxonomy == "insurer":
        # Insurer filings before FY2027 put ratios in as hundredths of the fraction (persistency 0.0087 for 87%);
        # no insurer ratio here is plausibly under 1.5%, so such values are scaled up once more
        for f in ("persistency_13m_pct", "persistency_61m_pct", "expenses_of_management_pct"):
            if fields.get(f) is not None and 0 < fields[f] < 1.5:
                fields[f] = round(fields[f] * 100, 2)
    nature = (meta.get("NatureOfReportStandaloneConsolidated") or "").lower()
    basis = "consolidated" if nature.startswith("consolidated") else "standalone" if nature else None
    return {
        "file": path.name,
        "taxonomy": taxonomy,
        "basis": basis,
        "period": quarter_of(q.end).key if q else None,
        "quarter_start": q.start.isoformat() if q else None,
        "quarter_end": q.end.isoformat() if q else None,
        "unit": "₹ crore",
        "audited": meta.get("WhetherResultsAreAuditedOrUnaudited") or None,
        "fields": fields,
        "tags": tags,
        "unmapped": sorted(t for t in facts if t not in used),
    }
