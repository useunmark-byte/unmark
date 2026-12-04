import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import credits
from app.main import app


def png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (180, 180, 180)).save(buf, "PNG")
    return buf.getvalue()


def clean(c):
    return c.post("/v1/metadata", files={"file": ("x.png", png(), "image/png")})


def new_user(email):
    c = TestClient(app)
    r = c.post("/auth/signup", json={"email": email, "password": "correct-horse"})
    return c, r.json()["id"]


def test_free_user_gets_exactly_three_images():
    c, _ = new_user("free3@example.com")
    assert c.get("/v1/credits").json()["free_images_left"] == 3
    for _ in range(3):
        assert clean(c).status_code == 200
    r = clean(c)
    assert r.status_code == 402
    assert c.get("/v1/credits").json()["free_images_left"] == 0


def test_paid_user_spends_credits():
    c, uid = new_user("paid@example.com")
    credits.set_plan(uid, "starter")
    assert clean(c).status_code == 200
    s = c.get("/v1/credits").json()
    assert s["plan_credits"] == 299 and s["free_images_left"] is None


def test_runs_out_of_credits():
    c, uid = new_user("broke@example.com")
    credits.set_plan(uid, "starter")
    from app.db import connect
    with connect() as con:
        con.execute("UPDATE balances SET plan_credits = 0 WHERE user_id = ?", (uid,))
    assert clean(c).status_code == 402


def test_pack_credits_used_after_plan_credits_and_free_allowance():
    c, uid = new_user("pack@example.com")
    for _ in range(3):
        clean(c)
    assert clean(c).status_code == 402
    credits.add_pack(uid, 5)
    assert clean(c).status_code == 200
    assert c.get("/v1/credits").json()["pack_credits"] == 4


def test_monthly_reset(monkeypatch):
    c, uid = new_user("reset@example.com")
    credits.set_plan(uid, "starter")
    for _ in range(3):
        clean(c)
    assert c.get("/v1/credits").json()["plan_credits"] == 297
    monkeypatch.setattr(credits, "_period", lambda: "2099-01")
    assert c.get("/v1/credits").json()["plan_credits"] == 300  # unused/used both reset to plan amount


def test_free_allowance_resets_monthly(monkeypatch):
    c, _ = new_user("freereset@example.com")
    for _ in range(3):
        clean(c)
    assert clean(c).status_code == 402
    monkeypatch.setattr(credits, "_period", lambda: "2099-02")
    assert clean(c).status_code == 200


def test_failed_job_is_refunded(monkeypatch):
    c, _ = new_user("refund@example.com")
    import remove_ai_watermarks.metadata as m
    monkeypatch.setattr(m, "remove_ai_metadata", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r = clean(c)
    assert r.status_code == 422
    assert c.get("/v1/credits").json()["free_images_left"] == 3


def test_invalid_file_not_charged():
    c, _ = new_user("badfile@example.com")
    r = c.post("/v1/metadata", files={"file": ("x.exe", b"abc", "application/octet-stream")})
    assert r.status_code == 415
    assert c.get("/v1/credits").json()["free_images_left"] == 3


def test_guest_gets_one_try_only():
    c = TestClient(app)
    assert c.get("/guest/status").json()["free_try_available"] is True
    assert clean(c).status_code == 200
    r = clean(c)
    assert r.status_code == 402 and "free account" in r.json()["detail"]


def test_guest_try_returned_on_failure(monkeypatch):
    c = TestClient(app)
    c.get("/guest/status")
    import remove_ai_watermarks.metadata as m
    monkeypatch.setattr(m, "remove_ai_metadata", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert clean(c).status_code == 422
    monkeypatch.undo()
    assert clean(c).status_code == 200


def test_credits_requires_login():
    assert TestClient(app).get("/v1/credits").status_code == 401
