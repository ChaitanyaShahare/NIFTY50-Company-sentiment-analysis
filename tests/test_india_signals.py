"""Governance & regulatory signal detection on invented sample paragraphs."""
import pytest

from src.common.redact import PLACEHOLDER, describe_kmp_change, redact_names
from src.extraction.india_signals import amount_in_crore, extract_india_signals
from src.extraction.schema import CompanyYearRecord

SECTIONS = {
    "corporate_governance": (
        "Mr. Arvind Mehta, Chief Financial Officer, resigned with effect from 31 July 2024. "
        "Ms. Priya Nair was appointed as an Independent Director with effect from 1 August 2024. "
        "Promoter shares pledged or otherwise encumbered stood at 12.5% of promoter holding as at 31 March 2025."),
    "notes_to_financial_statements": (
        "Contingent liabilities not provided for: claims against the Company not acknowledged as debts "
        "₹ 4,520 crore (previous year ₹ 3,610 crore) and other matters which are being contested by the Company "
        "before the appropriate authorities. The Company received a demand order from the Directorate General "
        "of GST Intelligence (DGGI) of ₹ 1,250 crore which is being contested. Material related party "
        "transactions with promoter group entities of ₹ 2,300 crore were approved by the shareholders."),
    "directors_report": (
        "CRISIL downgraded the long-term rating of the Company to CRISIL AA from CRISIL AA+ with a Negative "
        "outlook. SEBI issued a show cause notice to the Company under the SEBI (LODR) Regulations. The NCLT "
        "admitted an application under Section 7 of the Insolvency and Bankruptcy Code against a subsidiary."),
    "auditor_report": "Basis for Qualified Opinion: we were unable to obtain sufficient appropriate audit evidence.",
}
NAMES = ("Arvind", "Mehta", "Priya", "Nair")


@pytest.fixture(scope="module")
def detected():
    rec = CompanyYearRecord(company="TESTCO", year=2025)
    sigs = extract_india_signals(SECTIONS, rec)
    return rec, {s.signal_type: [x for x in sigs if x.signal_type == s.signal_type] for s in sigs}


def test_all_signal_types_detected(detected):
    _, by = detected
    assert set(by) >= {"sebi_action", "promoter_pledge", "related_party", "contingent_liability", "tax_dispute",
                       "insolvency_proceeding", "rating_action", "auditor_qualification", "board_kmp_change"}


def test_signal_details(detected):
    rec, by = detected
    assert by["rating_action"][0].direction == "downgrade" and by["rating_action"][0].agency == "CRISIL"
    assert by["tax_dispute"][0].amount_cr == 1250
    assert by["contingent_liability"][0].amount_cr == 4520
    assert by["related_party"][0].amount_cr == 2300
    assert by["promoter_pledge"][0].value_pct == 12.5
    assert by["auditor_qualification"][0].direction == "modified"
    assert rec.promoter_pledge_pct == 12.5 and rec.contingent_liabilities == 4520


def test_board_kmp_changes_by_role_only(detected):
    _, by = detected
    kmp = by["board_kmp_change"]
    assert {k.description for k in kmp} == {"Chief Financial Officer: resignation/cessation",
                                            "Independent Director: appointment"}
    for k in kmp:
        for name in NAMES:
            assert name not in k.evidence and name not in k.description
        assert PLACEHOLDER in k.evidence


@pytest.mark.parametrize("text", [
    "Arvind Mehta, Chief Financial Officer, resigned with effect from 31 July 2024.",
    "Mr. Arvind Mehta, Chief Financial Officer, resigned with effect from 31 July 2024.",
    "The Board approved the appointment of Priya Nair as an Independent Director.",
    "The Board appointed Priya Nair as Company Secretary and Compliance Officer.",
    "Arvind Mehta and Priya Nair were appointed during the year.",
    "Ms. Priya Nair (DIN: 01234567) retired by rotation.",
])
def test_redaction_without_spacy(text):
    out = redact_names(text, use_spacy=False)
    assert not any(n in out for n in NAMES), out


@pytest.mark.parametrize("text", [
    "The Board of Directors, Chief Executive Officer and Chief Financial Officer certify the statements.",
    "The Nomination and Remuneration Committee recommended the appointment of the Independent Directors.",
    "Deloitte Haskins & Sells LLP, the Statutory Auditors, resigned during the year.",
])
def test_redaction_keeps_roles_and_organisations(text):
    assert redact_names(text, use_spacy=False) == text


def test_describe_kmp_change():
    assert describe_kmp_change("Mr. X resigned as Chief Financial Officer w.e.f. 1 May 2024") == \
        "Chief Financial Officer: resignation/cessation"


@pytest.mark.parametrize("sentence,cr", [
    ("demand of ₹ 125 lakh", 1.25), ("₹ 1,250 crore", 1250), ("Rs. 3.2 lakh crore", 320000),
    ("INR 50 million", 5), ("no amount stated", None),
])
def test_amount_in_crore(sentence, cr):
    assert amount_in_crore(sentence) == (pytest.approx(cr) if cr is not None else None)
