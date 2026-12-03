"""
Record schema for one company × one fiscal year.

All monetary values are in **₹ crore** (currency="INR", unit="crores") after
extraction; the unit actually declared in the filing is kept in
`reported_unit`.  Per-share values (EPS) are in rupees.  Ratios are in %.

Field ↔ Ind AS / Schedule III line item (corporate template):
    revenue                    Revenue from operations
    other_income               Other income
    total_income               Total income
    cost_of_revenue            Cost of materials consumed + purchases of stock-in-trade
                               + changes in inventories (derived)
    employee_benefits_expense  Employee benefits expense
    interest_expense           Finance costs
    depreciation_amortization  Depreciation and amortisation expense
    profit_before_exceptional  Profit before exceptional items and tax
    exceptional_items          Exceptional items (sign as reported: negative = charge)
    profit_before_tax          Profit before tax
    tax_expense                Total tax expense
    net_income                 Profit for the year (PAT, incl. non-controlling interests)
    net_income_owners          Profit attributable to owners of the parent
    total_comprehensive_income Total comprehensive income for the year
    operating_income           EBIT excl. other income (derived)
    ebitda                     EBIT + D&A (derived unless reported)
    equity_share_capital       Equity share capital
    other_equity               Other equity
    total_equity               Total equity
    short_term_debt / long_term_debt / total_debt   Current / non-current / total borrowings
Banks, NBFCs and insurers use the template-specific fields further below.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from ..common.fiscal import Period

# ── Business event types ──────────────────────────────────────────────────────

EVENT_TYPES = [
    # Generic corporate events
    "revenue_change",
    "profit_change",
    "acquisition",
    "divestiture",
    "restructuring",
    "product_launch",
    "market_expansion",
    "cost_pressure",
    "debt_change",
    "regulatory_issue",
    "macroeconomic_impact",
    "strategic_shift",
    # India-specific governance / regulatory signals
    "sebi_action",
    "promoter_pledge",
    "related_party",
    "contingent_liability",
    "tax_dispute",
    "insolvency_proceeding",
    "rating_action",
    "auditor_qualification",
    "board_kmp_change",
    "exceptional_item",
    "restatement",
    "scheme_of_arrangement",
    "other",
]

INDIA_SIGNAL_TYPES = EVENT_TYPES[EVENT_TYPES.index("sebi_action"):EVENT_TYPES.index("other")]

# ── Risk theme vocabulary ─────────────────────────────────────────────────────

RISK_THEMES = [
    "competition",
    "regulatory",
    "macroeconomic",
    "interest_rate",
    "asset_quality",
    "supply_chain",
    "commodity_prices",
    "cybersecurity",
    "geopolitical",
    "currency",
    "liquidity",
    "operational",
    "legal",
    "tax",
    "governance",
    "reputational",
    "technology",
    "climate",
    "labour",
]


@dataclass
class BusinessEvent:
    """A significant business event extracted from qualitative sections."""
    event_type: str        # one of EVENT_TYPES
    description: str       # 1-2 sentence description (no personal names)
    section: str           # source section name
    sentiment: str         # "positive" | "negative" | "neutral"
    financial_links: List[str] = field(default_factory=list)  # metric names affected


@dataclass
class IndiaSignal:
    """
    A governance / regulatory signal specific to Indian listed companies.
    `evidence` is a verbatim quote (names redacted) from the filing.
    """
    signal_type: str                     # one of INDIA_SIGNAL_TYPES
    description: str                     # short, role-only summary
    evidence: str                        # quoted sentence(s) from the filing
    section: str                         # section the quote came from
    page: Optional[int] = None
    amount_cr: Optional[float] = None    # ₹ crore when the signal carries an amount
    value_pct: Optional[float] = None    # % when the signal carries a ratio (e.g. pledge %)
    direction: str = ""                  # e.g. "upgrade" | "downgrade" | "increase" | "decrease"
    severity: str = "medium"             # "low" | "medium" | "high"
    agency: str = ""                     # rating agency / regulator / tribunal, when relevant


# Monetary fields (₹ crore).  Used for unit normalisation and the knowledge base.
MONEY_FIELDS = [
    # Income statement
    "revenue", "other_income", "total_income", "cost_of_revenue", "gross_profit",
    "employee_benefits_expense", "operating_income", "ebitda",
    "interest_expense", "depreciation_amortization",
    "profit_before_exceptional", "exceptional_items", "profit_before_tax", "tax_expense",
    "net_income", "net_income_owners", "total_comprehensive_income",
    "rd_expense", "sga_expense",
    # Balance sheet
    "total_assets", "total_liabilities", "total_equity", "equity_share_capital",
    "other_equity", "non_controlling_interest", "cash_and_equivalents",
    "short_term_debt", "long_term_debt", "total_debt", "contingent_liabilities",
    # Cash flow
    "operating_cash_flow", "investing_cash_flow", "financing_cash_flow",
    "capex", "free_cash_flow",
    # Banks / NBFCs
    "interest_earned", "interest_expended", "net_interest_income", "operating_expenses",
    "operating_profit", "provisions_contingencies", "impairment_on_financial_instruments",
    "advances", "deposits", "aum",
    # Insurers
    "gross_written_premium", "net_premium", "vnb", "embedded_value",
]

RATIO_FIELDS = [
    "gross_margin_pct", "operating_margin_pct", "net_margin_pct",
    "gross_npa_pct", "net_npa_pct", "capital_adequacy_ratio_pct", "casa_ratio_pct",
    "nim_pct", "gross_stage3_pct", "net_stage3_pct",
    "solvency_ratio", "vnb_margin_pct", "persistency_13m_pct",
    "promoter_pledge_pct",
]

PER_SHARE_FIELDS = ["eps_basic", "eps_diluted"]

NUMERIC_FIELDS = MONEY_FIELDS + PER_SHARE_FIELDS + RATIO_FIELDS


@dataclass
class CompanyYearRecord:
    """Full extraction record for one company (NSE symbol) × one fiscal year."""

    # ── Identity ──────────────────────────────────────────────────────────────
    company: str                         # NSE symbol, e.g. "RELIANCE"
    year: int                            # fiscal END year: 2025 = FY2024-25
    fy_label: str = ""                   # "FY2024-25"
    statement_template: str = "corporate"   # corporate | bank | nbfc | insurer
    basis: str = "consolidated"          # consolidated | standalone
    currency: str = "INR"
    unit: str = "crores"                 # unit of the stored values (always crores after normalisation)
    reported_unit: str = ""              # unit declared in the filing (crores | lakhs | millions | thousands)
    processed_at: str = ""
    extraction_method: str = "regex"     # regex | llm | mixed

    # ── Income statement ──────────────────────────────────────────────────────
    revenue: Optional[float] = None
    other_income: Optional[float] = None
    total_income: Optional[float] = None
    cost_of_revenue: Optional[float] = None
    gross_profit: Optional[float] = None
    employee_benefits_expense: Optional[float] = None
    operating_income: Optional[float] = None
    ebitda: Optional[float] = None
    interest_expense: Optional[float] = None          # Finance costs
    depreciation_amortization: Optional[float] = None
    profit_before_exceptional: Optional[float] = None
    exceptional_items: Optional[float] = None
    profit_before_tax: Optional[float] = None
    tax_expense: Optional[float] = None
    net_income: Optional[float] = None                # PAT
    net_income_owners: Optional[float] = None
    total_comprehensive_income: Optional[float] = None
    rd_expense: Optional[float] = None
    sga_expense: Optional[float] = None
    eps_basic: Optional[float] = None                 # ₹ per share
    eps_diluted: Optional[float] = None               # ₹ per share

    # ── Balance sheet ─────────────────────────────────────────────────────────
    total_assets: Optional[float] = None
    total_liabilities: Optional[float] = None
    total_equity: Optional[float] = None
    equity_share_capital: Optional[float] = None
    other_equity: Optional[float] = None
    non_controlling_interest: Optional[float] = None
    cash_and_equivalents: Optional[float] = None
    short_term_debt: Optional[float] = None
    long_term_debt: Optional[float] = None
    total_debt: Optional[float] = None
    contingent_liabilities: Optional[float] = None

    # ── Cash flow ─────────────────────────────────────────────────────────────
    operating_cash_flow: Optional[float] = None
    investing_cash_flow: Optional[float] = None
    financing_cash_flow: Optional[float] = None
    capex: Optional[float] = None             # always positive (absolute value)
    free_cash_flow: Optional[float] = None    # derived: OCF − capex

    # ── Banks / NBFCs ─────────────────────────────────────────────────────────
    interest_earned: Optional[float] = None
    interest_expended: Optional[float] = None
    net_interest_income: Optional[float] = None
    operating_expenses: Optional[float] = None
    operating_profit: Optional[float] = None           # pre-provision operating profit
    provisions_contingencies: Optional[float] = None
    impairment_on_financial_instruments: Optional[float] = None
    advances: Optional[float] = None
    deposits: Optional[float] = None
    aum: Optional[float] = None
    gross_npa_pct: Optional[float] = None
    net_npa_pct: Optional[float] = None
    capital_adequacy_ratio_pct: Optional[float] = None
    casa_ratio_pct: Optional[float] = None
    nim_pct: Optional[float] = None
    gross_stage3_pct: Optional[float] = None
    net_stage3_pct: Optional[float] = None

    # ── Insurers ──────────────────────────────────────────────────────────────
    gross_written_premium: Optional[float] = None
    net_premium: Optional[float] = None
    vnb: Optional[float] = None
    vnb_margin_pct: Optional[float] = None
    embedded_value: Optional[float] = None
    solvency_ratio: Optional[float] = None             # times (e.g. 1.96)
    persistency_13m_pct: Optional[float] = None

    # ── Governance ────────────────────────────────────────────────────────────
    promoter_pledge_pct: Optional[float] = None

    # ── Derived ratios (%) ────────────────────────────────────────────────────
    gross_margin_pct: Optional[float] = None
    operating_margin_pct: Optional[float] = None
    net_margin_pct: Optional[float] = None

    # ── Standalone figures (secondary basis), {metric: ₹ crore} ──────────────
    standalone: Dict[str, float] = field(default_factory=dict)

    # ── Qualitative context ──────────────────────────────────────────────────
    section_summaries: Dict[str, str] = field(default_factory=dict)
    key_events: List[BusinessEvent] = field(default_factory=list)
    india_signals: List[IndiaSignal] = field(default_factory=list)
    risk_themes: List[str] = field(default_factory=list)
    strategic_priorities: List[str] = field(default_factory=list)

    # ── Operational KPIs (sector packs, see kpi_extractor) ────────────────────
    operational_kpis: Dict[str, object] = field(default_factory=dict)

    # ── NLP context (spaCy + FinBERT + Sentence-BERT) ────────────────────────
    nlp_entities: Dict[str, Dict] = field(default_factory=dict)
    nlp_sentiment: Dict[str, object] = field(default_factory=dict)
    nlp_evidence: List[Dict] = field(default_factory=list)

    # ── Quality tracking ──────────────────────────────────────────────────────
    source_map: Dict[str, Dict] = field(default_factory=dict)
    missing_values: List[str] = field(default_factory=list)
    validation_flags: List[str] = field(default_factory=list)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def set_source(self, metric: str, source: str, method: str, confidence: str):
        self.source_map[metric] = {"source": source, "method": method, "confidence": confidence}

    def _derive(self, name: str, value: Optional[float], confidence: str = "medium"):
        if getattr(self, name) is None and value is not None:
            setattr(self, name, round(value, 2))
            self.set_source(name, "derived", "derived", confidence)

    def compute_derived(self):
        """Fill derived metrics after extraction (never overwrites extracted values)."""
        if not self.fy_label and self.year:
            from ..common.fiscal import fy_label
            self.fy_label = fy_label(int(self.year))
        t = self.statement_template

        if t == "bank":
            if self.interest_earned is not None and self.interest_expended is not None:
                self._derive("net_interest_income", self.interest_earned - self.interest_expended, "high")
            if self.interest_earned is not None and self.other_income is not None:
                self._derive("revenue", self.interest_earned + self.other_income, "high")
            if None not in (self.net_interest_income, self.other_income, self.operating_expenses):
                self._derive("operating_profit",
                             self.net_interest_income + self.other_income - self.operating_expenses)
        else:
            # EBIT excluding other income = PBT before exceptional + finance costs − other income
            pbe = self.profit_before_exceptional
            if pbe is None and self.profit_before_tax is not None:
                pbe = self.profit_before_tax - (self.exceptional_items or 0.0)
            if pbe is not None and self.interest_expense is not None:
                self._derive("operating_income", pbe + self.interest_expense - (self.other_income or 0.0))
            if self.operating_income is not None and self.depreciation_amortization is not None:
                self._derive("ebitda", self.operating_income + self.depreciation_amortization)
            if self.revenue is not None and self.cost_of_revenue is not None:
                gp = self.revenue - self.cost_of_revenue
                if gp <= self.revenue:
                    self._derive("gross_profit", gp, "high")

        if self.total_debt is None and (self.short_term_debt is not None or self.long_term_debt is not None):
            self._derive("total_debt", (self.short_term_debt or 0.0) + (self.long_term_debt or 0.0))
        if self.total_liabilities is None and self.total_assets is not None and self.total_equity is not None:
            self._derive("total_liabilities", self.total_assets - self.total_equity)
        if self.operating_cash_flow is not None and self.capex is not None:
            self.free_cash_flow = round(self.operating_cash_flow - self.capex, 2)

        if self.revenue:
            def _margin(num):
                return round(num / self.revenue * 100, 2) if num is not None else None
            self.gross_margin_pct = _margin(self.gross_profit)
            self.operating_margin_pct = _margin(self.operating_income)
            self.net_margin_pct = _margin(self.net_income)

    def core_metrics(self) -> List[str]:
        if self.statement_template == "bank":
            return ["interest_earned", "interest_expended", "net_income", "total_assets",
                    "advances", "deposits", "total_equity"]
        if self.statement_template == "insurer":
            return ["net_premium", "net_income", "total_assets", "total_equity"]
        if self.statement_template == "nbfc":
            return ["revenue", "interest_expense", "net_income", "total_assets",
                    "total_equity", "total_debt", "operating_cash_flow"]
        return ["revenue", "operating_income", "net_income", "profit_before_tax",
                "total_assets", "total_equity", "cash_and_equivalents", "total_debt",
                "operating_cash_flow", "capex"]

    def flag_missing(self):
        """Populate missing_values with the template's core metrics that are null."""
        self.missing_values = [m for m in self.core_metrics() if getattr(self, m) is None]

    def validate(self):
        """Arithmetic checks; failures are appended to validation_flags."""
        def _close(a, b, tol=0.02):
            if a is None or b is None:
                return True
            return abs(a - b) / max(abs(b), 1) <= tol

        if self.total_assets and self.total_liabilities and self.total_equity \
                and self.source_map.get("total_liabilities", {}).get("method") != "derived":
            calc = self.total_liabilities + self.total_equity
            if not _close(calc, self.total_assets):
                self.validation_flags.append(
                    f"balance_sheet mismatch: liabilities+equity={calc:.0f} vs assets={self.total_assets:.0f}")

        if self.profit_before_tax is not None and self.tax_expense is not None and self.net_income is not None:
            calc = self.profit_before_tax - self.tax_expense
            if not _close(calc, self.net_income, tol=0.05):
                self.validation_flags.append(
                    f"PAT mismatch: PBT−tax={calc:.0f} vs PAT={self.net_income:.0f} "
                    "(check share of associates/JVs or discontinued operations)")

        if self.equity_share_capital is not None and self.other_equity is not None and self.total_equity:
            calc = self.equity_share_capital + self.other_equity + (self.non_controlling_interest or 0)
            if not _close(calc, self.total_equity):
                self.validation_flags.append(
                    f"equity mismatch: share capital+other equity(+NCI)={calc:.0f} vs total={self.total_equity:.0f}")

    @property
    def period(self) -> Period:
        """Annual records: Period(year).  Quarterly records come in a later phase."""
        return Period(self.year)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["period"] = self.period.key            # derived; ignored by from_dict
        d["period_type"] = self.period.period_type
        d["key_events"] = [asdict(e) for e in self.key_events]
        d["india_signals"] = [asdict(s) for s in self.india_signals]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "CompanyYearRecord":
        known = {f for f in cls.__dataclass_fields__}
        data = {k: v for k, v in d.items() if k in known}
        data["key_events"] = [BusinessEvent(**e) for e in d.get("key_events", []) if isinstance(e, dict)]
        data["india_signals"] = [IndiaSignal(**s) for s in d.get("india_signals", []) if isinstance(s, dict)]
        return cls(**data)

    def financial_row(self) -> dict:
        """Flat dict for financials.csv (one row per report)."""
        row = {
            "company": self.company,
            "year": self.year,
            "period": self.period.key,
            "fy_label": self.fy_label,
            "statement_template": self.statement_template,
            "basis": self.basis,
            "currency": self.currency,
            "unit": self.unit,
            "reported_unit": self.reported_unit,
            "extraction_method": self.extraction_method,
            "processed_at": self.processed_at,
        }
        for k in NUMERIC_FIELDS:
            row[k] = getattr(self, k)
        row["missing_values"] = "|".join(self.missing_values)
        row["validation_flags"] = "|".join(self.validation_flags)
        row["has_qualitative"] = bool(self.section_summaries or self.key_events)
        return row

    def event_rows(self) -> List[dict]:
        """One dict per business event for events.csv."""
        return [{
            "company": self.company,
            "year": self.year,
            "event_type": ev.event_type,
            "description": ev.description,
            "section": ev.section,
            "sentiment": ev.sentiment,
            "financial_links": "|".join(ev.financial_links),
        } for ev in self.key_events]

    def signal_rows(self) -> List[dict]:
        """One dict per India-specific signal for india_signals.csv."""
        return [{"company": self.company, "year": self.year, **asdict(s)} for s in self.india_signals]
