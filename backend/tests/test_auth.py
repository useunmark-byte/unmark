from fastapi.testclient import TestClient

from app.main import app


def fresh() -> TestClient:
    return TestClient(app)


def signup(c, email="a@example.com", pw="correct-horse"):
    return c.post("/auth/signup", json={"email": email, "password": pw, "name": "Alex"})


def test_signup_then_me():
    c = fresh()
    assert signup(c, "one@example.com").status_code == 201
    r = c.get("/me")
    assert r.status_code == 200 and r.json()["email"] == "one@example.com"


def test_me_requires_login():
    assert fresh().get("/me").status_code == 401


def test_duplicate_email_case_insensitive():
    c = fresh()
    assert signup(c, "dup@example.com").status_code == 201
    assert signup(fresh(), "DUP@example.com").status_code == 409


def test_short_password_rejected():
    assert signup(fresh(), "short@example.com", "abc").status_code == 422


def test_login_logout():
    signup(fresh(), "lg@example.com")
    c = fresh()
    assert c.post("/auth/login", json={"email": "lg@example.com", "password": "correct-horse"}).status_code == 200
    assert c.get("/me").status_code == 200
    c.post("/auth/logout")
    assert c.get("/me").status_code == 401


def test_wrong_password_and_unknown_email_same_error():
    signup(fresh(), "wp@example.com")
    a = fresh().post("/auth/login", json={"email": "wp@example.com", "password": "wrong-password"})
    b = fresh().post("/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_password_not_stored_plain():
    from app.db import connect
    signup(fresh(), "hash@example.com", "super-secret-pw")
    with connect() as con:
        h = con.execute("SELECT password_hash FROM users WHERE email='hash@example.com'").fetchone()[0]
    assert "super-secret-pw" not in h and h.startswith("$argon2")


def test_guest_free_try_once():
    from app.auth import consume_guest_try
    from starlette.requests import Request
    c = fresh()
    assert c.get("/guest/status").json() == {"free_try_available": True}
    scope = {"type": "http", "headers": [(b"cookie", f"unmark_guest={c.cookies['unmark_guest']}".encode())],
             "client": ("testclient", 5000)}
    assert consume_guest_try(Request(scope)) is True
    assert consume_guest_try(Request(scope)) is False
    assert c.get("/guest/status").json() == {"free_try_available": False}
