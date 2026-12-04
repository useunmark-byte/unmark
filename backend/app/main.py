"""Unmark API (local dev build): scan and clean images, video and audio via remove-ai-watermarks."""
from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from . import apikeys, auth, credits, ratelimit
from .db import init_db

DEV = os.environ.get("UNMARK_DEV") == "1"  # local testing helpers, never on in production

MB = 1024 * 1024
MEDIA = {
    "image": ({".png", ".jpg", ".jpeg", ".webp"}, 20 * MB),
    "video": ({".mp4", ".mov", ".m4v", ".webm", ".mkv"}, 500 * MB),
    "audio": ({".wav", ".flac", ".mp3", ".m4a", ".ogg", ".opus", ".aac"}, 100 * MB),
}
IMAGE_EXTS = MEDIA["image"][0]

app = FastAPI(title="Unmark API", version="0.2.0")
init_db()
app.include_router(auth.router)
app.include_router(credits.router)
app.include_router(apikeys.router)
if DEV:
    from . import dev
    app.include_router(dev.router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8000", "http://127.0.0.1:8000", "http://localhost:5500"],
    allow_credentials=True,
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)


def _save_upload(file: UploadFile, workdir: Path, media: str = "image") -> Path:
    """Validate and write the upload into workdir; never trust the client filename."""
    exts, max_bytes = MEDIA[media]
    ext = Path(file.filename or "").suffix.lower()
    if ext not in exts:
        raise HTTPException(415, f"Unsupported file type. Use one of: {', '.join(sorted(exts))}")
    dest = workdir / f"input{ext}"
    size = 0
    with dest.open("wb") as out:
        while chunk := file.file.read(MB):
            size += len(chunk)
            if size > max_bytes:
                raise HTTPException(413, f"File too large (max {max_bytes // MB} MB).")
            out.write(chunk)
    if size == 0:
        raise HTTPException(400, "Empty file.")
    return dest


def _cleanup(workdir: Path) -> None:
    shutil.rmtree(workdir, ignore_errors=True)


def _plan_of(user: dict | None) -> str:
    return "guest" if user is None else credits.status(user["id"])["plan"]


def _video_seconds(path: Path) -> float:
    """Clip length in seconds, read from the container (PyAV ships with the video extra)."""
    import av
    try:
        with av.open(str(path)) as c:
            if c.duration:
                return c.duration / av.time_base
            s = next((s for s in c.streams if s.type == "video"), None)
            if s is not None and s.duration and s.time_base:
                return float(s.duration * s.time_base)
            if s is not None:  # e.g. browser-recorded WebM stores no duration: read packet times
                last = max((p.pts * p.time_base for p in c.demux(s) if p.pts is not None), default=None)
                if last is not None:
                    return float(last)
    except Exception:
        pass
    raise HTTPException(422, "Could not read this video. Try MP4 or MOV.")


def _check_video_length(path: Path, plan: str) -> float:
    secs = _video_seconds(path)
    cap = credits.VIDEO_MAX_SECONDS[plan]
    if secs > cap + 0.5:  # small tolerance for container rounding
        names = {"guest": "without an account", "free": "on the free plan"}
        where = names.get(plan, f"on {plan.title()}")
        raise HTTPException(413, f"This clip is {secs:.0f} s. The longest clip {where} is {cap} s.")
    return secs


def _charge(request: Request, user: dict | None, kind: str, cost: int) -> credits.Charge:
    if user is None:
        if kind not in credits.FREE_ALLOWANCE:
            raise HTTPException(402, "This tool needs an account with credits. Create a free account to continue.")
        return credits.charge_guest(request)
    return credits.charge_user(user["id"], kind, cost)


Work = Callable[[Path, Path], "tuple[Path, dict[str, str]]"]


