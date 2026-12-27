from fastapi.testclient import TestClient

from app.main import app


def test_password_protects_everything_but_health(monkeypatch):
    client = TestClient(app)
    assert client.get("/").status_code == 200
    monkeypatch.setenv("APP_PASSWORD", "secret")
    assert client.get("/").status_code == 401
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/jobs", auth=("prozo", "wrong")).status_code == 401
    assert client.get("/api/jobs", auth=("prozo", "secret")).status_code == 200
    assert client.get("/api/health").status_code == 200
