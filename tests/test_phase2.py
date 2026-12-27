"""Synthetic tests for upload records, recovery and safe output."""
import csv
import io

import openpyxl
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import main as m
from app import processors as p


@pytest.fixture
def client(tmp_path, monkeypatch):
    for folder in ("case1", "case2"):
        (tmp_path / folder).mkdir()
    monkeypatch.setattr(m, "DB", tmp_path / "test.sqlite3")
    monkeypatch.setattr(m, "UPLOADS", tmp_path)
    monkeypatch.setattr(m, "OUTPUTS", tmp_path)
    m.init_db()
    return TestClient(m.app)


def png():
    data = io.BytesIO()
    Image.new("RGB", (600, 400), "white").save(data, "PNG")
    return data.getvalue()


def upload(client, *files):
    response = client.post("/api/case1/upload", files=[("files", f) for f in files])
    assert response.status_code == 200
    return response.json()["job_id"]


def rows(client, job_id):
    text = client.get(f"/api/jobs/{job_id}/download").content.decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def test_every_file_gets_a_row(client):
    job = upload(client, ("a.png", png()), ("b.png", png()), ("notes.txt", b"x"), ("empty.png", b""))
    result = {r["image_file"]: r["status"] for r in rows(client, job)}
    assert result == {"a.png": "REVIEW_REQUIRED", "b.png": "REVIEW_REQUIRED", "notes.txt": "REJECTED", "empty.png": "REJECTED"}
    assert client.get(f"/api/jobs/{job}").json()["failed"] == 2


def test_identical_files_are_read_once(client, monkeypatch):
    calls = []
    monkeypatch.setattr(m, "process_one", lambda path: calls.append(path) or p._row("x", "COMPLETED", "FIELDS_EXTRACTED", awb="12345678901"))
    job = upload(client, ("a.png", png()), ("b.png", png()), ("c.png", png()))
    assert len(calls) == 1 and len(rows(client, job)) == 3


def test_batch_of_only_bad_files_finishes(client):
    job = upload(client, ("notes.txt", b"x"))
    assert client.get(f"/api/jobs/{job}").json()["status"] == "completed_with_issues"


def test_long_filename_and_corrupt_image(client, tmp_path):
    job = upload(client, ("a" * 300 + ".png", png()), ("bad.png", b"not an image"))
    text = client.get(f"/api/jobs/{job}").text
    assert str(tmp_path) not in text and "FAILED" in text


def test_formula_filename_is_neutralised(client):
    job = upload(client, ("=1+1.png", png()))
    assert rows(client, job)[0]["image_file"] == "'=1+1.png"
    assert p.safe_cell(-5) == -5


def test_old_database_is_reported(client):
    with m.connect() as c:
        c.executescript("DROP TABLE review_records; DROP TABLE job_images;"
                        "CREATE TABLE job_images(job_id TEXT,sha256 TEXT,UNIQUE(job_id,sha256));")
    with pytest.raises(RuntimeError, match="delete data"):
        m.init_db()


def test_restart_resumes_unfinished_images(client, tmp_path):
    image = tmp_path / "a.png"
    image.write_bytes(png())
    with m.connect() as c:
        c.execute("INSERT INTO jobs(id,case_name,status) VALUES('j1','case1','processing')")
        c.execute("INSERT INTO jobs(id,case_name,status) VALUES('j2','case2','queued')")
        c.execute("INSERT INTO job_images(id,job_id,filename,stored_path,sha256,status) VALUES('i1','j1','a.png',?,'h','PROCESSING')", (str(image),))
    m.recover_jobs()
    assert client.get("/api/jobs/j1").json()["images"][0]["status"] == "REVIEW_REQUIRED"
    assert client.get("/api/jobs/j2").json()["status"] == "failed"


def ecr(client, wagesheet):
    files = {name: (filename, data) for name, filename, data in (
        ("wagesheet", "w.xlsx", wagesheet), ("pf_ecr", "p.pdf", b"junk"), ("esic_ecr", "e.pdf", b"junk"))}
    job = client.post("/api/case2/upload", files=files).json()["job_id"]
    return client.get(f"/api/jobs/{job}").json()


def test_corrupt_wagesheet_gives_plain_message(client, tmp_path):
    job = ecr(client, b"junk")
    assert job["status"] == "failed" and "could not be read" in job["message"] and str(tmp_path) not in job["message"]


def test_our_own_message_is_shown(client):
    book = openpyxl.Workbook()
    book.active.append(["Wrong"])
    data = io.BytesIO()
    book.save(data)
    assert "Required columns" in ecr(client, data.getvalue())["message"]