def _run(request: Request, file: UploadFile, *, media: str, kind: str,
         cost: Callable[[Path, str], int], work: Work) -> FileResponse:
    """Validate upload, check limits, charge, run work, refund on failure, return the file.

    `cost(src, plan)` returns the credit price and may raise (e.g. clip too long) BEFORE any charge.
    `work(src, out)` returns (path_of_result, extra_headers).
    """
    user = apikeys.resolve_user(request)
    workdir = Path(tempfile.mkdtemp(prefix="unmark-"))
    charge = None
    try:
        src = _save_upload(file, workdir, media)
        price = cost(src, _plan_of(user))
        charge = _charge(request, user, kind, price)
        result, headers = work(src, workdir / f"clean{src.suffix}")
    except HTTPException:
        _cleanup(workdir)
        raise
    except Exception:
        if charge is not None:
            charge.refund()
        _cleanup(workdir)
        raise HTTPException(422, f"Could not process this {media}. You were not charged.") from None
    headers["X-Unmark-Charged"] = "free" if (charge.free_col or charge.guest_request) else str(price)
    return FileResponse(result, filename=f"unmarked{result.suffix}", headers=headers,
                        background=BackgroundTask(_cleanup, workdir))


def _scan_guard(request: Request) -> dict | None:
    user = apikeys.resolve_user(request)  # key calls are limited per key inside resolve_user
    if user is None:
        ratelimit.check(f"scan-ip:{ratelimit.client_ip(request)}", 20, 60)
    return user


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "dev": DEV}


# --- Images -------------------------------------------------------------------

@app.post("/v1/scan")
def scan(request: Request, file: UploadFile = File(...)) -> dict:
    """Report what AI marks an image carries. Does not modify or keep the file."""
    from remove_ai_watermarks import identify

    user = _scan_guard(request)
    workdir = Path(tempfile.mkdtemp(prefix="unmark-"))
    try:
        src = _save_upload(file, workdir, "image")
        credits.use_scan(request, user)
        rep = identify.identify(src, check_visible=True, check_invisible=False)
        return {
            "is_ai_generated": rep.is_ai_generated,
            "platform": rep.platform,
            "confidence": rep.confidence,
            "watermarks": list(rep.watermarks),
            "caveats": list(rep.caveats),
        }
    finally:
        _cleanup(workdir)


@app.post("/v1/visible")
def visible(request: Request, file: UploadFile = File(...)) -> FileResponse:
    """Remove known visible AI marks and AI metadata. Returns the cleaned image."""
    def work(src: Path, out: Path):
        import remove_ai_watermarks as raiw
        _, removed = raiw.remove_visible(src, out)
        return out, {"X-Unmark-Removed": ",".join(removed) or "none"}
    return _run(request, file, media="image", kind="img",
                cost=lambda src, plan: credits.COSTS["visible"], work=work)


@app.post("/v1/metadata")
def metadata(request: Request, file: UploadFile = File(...)) -> FileResponse:
    """Strip AI provenance metadata (C2PA, EXIF, XMP, IPTC) without touching pixels."""
    def work(src: Path, out: Path):
        from remove_ai_watermarks.metadata import remove_ai_metadata
        remove_ai_metadata(src, out)
        return out, {}
    return _run(request, file, media="image", kind="img",
                cost=lambda src, plan: credits.COSTS["metadata"], work=work)


# --- Video --------------------------------------------------------------------

@app.post("/v1/video/scan")
def video_scan(request: Request, file: UploadFile = File(...)) -> dict:
    """Report AI metadata and visible AI marks in a video. Does not keep the file."""
    import remove_ai_watermarks as raiw

    user = _scan_guard(request)
    workdir = Path(tempfile.mkdtemp(prefix="unmark-"))
    try:
        src = _save_upload(file, workdir, "video")
        _check_video_length(src, _plan_of(user))
        credits.use_scan(request, user)
        rep = raiw.identify_video(src)
        found = [*rep.visible_marks, *(f"{k}: {v}" for k, v in rep.metadata_markers.items())]
        return {
            "is_ai_generated": rep.is_ai_generated,
            "platform": rep.platform,
            "confidence": rep.confidence,
            "watermarks": found,
            "caveats": list(rep.caveats),
        }
    finally:
        _cleanup(workdir)


