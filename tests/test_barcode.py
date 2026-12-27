"""Synthetic barcode cases. The OCR text is faked so only the decision rules are tested."""
import pytest
import zxingcpp
from PIL import Image

from app import processors as p

LABEL = "AWB: 31049516046\nWeight: 1 kg\nDimensions: 10x20x30 cm"


def label_image(tmp_path, barcode):
    code = zxingcpp.create_barcode(barcode, zxingcpp.BarcodeFormat.Code128)
    bars = Image.fromarray(__import__("numpy").array(zxingcpp.write_barcode_to_image(code, scale=4)))
    image = Image.new("L", (1600, 900), 255)
    image.paste(bars.resize((bars.width, 250)), (100, 500))
    path = tmp_path / "label.png"
    image.save(path)
    return path


@pytest.mark.parametrize("barcode,text,status,reason,awb", [
    ("31049516046611", LABEL, "REVIEW_REQUIRED", "MULTIPLE_CANDIDATES", ""),
    ("19106721745204", LABEL.replace("31049516046", "19106721745204"), "COMPLETED", "FIELDS_EXTRACTED", "19106721745204"),
    ("DLVPCE313580646", LABEL, "COMPLETED", "FIELDS_EXTRACTED", "31049516046"),
    ("29675", LABEL, "COMPLETED", "FIELDS_EXTRACTED", "31049516046"),
    ("19106721745204", "Weight: 1 kg", "REVIEW_REQUIRED", "BARCODE_ONLY", "19106721745204"),
    ("19106721745204", "", "REVIEW_REQUIRED", "BARCODE_ONLY", "19106721745204"),
])
def test_cross_check(tmp_path, monkeypatch, barcode, text, status, reason, awb):
    monkeypatch.setattr(p.pytesseract, "image_to_string", lambda *a, **k: text)
    row = p.process_one(label_image(tmp_path, barcode))
    assert (row["status"], row["reason_code"], row["tracking_awb"]) == (status, reason, awb)
