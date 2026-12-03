"""
Contents guide: a short PDF explaining what each section of a company report
contains and how it was produced.

    python reports/make_summary_pdf.py   # -> data/output/reports/Report_Contents_Guide.pdf
"""
from __future__ import annotations

import sys
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_pdf_report as g  # noqa: E402  (fonts, styles, helpers)
from report_data import config  # noqa: E402

OUT = config.REPORTS_OUT_DIR / "Report_Contents_Guide.pdf"

SECTIONS = [
    ("Cover", "Company, NSE symbol, sector, reporting entity, fiscal years covered, basis (Ind AS "
              "consolidated) and unit (₹ crore).", "From config/nifty50.csv and the knowledge base."),
    ("About this report", "How the pipeline works, company facts, statement format (corporate / NBFC / bank / "
                          "insurer), NIFTY 50 sector peers and comparability notes (mergers, demergers, renames).",
     "Fixed text plus config/nifty50.csv. Individuals are not named."),
    ("Executive summary", "Latest-year KPIs, YoY growth vs the NIFTY 50 FY return, the analyst view for the most "
                          "recent trigger year, MD&A and Board's Report summaries, and the list of trigger years.",
     "KPIs from extracted statements; summaries from a language model reading the filing (names redacted)."),
    ("Financial performance", "Template-aware charts and tables: revenue, EBITDA, PAT, cash flows, margins and "
                              "balance sheet for corporates; NII, PPOP, advances, deposits, GNPA/NNPA, CRAR, "
                              "CASA for banks and NBFCs; premium, VNB margin and solvency for insurers.",
     "Rule-based Ind AS extraction, converted to ₹ crore from the declared unit; derived values in Python."),
    ("Sector KPIs", "Operational KPIs for the company's sector pack (e.g. IT headcount and attrition, telecom "
                    "ARPU, cement capacity, refining margin).", "Regex extraction from MD&A, Board's Report and BRSR."),
    ("Segment information", "Segment revenue from the Ind AS 108 operating-segment note.",
     "Generic segment-note parser (reports/extract_segments.py); shown only when found."),
    ("Governance & regulatory signals", "SEBI actions, promoter pledge, related-party transactions, contingent "
                                        "liabilities, GST / income-tax disputes, IBC/NCLT, rating actions by "
                                        "CRISIL / ICRA / CARE / India Ratings, auditor remarks, Board/KMP changes "
                                        "by role, exceptional items and restatements — each with its evidence "
                                        "sentence and page.", "Rule-based detectors with optional LLM filtering."),
    ("Market, macro and sector-peer context", "Company growth against the NIFTY 50 FY price return, the RBI repo "
                                              "rate at the start and end of each fiscal year, and a peer table "
                                              "for the latest year.", "config/benchmarks (each row cites its "
                                                                      "source) and the knowledge base."),
    ("Trigger-year analysis", "For each trigger year: the reasons, an explanation per change classified as "
                              "confirmed / possible / insufficient evidence, a supporting quote, risk flags and "
                              "possible inconsistencies in the filing.",
     "Agent workflow (LangGraph) using retrieved passages; Claude or Gemini writes the narrative."),
    ("Tone and risk themes", "FinBERT sentiment of the MD&A and the risk themes named in the filing.",
     "NLP models run locally; risk themes from the qualitative extraction step."),
    ("Appendices", "All extracted consolidated values, standalone figures (kept separate) and data-quality "
                   "notes from the validation checks.", "Knowledge base, formatted as stored."),
    ("Glossary, sources and limitations", "Indian reporting terms, data sources and known limitations.",
     "Fixed text."),
]

TRIGGERS = (
    "A fiscal year is a trigger year when any deterministic rule fires: revenue from operations or PAT moves "
    "more than ±20% YoY; borrowings rise more than 30% YoY or operating cash flow falls more than 20% YoY "
    "(corporates); net margin moves 5 percentage points or more; exceptional items exceed 10% of PBT; contingent "
    "liabilities rise more than 25% YoY or exceed 10% of net worth; promoter pledge rises 5 percentage points "
    "or more; a credit-rating downgrade or negative outlook is disclosed; the auditor's opinion is modified or "
    "the auditor resigns; for banks and NBFCs, gross NPA rises 1 percentage point or more or CRAR falls below "
    "the regulatory floor. Implausible changes (beyond ±500%) are flagged as data-quality issues instead.")


def main() -> Path:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(OUT), pagesize=A4, leftMargin=g.ML, rightMargin=g.MR, topMargin=18 * mm,
                            bottomMargin=18 * mm, title="Report contents guide", author=g.AUTHOR,
                            subject="NIFTY 50 annual report analysis")
    story = [Paragraph("Report contents guide", g.T["h1"]),
             g.P("Each company report is a PDF named <SYMBOL>_annual_report_analysis.pdf in "
                 "data/output/reports/. Sections appear only when the underlying data exists.", "body"),
             Spacer(1, 6)]
    rows = [[g.P("Section", "th"), g.P("What it shows", "th"), g.P("How it is produced", "th")]]
    rows += [[g.P(a, "tdl"), g.P(b, "tdt"), g.P(c, "tdt")] for a, b, c in SECTIONS]
    story.append(g._grid(rows, [38 * mm, (g.CW - 38 * mm) * 0.55, (g.CW - 38 * mm) * 0.45]))
    story += [Spacer(1, 10), Paragraph("What is a trigger year?", g.T["h2"]), g.P(TRIGGERS),
              Paragraph("Units and periods", g.T["h2"]),
              g.P("All amounts are ₹ crore (1 crore = 10 million; 1 lakh crore = 1 trillion), converted from the "
                  "unit each statement declares. Fiscal years run April–March: FY2024-25 ends on 31 March 2025. "
                  "Figures are consolidated unless labelled standalone. Per-share values are in rupees."),
              Paragraph("Disclaimer", g.T["h2"]),
              g.P("The reports analyse public filings. They are not investment advice.")]
    doc.build(story)
    return OUT


if __name__ == "__main__":
    print(f"Written {main()}")