@app.post("/v1/video/visible")
def video_visible(request: Request, file: UploadFile = File(...)) -> FileResponse:
    """Remove visible AI marks (Sora, Veo, Kling...) from every frame, plus AI metadata."""
    def cost(src: Path, plan: str) -> int:
        return credits.video_visible_cost(_check_video_length(src, plan))

    def work(src: Path, out: Path):
        import remove_ai_watermarks as raiw
        r = raiw.remove_video_visible(src, out)
        if r.output is None:  # no known mark: still return a metadata-clean copy
            m = raiw.remove_video_metadata(src, out)
            return m.output, {"X-Unmark-Removed": "none"}
        return r.output, {"X-Unmark-Removed": ",".join(r.marks) or "none"}
    return _run(request, file, media="video", kind="vid", cost=cost, work=work)


@app.post("/v1/video/metadata")
def video_metadata(request: Request, file: UploadFile = File(...)) -> FileResponse:
    """Strip AI metadata from MP4/MOV without re-encoding."""
    def cost(src: Path, plan: str) -> int:
        _check_video_length(src, plan)
        return credits.COSTS["video_metadata"]

    def work(src: Path, out: Path):
        import remove_ai_watermarks as raiw
        m = raiw.remove_video_metadata(src, out)
        return m.output, {"X-Unmark-Removed": ",".join(m.detected) or "none"}
    return _run(request, file, media="video", kind="vid", cost=cost, work=work)


# --- Audio --------------------------------------------------------------------

@app.post("/v1/audio/metadata")
def audio_metadata(request: Request, file: UploadFile = File(...)) -> FileResponse:
    """Strip AI tags from audio files without re-encoding. Needs credits (not in the free tier)."""
    def work(src: Path, out: Path):
        import remove_ai_watermarks as raiw
        m = raiw.remove_audio_metadata(src, out)
        return m.output, {"X-Unmark-Removed": ",".join(m.detected) or "none"}
    return _run(request, file, media="audio", kind="audio",
                cost=lambda src, plan: credits.COSTS["audio_metadata"], work=work)


# --- Text -----------------------------------------------------------------------

MAX_TEXT_CHARS = 100_000


class TextBody(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)


@app.post("/v1/text/scan")
def text_scan(body: TextBody, request: Request) -> dict:
    """Find C2PA text wrappers, VSRMark, Unicode Tags and zero-width steganography. Free (daily scans)."""
    import remove_ai_watermarks as raiw

    user = _scan_guard(request)
    credits.use_scan(request, user)
    rep = raiw.identify_text(body.text)  # a str is always treated as text, never as a file path
    return {
        "is_ai_generated": rep.is_ai_generated,
        "platform": rep.platform,
        "confidence": rep.confidence,
        "watermarks": list(rep.signals),
        "hidden_characters": rep.stego_codepoint_count,
        "caveats": list(rep.caveats),
    }


@app.post("/v1/text/clean")
def text_clean(body: TextBody, request: Request) -> dict:
    """Strip provenance wrappers and hidden characters. 1 credit (not in the free plan)."""
    import remove_ai_watermarks as raiw

    user = apikeys.resolve_user(request)
    charge = _charge(request, user, "text", credits.COSTS["text_clean"])
    try:
        r = raiw.remove_text_metadata(body.text)
    except Exception:
        charge.refund()
        raise HTTPException(422, "Could not process this text. You were not charged.") from None
    return {
        "text": r.cleaned_text,
        "removed": list(r.removed_signals),
        "hidden_characters_removed": r.removed_codepoints,
        "charged": credits.COSTS["text_clean"],
    }


# The website itself (served last so API routes win). Same origin means cookies just work.
FRONTEND = Path(__file__).resolve().parent.parent.parent / "unmarkai"
if FRONTEND.is_dir():
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="site")
