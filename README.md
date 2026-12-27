# Prozo EIR case studies

One FastAPI app covering both cases.

- [Case 1: parcel images to shipment data](README_CASE1.md)
- [Case 2: wagesheet vs PF/ESIC ECR verification](README_CASE2.md)

## Run locally (no paid APIs)

1. Install Python 3.11+ and [Tesseract OCR](https://github.com/tesseract-ocr/tesseract), and add Tesseract to PATH.
2. In the project folder:

```bash
python -m venv .venv
.venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app
```

3. Open http://localhost:8000.

Alternative: `docker compose up --build` (not verified on a clean machine).

Tests: `pip install -r requirements-dev.txt`, then `python -m pytest -q`.

## Design

FastAPI, SQLite and vanilla JavaScript; OCR and parsing run locally. Jobs run in the background and every file has its own record. Money and identity decisions are deterministic rules, not an LLM, so each verdict is repeatable and explainable.

Unfinished parcel jobs resume on restart (single server process). Stop the app and delete `data/jobs.sqlite3*` to reset history.

## Not production ready

No login: do not expose it on a public network with payroll data.
