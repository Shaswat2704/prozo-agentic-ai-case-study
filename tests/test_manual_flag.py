from tests.test_phase2 import client, png, rows, upload  # noqa: F401  (shared helpers)


def test_operator_can_record_a_photo_problem(client):
    job = upload(client, ("a.png", png()))
    review = client.get(f"/api/jobs/{job}/reviews").json()[0]["id"]
    assert client.post(f"/api/reviews/{review}/flag", json={"flag": "GUESS"}).status_code == 422
    assert client.post(f"/api/reviews/{review}/flag", json={"flag": "LABEL_BLOCKED"}).status_code == 200
    row = rows(client, job)[0]
    assert (row["status"], row["reason_code"], row["tracking_awb"]) == ("REVIEW_REQUIRED", "LABEL_BLOCKED", "")
    assert client.get(f"/api/jobs/{job}/reviews").json()[0]["review_status"] == "FLAGGED"
    assert client.post(f"/api/reviews/{review}/flag", json={"flag": "NO_PARCEL"}).status_code == 404
