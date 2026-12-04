"""Unmark API (local dev build): scan and clean images via remove-ai-watermarks."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from . import apikeys, auth, credits, ratelimit
from .db import init_db

DEV = os.environ.get("UNMARK_DEV") == "1"  # local testing helpers, never on in production
MAX_BYTES = 20 * 1024 * 1024  # 20 MB per image
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

app = FastAPI(title="Unmark API", version="0.1.0")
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


def _save_upload(file: UploadFile, workdir: Path) -> Path:
    """Validate and write the upload into workdir; never trust the client filename."""
    ext = Path(file.filename or "").suffix.lower()
    if ext not in IMAGE_EXTS:
        raise HTTPException(415, f"Unsupported file type. Use one of: {', '.join(sorted(IMAGE_EXTS))}")
    dest = workdir / f"input{ext}"
    size = 0
    with dest.open("wb") as out:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                raise HTTPException(413, "File too large (max 20 MB).")
            out.write(chunk)
    if size == 0:
        raise HTTPException(400, "Empty file.")
    return dest


def _cleanup(workdir: Path) -> None:
    shutil.rmtree(workdir, ignore_errors=True)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "dev": DEV}


@app.post("/v1/scan")
def scan(request: Request, file: UploadFile = File(...)) -> dict:
    """Report what AI marks an image carries. Does not modify or keep the file."""
    from remove_ai_watermarks import identify

    user = apikeys.resolve_user(request)  # key calls are limited per key inside resolve_user
    if user is None:
        ratelimit.check(f"scan-ip:{ratelimit.client_ip(request)}", 20, 60)

    workdir = Path(tempfile.mkdtemp(prefix="unmark-"))
    try:
        src = _save_upload(file, workdir)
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


def _charge(request: Request, kind: str, op: str) -> credits.Charge:
    user = apikeys.resolve_user(request)
    if user is None:
        return credits.charge_guest(request)
    return credits.charge_user(user["id"], kind, credits.COSTS[op])


def _run(request: Request, file: UploadFile, op: str, work) -> FileResponse:
    """Validate upload, charge, run work(src, out), refund on failure, return the file."""
    workdir = Path(tempfile.mkdtemp(prefix="unmark-"))
    charge = None
    try:
        src = _save_upload(file, workdir)
        charge = _charge(request, "img", op)
        out = workdir / f"clean{src.suffix}"
        headers = work(src, out) or {}
    except HTTPException:
        _cleanup(workdir)
        raise
    except Exception:
        if charge is not None:
            charge.refund()
        _cleanup(workdir)
        raise HTTPException(422, "Could not process this image. You were not charged.") from None
    return FileResponse(out, filename=f"unmarked{src.suffix}", headers=headers,
                        background=BackgroundTask(_cleanup, workdir))


@app.post("/v1/visible")
def visible(request: Request, file: UploadFile = File(...)) -> FileResponse:
    """Remove known visible AI marks and AI metadata. Returns the cleaned image."""
    def work(src: Path, out: Path) -> dict:
        import remove_ai_watermarks as raiw
        _, removed = raiw.remove_visible(src, out)
        return {"X-Unmark-Removed": ",".join(removed) or "none"}
    return _run(request, file, "visible", work)


@app.post("/v1/metadata")
def metadata(request: Request, file: UploadFile = File(...)) -> FileResponse:
    """Strip AI provenance metadata (C2PA, EXIF, XMP, IPTC) without touching pixels."""
    def work(src: Path, out: Path) -> None:
        from remove_ai_watermarks.metadata import remove_ai_metadata
        remove_ai_metadata(src, out)
    return _run(request, file, "metadata", work)


# The website itself (served last so API routes win). Same origin means cookies just work.
FRONTEND = Path(__file__).resolve().parent.parent.parent / "unmarkai"
if FRONTEND.is_dir():
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="site")
