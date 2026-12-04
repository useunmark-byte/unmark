from fastapi.testclient import TestClient

from app import credits
from app.main import app

ZW = "Hello​ wor‌ld‍, this has hidden characters."


def user(email, plan=None):
    c = TestClient(app)
    uid = c.post("/auth/signup", json={"email": email, "password": "correct-horse"}).json()["id"]
    if plan:
        credits.set_plan(uid, plan)
    return c


def test_text_scan_free_and_finds_hidden_chars():
    c = user("ts@example.com")
    r = c.post("/v1/text/scan", json={"text": ZW})
    assert r.status_code == 200 and r.json()["hidden_characters"] >= 1


def test_text_clean_paid_removes_hidden_chars():
    c = user("tc@example.com", "starter")
    r = c.post("/v1/text/clean", json={"text": ZW})
    assert r.status_code == 200
    out = r.json()["text"]
    assert "​" not in out and "‌" not in out and "Hello" in out
    assert c.get("/v1/credits").json()["plan_credits"] == 299


def test_text_clean_not_in_free_plan():
    c = user("tf@example.com")
    r = c.post("/v1/text/clean", json={"text": ZW})
    assert r.status_code == 402


def test_text_that_looks_like_a_path_is_treated_as_text():
    c = user("tp@example.com", "starter")
    r = c.post("/v1/text/clean", json={"text": "/etc/passwd"})
    assert r.status_code == 200 and r.json()["text"] == "/etc/passwd"


def test_text_too_long_rejected_without_charge():
    c = user("tl@example.com", "starter")
    r = c.post("/v1/text/clean", json={"text": "a" * 100_001})
    assert r.status_code == 422 and c.get("/v1/credits").json()["plan_credits"] == 300
