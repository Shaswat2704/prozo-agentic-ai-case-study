"""Synthetic ECR PDFs that copy the sample column positions, plus harder cases."""
import openpyxl
import pandas as pd
import pymupdf
import pytest

from app import processors as p

PF_X = [302, 341, 381, 421, 458, 492, 532, 550, 567, 584]
ROW = ["13,520", "13,520", "13,520", "13,520", "1,622", "1,126", "496", "0"]


def pdf(path, items):
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    for x, y, text in items:
        page.insert_text((x, y), text, fontsize=7)
    doc.save(path)
    return path


def pf_pdf(tmp_path, rows, total="1,622", wrapped=""):
    items = [(40, 40, "Total EPF Contribution"), (196, 40, total), (209, 60, "UAN"), (225, 60, "Repository")]
    for number, (serial, uan, name, numbers) in enumerate(rows):
        y = 100 + number * 30
        items += [(24, y, serial), (56, y, uan), (124, y, name), (209, y, "OTHER PERSON")]
        items += [(x, y, value) for x, value in zip(PF_X, numbers)]
    if wrapped:
        items.append((124, 110, wrapped))
    return pdf(tmp_path / "pf.pdf", items)


@pytest.mark.parametrize("serial", ["1", "99", "100", "4521"])
def test_serial_number_never_becomes_the_name(tmp_path, serial):
    record = p.parse_ecr(pf_pdf(tmp_path, [(serial, "101234567890", "RAVI KUMAR", ROW)]), "uan")[0]
    assert (record["name"], record["amount"]) == ("RAVI KUMAR", 1622)


def test_wrapped_name_is_joined(tmp_path):
    path = pf_pdf(tmp_path, [("1", "101234567890", "VENKATA RAMAN", ROW)], wrapped="IYER")
    assert p.parse_ecr(path, "uan")[0]["name"] == "VENKATA RAMAN IYER"


@pytest.mark.parametrize("numbers", [ROW[:-1] + ["0", "0", "0"], ROW[:6] + ["999", "0"], ROW[:5]])
def test_unreadable_row_is_review_not_missing(tmp_path, numbers):
    records = p.parse_ecr(pf_pdf(tmp_path, [("1", "101234567890", "RAVI KUMAR", numbers)]), "uan")
    assert records[0]["amount"] is None
    assert p.match("101234567890", "Ravi Kumar", 1622, records)["status"] == "Review required"


def test_refund_column_is_accepted(tmp_path):
    record = p.parse_ecr(pf_pdf(tmp_path, [("1", "101234567890", "RAVI KUMAR", ROW + ["0"])]), "uan")[0]
    assert record["amount"] == 1622


def test_duplicate_identifier_is_flagged(tmp_path):
    row = ("1", "101234567890", "RAVI KUMAR", ROW)
    records = p.parse_ecr(pf_pdf(tmp_path, [row, row]), "uan")
    assert p.match("101234567890", "Ravi Kumar", 1622, records)["status"] == "Review required"


def test_total_mismatch_stops_missing_verdicts(tmp_path):
    pf = pf_pdf(tmp_path, [("1", "101234567890", "RAVI KUMAR", ROW)], total="3,244")
    esic = pdf(tmp_path / "esic.pdf", [(49, 40, "Total IP Contribution Total Employer Contribution"), (49, 55, "135.00 500.00"),
                                       (63, 90, "-"), (114, 90, "1012345678"), (187, 90, "RAVI KUMAR"),
                                       (335, 90, "26"), (392, 90, "18000.00"), (460, 90, "135.00"), (533, 90, "-")])
    book = openpyxl.Workbook()
    book.active.append(["Name", "UAN", "IP Number", "ESIC @ 0.75%", "PF @ 12%"])
    book.active.append(["Ravi Kumar", "101234567890", "1012345678", 135, 1622])
    book.active.append(["Sita Devi", "109999999999", "1099999999", 135, 1622])
    book.save(tmp_path / "wage.xlsx")
    meta = p.process_ecr_bundle(tmp_path / "wage.xlsx", pf, esic, tmp_path / "out.xlsx")
    result = pd.read_excel(tmp_path / "out.xlsx")
    assert list(result["PF Status"]) == ["Matched", "Review required"]
    assert list(result["ESIC Status"]) == ["Matched", "Missing"]
    assert "challan total" in meta["warnings"]
