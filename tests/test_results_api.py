from tests.test_phase2 import client  # noqa: F401  (shared fixture)
from app import main as m


def test_interrupted_image_is_retried_on_restart(client, monkeypatch):
    seen = []
    monkeypatch.setattr(m, "run_images", lambda job, ids: seen.extend(ids))
    with m.connect() as c:
        c.execute("INSERT INTO jobs(id,case_name,status) VALUES('j','case1','processing')")
        c.execute("INSERT INTO job_images(id,job_id,filename,stored_path,sha256,status) VALUES('i','j','a','a','h','FAILED')")
    m.recover_jobs()
    assert seen == ["i"]


def test_results_need_a_finished_case2_job(client):
    assert client.get("/api/jobs/unknown/results").status_code == 404
