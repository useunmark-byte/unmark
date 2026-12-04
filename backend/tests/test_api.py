import io

from fastapi.testclient import TestClient
from PIL import Image

from app.main import app



def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 200, 200)).save(buf, "PNG")
    return buf.getvalue()


def test_health():
    client = TestClient(app)
    assert client.get("/health").json() == {"status": "ok"}


def test_rejects_bad_type():
    client = TestClient(app)
    r = client.post("/v1/scan", files={"file": ("x.exe", b"abc", "application/octet-stream")})
    assert r.status_code == 415


def test_rejects_empty():
    client = TestClient(app)
    r = client.post("/v1/scan", files={"file": ("x.png", b"", "image/png")})
    assert r.status_code == 400


def test_scan_png():
    client = TestClient(app)
    r = client.post("/v1/scan", files={"file": ("x.png", _png(), "image/png")})
    assert r.status_code == 200
    assert "watermarks" in r.json()


def test_metadata_returns_image():
    client = TestClient(app)
    client.get("/guest/status")
    r = client.post("/v1/metadata", files={"file": ("x.png", _png(), "image/png")})
    assert r.status_code == 200
    Image.open(io.BytesIO(r.content)).verify()


def test_visible_returns_image():
    client = TestClient(app)
    client.get("/guest/status")  # the site does this on page load, issuing the guest cookie
    r = client.post("/v1/visible", files={"file": ("x.png", _png(), "image/png")})
    assert r.status_code == 200
    assert "x-unmark-removed" in r.headers
    Image.open(io.BytesIO(r.content)).verify()
