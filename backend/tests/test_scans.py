import io

from fastapi.testclient import TestClient
from PIL import Image

from app import credits
from app.main import app


def png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64)).save(buf, "PNG")
    return buf.getvalue()


def scan(c):
    return c.post("/v1/scan", files={"file": ("x.png", png(), "image/png")})


def test_guest_three_scans_a_day():
    c = TestClient(app)
    c.get("/guest/status")
    assert [scan(c).status_code for _ in range(4)] == [200, 200, 200, 402]


def test_free_ten_scans_a_day_then_429():
    c = TestClient(app)
    c.post("/auth/signup", json={"email": "scan10@example.com", "password": "correct-horse"})
    codes = [scan(c).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429


def test_paid_scans_not_limited():
    c = TestClient(app)
    uid = c.post("/auth/signup", json={"email": "scanpaid@example.com", "password": "correct-horse"}).json()["id"]
    credits.set_plan(uid, "starter")
    assert all(scan(c).status_code == 200 for _ in range(12))


def test_site_is_served():
    r = TestClient(app).get("/")
    assert r.status_code == 200 and "Unmark" in r.text
