"""Run every unique image in uploads/case1 through the current extractor.

Run from the project folder:  python run_batch.py
Writes case1_phase1_results.csv. It does not change the app or its database.
Barcode columns are filled only if zxing-cpp is installed, and are for comparison only.
"""
import csv
import hashlib
import os
import re
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from PIL import Image, ImageOps

from app.processors import process_one

try:
    import zxingcpp
except ImportError:
    zxingcpp = None

FOLDER = Path("uploads/case1")
OUTPUT = "case1_phase1_results.csv"


def run(path):
    row = process_one(path)
    row["image_file"] = re.sub(r"^[0-9a-f]{32}_", "", path.name)
    row["barcodes"] = ""
    if zxingcpp:
        try:
            with Image.open(path) as image:
                found = zxingcpp.read_barcodes(ImageOps.exif_transpose(image).convert("L"))
            row["barcodes"] = " | ".join(sorted({b.text for b in found}))
        except Exception as error:
            row["barcodes"] = f"ERROR: {error}"
    return row


def main():
    unique = {}
    for path in sorted(FOLDER.iterdir()):
        if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            unique.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(), path)
    if not unique:
        raise SystemExit(f"No images found in {FOLDER}")

    os.environ["OMP_THREAD_LIMIT"] = "1"
    start = time.time()
    rows = []
    with ProcessPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) - 1)) as pool:
        for number, row in enumerate(pool.map(run, unique.values()), 1):
            rows.append(row)
            print(f"\r{number}/{len(unique)}", end="", flush=True)

    with open(OUTPUT, "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    print(f"\nImages: {len(rows)}  Minutes: {(time.time() - start) / 60:.1f}")
    print("Status:", dict(Counter(r["status"] for r in rows)))
    print("Reason:", dict(Counter(r["reason_code"] for r in rows)))
    for field in ("tracking_awb", "weight", "dimensions"):
        print(f"{field} filled:", sum(bool(r[field]) for r in rows))
    if zxingcpp:
        print("Images with a barcode:", sum(bool(r["barcodes"]) for r in rows))
        both = [r for r in rows if r["tracking_awb"] and r["barcodes"]]
        agree = sum(r["tracking_awb"] in r["barcodes"].split(" | ") for r in both)
        print(f"OCR AWB found among barcodes: {agree} of {len(both)}")


if __name__ == "__main__":
    main()
