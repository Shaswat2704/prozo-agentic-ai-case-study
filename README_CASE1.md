# Case 1: parcel images to shipment data

## Run locally (under 15 minutes, no paid APIs)

1. Install Python 3.11+ and Tesseract OCR, and add Tesseract to PATH.
2. In the project folder:

```bash
python -m venv .venv
.venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app
```

3. Open http://localhost:8000.

## Use
Upload JPG, PNG or WEBP photos under *Parcel intelligence*, watch progress, correct review items, download the CSV.

## Approach
1. All-digit barcodes of 11 to 20 digits are decoded (zxing-cpp).
2. Tesseract runs three times (page modes 4, 6, 11).
3. Text stamped in yellow by the scanning station is isolated by colour and read in one extra pass.
4. A field is kept only when the values found agree. Weight needs a unit. AWB needs a label such as AWB, Waybill or Tracking.
5. Anything uncertain goes to review. A wrong value is worse than a flag.

Flags: `NO_PARCEL`, `MULTIPLE_PARCELS`, `LABEL_UNREADABLE`, `PARTIAL_EXTRACTION`, `MULTIPLE_CANDIDATES`, `BARCODE_ONLY`, `IMAGE_LOW_RESOLUTION`, `IMAGE_LOW_CONTRAST`, plus `REJECTED` for bad files.

## Measured on the provided dataset
262 unique images (`sample_outputs/case1_results.csv`), run with `zxing-cpp`: 118 completed, 144 sent to review. Where the filename contains a shipment number, all 93 extracted AWBs agree with it. The filename is a proxy, **not verified ground truth**, so this is not an accuracy figure.

## Why this approach
It runs free and offline, and each decision can be explained and changed live. A vision model may read more labels, but it is heavier to run and needs checking against guessed values.

## Known limitations
- `NO_PARCEL` and `MULTIPLE_PARCELS` are simple brightness-region checks for dark-background cameras only. They miss many cases (overlapping or dim parcels, line-scan frames) and were tuned on the provided photos, so they are not independently validated.
- Partial parcels and blocked labels (for example a hand) are **not detected automatically**; an operator can record them during review, which clears the values.
- Checking the completed records by eye found a few on photos with a cut-off parcel or a second item in frame.
- About 80 images yield no field at all; there is no rotation correction or label cropping.
- Alphanumeric AWB barcodes are ignored.
- The app reads images one at a time, so large batches take several minutes.

## With more time
A labelled evaluation set, a parcel/label detector, orientation correction, parallel workers.
