"""Synthetic edge cases for Phase 1. No real Prozo documents are used here."""
import pytest
from app import processors as p


@pytest.mark.parametrize("label", ["AWB:", "AWB No:", "AWB Number:", "Waybill", "Tracking No.", "Tracking Number:"])
def test_awb_labels(label):
    assert p._candidates(f"{label} 1234567890123")["awb"] == ["1234567890123"]


def test_alphanumeric_awb():
    assert p._candidates("AWB: DL123456789IN")["awb"] == ["DL123456789IN"]


@pytest.mark.parametrize("text", ["BARCODE 19146721", "AWB NUMBER", "Tracking Details", "AWB: 12345", "AWB: 12345678O1234"])
def test_awb_is_not_guessed(text):
    assert p._candidates(text)["awb"] == []


@pytest.mark.parametrize("text,expected", [("Wt. 0.5 kg", ["0.5 kg"]), ("Weight: 2 KGS", ["2 KGS"]), ("Weight: 90798", [])])
def test_weight_needs_unit(text, expected):
    assert p._candidates(text)["weight"] == expected


def test_two_awbs_are_flagged():
    found = p._candidates("AWB: 1111111111111\nAWB: 2222222222222")
    values, conflicts = p._resolve({4: found})
    assert values["awb"] == "" and len(conflicts["awb"]) == 2


def test_passes_that_disagree_are_flagged():
    values, conflicts = p._resolve({4: p._candidates("Weight: 1.5 kg"), 6: p._candidates("Weight: 7.5 kg")})
    assert values["weight"] == "" and "weight" in conflicts


def test_same_value_written_differently_is_not_a_conflict():
    values, conflicts = p._resolve({4: p._candidates("Weight: 2 KGS"), 6: p._candidates("Weight: 2kg")})
    assert values["weight"] == "2 KGS" and not conflicts


@pytest.mark.parametrize("text,expected", [
    ("Length: 60 cm\nWidth: 40 cm\nHeight: 30 cm", ["60 x 40 x 30 cm"]),
    ("Length: 60 cm\nWidth: 40\nHeight: 30", []),
    ("Length: 60 cm\nWidth: 40 mm\nHeight: 30 cm", []),
    ("Length: 60\nWidth: 40\nHeight: 30", ["60 x 40 x 30"]),
])
def test_separate_dimensions(text, expected):
    assert p._candidates(text)["dimensions"] == expected


def verdict(ours, theirs):
    records = [{"identifier": "101234567890", "name": theirs, "amount": 1800.0}]
    return p.match("101234567890", ours, 1800.0, records)["status"]


@pytest.mark.parametrize("ours,theirs,expected", [
    ("Ravi Kumar", "KUMAR  RAVI", "Matched"),
    ("Mohd Irfan", "Mohammed Irfan", "Matched"),
    ("Md. Irfan", "Mohammad Irfan", "Matched"),
    ("Ram Kumar", "Raj Kumar", "Review required"),
    ("Mohit Kumar", "Rohit Kumar", "Review required"),
    ("Ravi", "Ravi Kumar", "Name mismatch"),
    ("Sunita Devi", "Mohan Lal", "Name mismatch"),
])
def test_names(ours, theirs, expected):
    assert verdict(ours, theirs) == expected
