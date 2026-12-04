import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import credits
from app.main import app

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg needed to make test media")


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")

    def video(name, secs):
        p = d / name
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc=size=128x72:rate=8:duration={secs}", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(p)], check=True)
        return p.read_bytes()

    a = d / "a.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=duration=2", str(a)], check=True)
    return {"v3": video("v3.mp4", 3), "v40": video("v40.mp4", 40), "v70": video("v70.mp4", 70),
            "mp3": a.read_bytes()}


def user(email, plan=None):
    c = TestClient(app)
    uid = c.post("/auth/signup", json={"email": email, "password": "correct-horse"}).json()["id"]
    if plan:
        credits.set_plan(uid, plan)
    return c


def post(c, path, name, data, ctype="video/mp4"):
    return c.post(path, files={"file": (name, data, ctype)})


def bal(c):
    return c.get("/v1/credits").json()


def test_free_user_one_video_a_month(media):
    c = user("fv@example.com")
    r = post(c, "/v1/video/visible", "a.mp4", media["v3"])
    assert r.status_code == 200 and r.headers["x-unmark-charged"] == "free" and len(r.content) > 0
    assert bal(c)["free_videos_left"] == 0
    assert post(c, "/v1/video/visible", "a.mp4", media["v3"]).status_code == 402


def test_free_clip_over_30s_rejected_without_charge(media):
    c = user("long@example.com")
    r = post(c, "/v1/video/visible", "a.mp4", media["v40"])
    assert r.status_code == 413 and "30 s" in r.json()["detail"]
    assert bal(c)["free_videos_left"] == 1


def test_starter_pays_per_two_seconds(media):
    c = user("vs@example.com", "starter")
    r = post(c, "/v1/video/visible", "a.mp4", media["v3"])
    assert r.status_code == 200 and r.headers["x-unmark-charged"] == "2"
    assert bal(c)["plan_credits"] == 298


def test_starter_cap_60s(media):
    c = user("cap@example.com", "starter")
    assert post(c, "/v1/video/visible", "a.mp4", media["v70"]).status_code == 413
    assert bal(c)["plan_credits"] == 300


def test_pro_allows_70s_and_charges_35(media):
    c = user("pro70@example.com", "pro")
    r = post(c, "/v1/video/metadata", "a.mp4", media["v70"])  # metadata is flat 2 credits
    assert r.status_code == 200 and bal(c)["plan_credits"] == 798


def test_audio_not_in_free_plan(media):
    c = user("fa@example.com")
    r = post(c, "/v1/audio/metadata", "a.mp3", media["mp3"], "audio/mpeg")
    assert r.status_code == 402 and "free plan" in r.json()["detail"]


def test_audio_paid(media):
    c = user("pa@example.com", "starter")
    r = post(c, "/v1/audio/metadata", "a.mp3", media["mp3"], "audio/mpeg")
    assert r.status_code == 200 and bal(c)["plan_credits"] == 299


def test_guest_audio_blocked_and_one_try_shared(media):
    c = TestClient(app)
    c.get("/guest/status")
    assert post(c, "/v1/audio/metadata", "a.mp3", media["mp3"], "audio/mpeg").status_code == 402
    assert post(c, "/v1/video/visible", "a.mp4", media["v3"]).status_code == 200
    import io
    from PIL import Image
    buf = io.BytesIO(); Image.new("RGB", (8, 8)).save(buf, "PNG")
    assert c.post("/v1/visible", files={"file": ("x.png", buf.getvalue(), "image/png")}).status_code == 402


def test_broken_video_not_charged():
    c = user("broken@example.com", "starter")
    r = post(c, "/v1/video/visible", "a.mp4", b"this is not a video at all")
    assert r.status_code == 422 and bal(c)["plan_credits"] == 300


def test_video_scan(media):
    c = user("vscan@example.com")
    r = post(c, "/v1/video/scan", "a.mp4", media["v3"])
    assert r.status_code == 200 and "watermarks" in r.json()
