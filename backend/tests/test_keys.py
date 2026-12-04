import io

from fastapi.testclient import TestClient
from PIL import Image

from app import credits
from app.main import app


def png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (180, 180, 180)).save(buf, "PNG")
    return buf.getvalue()


def user(email, plan=None):
    c = TestClient(app)
    uid = c.post("/auth/signup", json={"email": email, "password": "correct-horse"}).json()["id"]
    if plan:
        credits.set_plan(uid, plan)
    return c, uid


def api_clean(key):
    return TestClient(app).post("/v1/metadata", headers={"Authorization": f"Bearer {key}"},
                                files={"file": ("x.png", png(), "image/png")})


def test_key_requires_studio():
    c, _ = user("nokey@example.com", "pro")
    assert c.post("/v1/keys", json={"name": "x"}).status_code == 403


def test_create_use_and_charge():
    c, _ = user("dev@example.com", "studio")
    k = c.post("/v1/keys", json={"name": "ci"}).json()
    assert k["key"].startswith("um_live_")
    assert api_clean(k["key"]).status_code == 200
    assert c.get("/v1/credits").json()["plan_credits"] == 1999


def test_key_shown_once_and_stored_hashed():
    from app.db import connect
    c, _ = user("once@example.com", "studio")
    k = c.post("/v1/keys", json={}).json()
    listed = c.get("/v1/keys").json()
    assert "key" not in listed[0] and listed[0]["prefix"] == k["key"][:12]
    with connect() as con:
        stored = con.execute("SELECT key_hash FROM api_keys WHERE id=?", (k["id"],)).fetchone()[0]
    assert k["key"] not in stored


def test_revoked_key_rejected():
    c, _ = user("rev@example.com", "studio")
    k = c.post("/v1/keys", json={}).json()
    assert c.delete(f"/v1/keys/{k['id']}").status_code == 200
    assert api_clean(k["key"]).status_code == 401


def test_bad_key_is_401_not_guest():
    assert api_clean("um_live_notreal").status_code == 401


def test_cannot_revoke_someone_elses_key():
    a, _ = user("owner@example.com", "studio")
    b, _ = user("thief@example.com", "studio")
    k = a.post("/v1/keys", json={}).json()
    assert b.delete(f"/v1/keys/{k['id']}").status_code == 404
    assert api_clean(k["key"]).status_code == 200


def test_max_five_active_keys():
    c, _ = user("many@example.com", "studio")
    for _ in range(5):
        assert c.post("/v1/keys", json={}).status_code == 201
    assert c.post("/v1/keys", json={}).status_code == 409


def test_key_rate_limit():
    c, _ = user("fast@example.com", "studio")
    key = c.post("/v1/keys", json={}).json()["key"]
    codes = [TestClient(app).post("/v1/scan", headers={"Authorization": f"Bearer {key}"},
                                  files={"file": ("x.png", png(), "image/png")}).status_code for _ in range(62)]
    assert codes.count(429) >= 2 and codes[0] == 200


def test_login_rate_limited_per_email():
    user("brute@example.com")
    codes = [TestClient(app).post("/auth/login", json={"email": "brute@example.com", "password": "wrong-password"}
                                  ).status_code for _ in range(10)]
    assert codes[:8] == [401] * 8 and codes[8] == 429


def test_signup_rate_limited_per_ip():
    codes = [TestClient(app).post("/auth/signup", json={"email": f"s{i}@example.com", "password": "correct-horse"}
                                  ).status_code for i in range(12)]
    assert codes[:10] == [201] * 10 and 429 in codes[10:]
