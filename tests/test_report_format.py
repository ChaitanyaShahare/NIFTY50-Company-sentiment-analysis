"""Report formatting: ₹ crore everywhere, no dollar amounts, segment-note parsing."""
import pytest

import report_data as rd
from extract_segments import extract_segments


@pytest.mark.parametrize("value,kind,text", [
    (245678, "money", "₹2.46 lakh cr"), (8412, "money", "₹8,412 cr"), (12.345, "pct", "12.3%"),
    (155.11, "per_share", "₹155.11"), (2.1, "ratio", "2.10x"), (None, "money", "—"),
])
def test_fv(value, kind, text):
    assert rd.fv(value, kind) == text


def test_kind_of():
    assert rd.kind_of("eps_diluted") == "per_share"
    assert rd.kind_of("gross_npa_pct") == "pct"
    assert rd.kind_of("solvency_ratio") == "ratio"
    assert rd.kind_of("revenue") == "money"


def test_html_report_has_no_dollars_or_names(knowledge_db, tmp_path, monkeypatch):
    import generate_report as gr
    monkeypatch.setattr(rd, "DB_PATH", knowledge_db)
    monkeypatch.setattr(rd, "AGENT_DIR", tmp_path)
    html = gr.build_html()
    assert "₹" in html and "RELIANCE" in html and "FY2024-25" in html
    assert "$" not in html and "USD" not in html


SEGMENT_NOTE = """
42. Segment information
(₹ in crore)
Particulars                          Year ended 31.03.2025   Year ended 31.03.2024
Segment revenue
Oil to Chemicals (O2C)                     6,26,921         5,64,749
Oil and Gas (Exploration & Production)       24,439           25,211
Retail                                     3,30,870         3,06,848
Digital Services (incl. 5G)                1,54,119         1,32,938
Less: Inter segment transfers             (1,85,000)       (1,60,000)
Segment results
"""


def test_segment_parser_picks_year_column():
    cur = extract_segments(SEGMENT_NOTE, 2025)
    prev = extract_segments(SEGMENT_NOTE, 2024)
    assert cur["Oil to Chemicals (O2C)"] == 626921 and prev["Oil to Chemicals (O2C)"] == 564749
    assert "Digital Services (incl. 5G)" in cur
    assert not any("Inter" in k for k in cur)


def test_segment_parser_converts_lakhs():
    seg = extract_segments(SEGMENT_NOTE.replace("(₹ in crore)", "(₹ in lakhs)"), 2025)
    assert seg["Retail"] == pytest.approx(3308.7)


def test_segment_parser_no_note():
    assert extract_segments("Consolidated Balance Sheet\nTotal assets 100 90", 2025) == {}
