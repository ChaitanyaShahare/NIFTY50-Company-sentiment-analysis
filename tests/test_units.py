import pytest

from src.common.units import (convert, detect_unit, format_axis_crore, format_inr, format_per_share,
                              indian_grouping, parse_number)


@pytest.mark.parametrize("value,src,expected", [
    (1, "lakhs", 0.01), (100, "lakhs", 1), (10, "millions", 1), (1, "billions", 100),
    (1e7, "rupees", 1), (5000, "thousands", 0.5), (123.45, "crores", 123.45),
])
def test_convert_to_crore(value, src, expected):
    assert convert(value, src, "crores") == pytest.approx(expected)


def test_convert_none_passthrough():
    assert convert(None, "lakhs", "crores") is None


@pytest.mark.parametrize("cell,expected", [
    ("1,23,456", 123456), ("2,45,678.50", 245678.5), ("(1,234)", -1234), ("-", None), ("", None),
    ("₹ 8,412", 8412), ("Rs. 1,000", 1000),
])
def test_parse_number_indian_grouping(cell, expected):
    assert parse_number(cell) == expected


@pytest.mark.parametrize("header,unit", [
    ("(₹ in crore)", "crores"), ("(Rs. in lakhs)", "lakhs"), ("(Amount in ₹ Crore)", "crores"),
    ("All amounts in ₹ lakhs unless otherwise stated", "lakhs"), ("(INR in million)", "millions"),
    ("(₹ crore)", "crores"),
])
def test_detect_unit(header, unit):
    assert detect_unit(f"Consolidated Balance Sheet\n{header}\nParticulars") == unit


def test_indian_grouping():
    assert indian_grouping(12345678.9, 1) == "1,23,45,678.9"
    assert indian_grouping(999) == "999"
    assert indian_grouping(-100000) == "-1,00,000"


@pytest.mark.parametrize("value,text", [
    (523.4, "₹523 cr"), (98765.4, "₹98,765 cr"), (925000, "₹9.25 lakh cr"), (-1234.6, "-₹1,235 cr"),
    (12.34, "₹12.3 cr"),
])
def test_format_inr(value, text):
    assert format_inr(value) == text


def test_format_inr_never_dollar():
    for v in (0.5, 1234, 1e6, -42):
        assert "$" not in format_inr(v)
    assert format_per_share(155.11) == "₹155.11"


def test_axis_labels_distinct():
    labels = [format_axis_crore(v) for v in (1000, 1500, 2000, 25000, 250000)]
    assert labels == ["1.0k", "1.5k", "2.0k", "25k", "2.5L"]
